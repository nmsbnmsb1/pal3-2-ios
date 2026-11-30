"""Build the PAL3 link libraries and FEX headers from pinned upstream source."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile

from source import LOCAL, ROOT, SourceError, _run, _under_local, digest, download_file
from xcode_cache import display_path

COMPATIBILITY_PATCH = ROOT / "patches/madeira-v0.2.0-native-build.patch"
COMPILER_WRAPPER = ROOT / "tools/native-compiler.sh"
PAIRING_NOTICES = "app/Madeira/legal/LICENSES-rppairing-crates.txt"
RUST_TARGET = "aarch64-apple-ios"


def native_paths(source: dict) -> list[str]:
    """The historical hashes also identify the paths expected by Xcode."""
    return sorted(source["linked_binary_sha256"].keys() | source["generated_input_sha256"].keys())


def has_modern_bison(version: str) -> bool:
    match = re.search(r"\b(\d+)\.\d+", version.partition("\n")[0])
    return match is not None and int(match.group(1)) >= 3


def rust_target_installed(env: dict[str, str]) -> bool:
    try:
        path = subprocess.check_output(
            ["rustc", "--print", "target-libdir", "--target", RUST_TARGET],
            env=env, text=True, stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return False
    return bool(path) and any(Path(path).glob("libstd-*.rlib"))


def verify_build_tools(env: dict[str, str], include_xcode: bool = True) -> dict[str, str]:
    tools: dict[str, str] = {}
    unavailable: list[str] = []
    commands = {
        "git": ["git", "--version"],
        "patch": ["patch", "--version"],
        "make": ["make", "--version"],
        "bash": ["bash", "--version"],
        "cmake": ["cmake", "--version"],
        "ninja": ["ninja", "--version"],
        "bison": ["bison", "--version"],
        "flex": ["flex", "--version"],
        "cargo": ["cargo", "--version"],
        "rustc": ["rustc", "--version", "--verbose"],
    }
    if include_xcode:
        commands = {
            "xcode": ["xcodebuild", "-version"],
            "sdk": ["xcrun", "--sdk", "iphoneos", "--show-sdk-build-version"],
            "clang": ["xcrun", "--sdk", "iphoneos", "clang", "--version"],
            **commands,
        }
    for name, command in commands.items():
        try:
            tools[name] = subprocess.check_output(
                command, env=env, text=True, stderr=subprocess.DEVNULL,
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            unavailable.append(name)

    problems = [f"{name}: command unavailable on PATH" for name in unavailable]
    if "bison" in tools and not has_modern_bison(tools["bison"]):
        problems.append("bison: GNU Bison 3 or later is required")
    if "rustc" in tools and not rust_target_installed(env):
        problems.append(f"Rust target {RUST_TARGET}: not installed")

    if problems:
        raise SourceError("Native build environment is incomplete:\n- " + "\n- ".join(problems))
    return tools


def unpack_source(root: Path, pin: dict, target: Path, cwd: Path, env: dict, log: Path) -> None:
    if (target / "CMakeLists.txt").is_file() or (target / "llvm/CMakeLists.txt").is_file():
        return
    archive = root / pin["archive"]
    if not archive.is_file() or digest(archive) != pin["sha256"]:
        download_file(pin["url"], archive)
    if digest(archive) != pin["sha256"]:
        archive.unlink(missing_ok=True)
        raise SourceError(f"Native source archive failed its SHA-256: {pin['url']}")
    members = [f"{pin['prefix']}/{part}" for part in pin.get("subtrees", ())]
    target.mkdir(parents=True, exist_ok=True)
    _run(["/usr/bin/tar", "-xf", str(archive), "--strip-components", "1", "-C", str(target), *members],
         env=env, log=log, cwd=cwd)


def stage_gnutls_headers(work: Path) -> None:
    """Use the public headers for the hash-pinned GnuTLS archive already shipped by Madeira."""
    version = "3.8.9"
    archive = work / f"build/gnutls-ios/src/gnutls-{version}.tar.xz"
    digest_pin = "69e113d802d1670c4d5ac1b99040b1f2d5c7c05daec5003813c049b5184820ed"
    if digest(archive) != digest_pin:
        raise SourceError("Pinned GnuTLS source archive failed SHA-256")
    prefix = work / "toolchains/gnutls-ios"
    header_dir = prefix / "include/gnutls"
    header_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:xz") as package:
        for member in package:
            path = Path(member.name)
            if path.parent.as_posix() != f"gnutls-{version}/lib/includes/gnutls" or not member.isfile():
                continue
            if path.suffix != ".h" and path.name != "gnutls.h.in":
                continue
            with package.extractfile(member) as stream:
                data = stream.read()
            if path.name == "gnutls.h.in":
                # Darwin provides struct iovec in sys/uio.h, as selected by configure.
                values = {
                    b"VERSION": b"3.8.9", b"MAJOR_VERSION": b"3", b"MINOR_VERSION": b"8",
                    b"PATCH_VERSION": b"9", b"NUMBER_VERSION": b"0x030809",
                    b"DEFINE_IOVEC_T": b"#include <sys/uio.h>\ntypedef struct iovec giovec_t;",
                }
                for name, value in values.items():
                    data = data.replace(b"@" + name + b"@", value)
                if re.search(rb"@[A-Z_]+@", data):
                    raise SourceError("Unresolved substitution in GnuTLS public header")
                path = Path("gnutls.h")
            (header_dir / path.name).write_bytes(data)
    (prefix / "lib").mkdir(exist_ok=True)
    shutil.copy2(work / "app/Madeira/libgnutls.a", prefix / "lib/libgnutls.a")


def build_llvm(work: Path, env: dict, log: Path, jobs: str) -> None:
    toolchains = work / "toolchains"
    llvm = toolchains / "llvm-project/llvm"
    host = toolchains / "llvm-host-build"
    ios = toolchains / "llvm-ios-build"
    addllvm = llvm / "cmake/modules/AddLLVM.cmake"
    text = addllvm.read_text()
    if 'MATCHES "Darwin"' in text:
        addllvm.write_text(text.replace('MATCHES "Darwin"', 'MATCHES "Darwin|iOS"'))
    flags = [
        "-DCMAKE_BUILD_TYPE=Release", "-DLLVM_TARGETS_TO_BUILD=", "-DLLVM_INCLUDE_TESTS=OFF",
        "-DLLVM_INCLUDE_EXAMPLES=OFF", "-DLLVM_INCLUDE_BENCHMARKS=OFF",
        "-DLLVM_ENABLE_TERMINFO=OFF", "-DLLVM_ENABLE_ZLIB=OFF", "-DLLVM_ENABLE_ZSTD=OFF",
        "-DCMAKE_POLICY_VERSION_MINIMUM=3.10",
    ]
    _run(["cmake", "-S", str(llvm), "-B", str(host), "-G", "Ninja", *flags],
         env=env, log=log, cwd=work)
    _run(["cmake", "--build", str(host), "--target", "llvm-tblgen", "--parallel", jobs],
         env=env, log=log, cwd=work)
    _run([
        "cmake", "-S", str(llvm), "-B", str(ios), "-G", "Ninja", *flags,
        "-DCMAKE_SYSTEM_NAME=iOS", "-DCMAKE_OSX_ARCHITECTURES=arm64",
        "-DCMAKE_OSX_SYSROOT=iphoneos", "-DCMAKE_OSX_DEPLOYMENT_TARGET=18.0",
        "-DCMAKE_MACOSX_BUNDLE=OFF", "-DLLVM_HOST_TRIPLE=arm64-apple-ios18.0",
        "-DLLVM_DEFAULT_TARGET_TRIPLE=arm64-apple-ios18.0",
        f"-DLLVM_TABLEGEN={host / 'bin/llvm-tblgen'}", "-DLLVM_BUILD_TOOLS=OFF",
        "-DLLVM_INCLUDE_TOOLS=OFF", "-DLLVM_BUILD_UTILS=OFF",
    ], env=env, log=log, cwd=work)
    _run(["cmake", "--build", str(ios), "--target", "LLVMPasses", "LLVMBitWriter", "--parallel", jobs],
         env=env, log=log, cwd=work)


def run_native_recipes(work: Path, log_dir: Path, pins: dict, env: dict) -> None:
    """Run Madeira's native build recipes in a disposable workspace."""
    temp = work / "tmp"
    temp.mkdir(exist_ok=True)
    jobs = str(min(os.cpu_count() or 4, 8))
    env = dict(env, ROOT=str(work), JOBS=jobs, TMPDIR=str(temp), TMP=str(temp), TEMP=str(temp),
               XDG_CACHE_HOME=str(work / "cache"), CARGO_HOME=str(work / "cargo"),
               PYTHONDONTWRITEBYTECODE="1",
               GIT_TERMINAL_PROMPT="0", GIT_CEILING_DIRECTORIES=str(work),
               PAL3_NATIVE_COMPILER=str(COMPILER_WRAPPER), ac_cv_objext="o")
    for key in ("GITHUB_ACTIONS", "MADEIRA_ONLY", "MADEIRA_ALLOW_NO_D3D12", "IPHONEOS_DEPLOYMENT_TARGET"):
        env.pop(key, None)

    def recipe(name: str, script: str, recipe_env: dict | None = None) -> None:
        print(f"Building {name} (log: {log_dir / (name + '.log')})", flush=True)
        _run(["/bin/bash", str(work / script)], env=recipe_env or env,
             log=log_dir / (name + ".log"), cwd=work)

    recipe("fex", "tools/build/build-fex-ios.sh")
    recipe("llvm-mingw", "tools/build/setup-llvm-mingw.sh")
    mingw = work / "toolchains/llvm-mingw-20260421-ucrt-macos-universal/bin"
    env["PATH"] = os.pathsep.join((str(mingw), env.get("PATH", os.defpath)))
    wrappers = work / "host-compiler"
    wrappers.mkdir(exist_ok=True)
    for compiler in ("clang", "clang++"):
        wrapper = wrappers / f"pal3-host-{compiler}"
        wrapper.unlink(missing_ok=True)
        wrapper.symlink_to(COMPILER_WRAPPER)
    wine_env = dict(env, CC="pal3-host-clang", CXX="pal3-host-clang++", PAL3_COMPILER_SDK="macosx",
                    PATH=os.pathsep.join((str(wrappers), env["PATH"])))
    recipe("wine-headers", "tools/build/build-wine.sh", wine_env)
    recipe("ffmpeg", "build/ffmpeg/build.sh")
    stage_gnutls_headers(work)
    unpack_source(work, pins["freetype"], work / "research/freetype", work, env, log_dir / "freetype.log")
    recipe("freetype", "build/freetype-ios/build.sh")
    # The upstream wineserver recipe can reuse an archive in its output tree.
    # Start its objects fresh so an interrupted build cannot serve as that input.
    shutil.rmtree(work / "build/wineserver/obj", ignore_errors=True)
    (work / "app/Madeira/libwineserver.a").unlink(missing_ok=True)
    recipe("wineserver", "build/wineserver/build.sh")
    recipe("ntdll-unix", "build/ntdll-unix/build.sh")
    recipe("win32u-unix", "build/win32u-unix/build.sh")
    pairing = work / "build/rppairing-ios"
    rust_env = dict(env, IPHONEOS_DEPLOYMENT_TARGET="17.0")
    _run(["cargo", "build", "--release", "--locked", "--target", RUST_TARGET, "--jobs", jobs],
         env=rust_env, log=log_dir / "pairing.log", cwd=pairing)
    shutil.copy2(pairing / f"target/{RUST_TARGET}/release/libmadeira_rppairing.a",
                 work / "app/Madeira/libmadeira_rppairing.a")
    _run([sys.executable, str(pairing / "notices.py"), str(work / PAIRING_NOTICES)],
         env=env, log=log_dir / "pairing.log", cwd=pairing)
    unpack_source(work, pins["llvm"], work / "toolchains/llvm-project", work, env, log_dir / "llvm.log")
    print(f"Building LLVM (log: {log_dir / 'llvm.log'})", flush=True)
    build_llvm(work, env, log_dir / "llvm.log", jobs)
    recipe("dxmt-shaders", "tools/build/build-shader-headers.sh")
    recipe("dxmt", "build/dxmt-ios/build.sh")


def output_hashes(work: Path, paths: list[str]) -> dict[str, str]:
    hashes = {}
    for relative in paths:
        path = work / relative
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise SourceError(f"Native build did not produce {relative}")
        if path.suffix == ".a":
            with path.open("rb") as stream:
                if stream.read(8) != b"!<arch>\n":
                    raise SourceError(f"Native build output is not a static archive: {relative}")
        hashes[relative] = digest(path)
    return hashes


def stage_native_outputs(upstream: Path, target: Path, source: dict, run: Path, env: dict) -> dict:
    pins = source["native_sources"]
    metadata = {
        "source_commit": source["tag_commit"],
        "submodules": source["required_submodules"],
        "external_sources": pins,
        "recipe_sha256": digest(Path(__file__)),
        "compatibility_patch_sha256": digest(COMPATIBILITY_PATCH),
        "compiler_wrapper_sha256": digest(COMPILER_WRAPPER),
        "toolchain": verify_build_tools(env),
    }
    fingerprint = hashlib.sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()[:24]
    work = LOCAL / "native-build" / fingerprint
    _under_local(work)
    work.mkdir(parents=True, exist_ok=True)
    log_dir = work / "logs"
    log_dir.mkdir(exist_ok=True)
    record_path = work / "outputs.json"
    paths = native_paths(source) + [PAIRING_NOTICES]
    cached = None
    if record_path.is_file():
        try:
            cached = json.loads(record_path.read_text(encoding="utf-8"))
            if cached["metadata"] != metadata or output_hashes(work, paths) != cached["outputs"]:
                cached = None
        except (SourceError, ValueError, KeyError):
            cached = None
        if cached is None:
            shutil.rmtree(work)
            log_dir.mkdir(parents=True)

    if cached is None:
        source_ready = work / ".source-ready"
        if not source_ready.exists():
            for name in ("FEX", "wine", "dxmt", "build", "madeira-d3d12", "tools", "research/remote-metal"):
                shutil.copytree(upstream / name, work / name,
                                dirs_exist_ok=True, symlinks=True)
            for name in ("legal", "d3d12", "Winios"):
                shutil.copytree(upstream / "app/Madeira" / name, work / "app/Madeira" / name,
                                dirs_exist_ok=True, symlinks=True)
            shutil.copy2(upstream / "app/Madeira/libgnutls.a", work / "app/Madeira/libgnutls.a")
            # A submodule .git pointer is relative to the pinned source cache.
            # Drop it from the private DXMT tree, where git apply works without a repo.
            for path in (work / "dxmt", work / "wine", work / "FEX"):
                (path / ".git").unlink(missing_ok=True)
            _run(["patch", "-N", "-p1", "-i", str(COMPATIBILITY_PATCH)], env=env,
                 log=log_dir / "compatibility-patch.log", cwd=work)
            source_ready.touch()
        run_native_recipes(work, log_dir, pins, env)
        cached = {"metadata": metadata, "outputs": output_hashes(work, paths)}
        temporary = work / "outputs.json.part"
        temporary.write_text(json.dumps(cached, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, record_path)

    for relative in paths:
        installed = target / relative
        installed.parent.mkdir(parents=True, exist_ok=True)
        installed.unlink(missing_ok=True)
        shutil.copy2(work / relative, installed)
    if output_hashes(target, paths) != cached["outputs"]:
        raise SourceError("Staged native outputs differ from the verified source build")
    report = dict(cached, workspace=display_path(work, ROOT))
    (run / "native-build.json").write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(f"[PASS] {len(paths) - 1} verified native outputs built from pinned sources: {work}", flush=True)
    return report
