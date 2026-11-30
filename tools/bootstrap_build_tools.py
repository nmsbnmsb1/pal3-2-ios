"""Prepare project-local copies of build tools from pinned upstream releases."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.request import urlopen

from native import RUST_TARGET, has_modern_bison, rust_target_installed
from source import LOCAL, SourceError, _run, digest, download_file
from xcode_cache import local_work_root

TOOL_ROOT = LOCAL / "build-tools"
CMAKE = (
    "https://github.com/Kitware/CMake/releases/download/v3.31.10/cmake-3.31.10-macos-universal.tar.gz",
    "be9f3faeeaf7921cc2d77cea711dd5e6f72c63af2810cacd9205b3ce8d1593c9",
)
NINJA = (
    "https://github.com/ninja-build/ninja/releases/download/v1.13.0/ninja-mac.zip",
    "229314c7ef65e9c11d19f84e5f4bb374105a4f21f64ed55e8f403df765ab52a7",
)
# Relocatable macOS bottles from Homebrew's bison 3.8.2 formula.
# https://formulae.brew.sh/formula/bison
BISON_HASHES = {
    "arm64": "d45a8c193646a25d281a6d3fd62d6f756d4e392cc2948e605a62f3d88ccbf188",
    "x86_64": "cadf52c2fd93ef340f01a36a8468b8725f5218ee6c62773b3838b8c01c862c9b",
}
FLEX = (
    "https://github.com/westes/flex/releases/download/v2.6.4/flex-2.6.4.tar.gz",
    "e87aae032bf07c26f85ac0ed3250998c37621d95f8bd748b31f15b33c45ee995",
)
# https://static.rust-lang.org/dist/channel-rust-1.93.0.toml
RUST_VERSION = "1.93.0"
RUST_DIST = "https://static.rust-lang.org/dist/2026-01-22"
RUST_HOST_HASHES = {
    "arm64": (
        "aarch64-apple-darwin",
        "092be03c02b44c405dab1232541c84f32b2d9e8295747568c3d531dd137221dc",
        "6443909350322ad07f09bb5edfd9ff29268e6fe88c7d78bfba7a5e254248dc25",
        "8603c63715349636ed85b4fe716c4e827a727918c840e54aff5b243cedadf19b",
    ),
    "x86_64": (
        "x86_64-apple-darwin",
        "594bb293f0a4f444656cf8dec2149fcb979c606260efee9e09bcf8c9c6ed6ae7",
        "95a47c5ed797c35419908f04188d8b7de09946e71073c4b72632b16f5b10dfae",
        "f112d41c8a31794f0f561d37fe77010ed0b405fa70284a2910891869d8c52418",
    ),
}
RUST_IOS_HASH = "49228e70387773a71cf144509baf39979ab2cdb604340fff64b483ab41f61617"
TOOL_BINS = {
    "cmake": "CMake.app/Contents/bin",
    "ninja": "bin",
    "bison": "bin",
    "flex": "bin",
    "rust": "bin",
}


def local_directory(path: Path) -> Path:
    """Create a directory under the local build root without following symlink parents."""
    current = local_work_root(create=True)
    for name in path.relative_to(current).parts:
        current = current / name
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise SourceError(f"Expected a real directory inside local build root: {current}")
        current.mkdir(exist_ok=True)
    return current


def version(command: str, env: dict[str, str], *, developer_tools: bool = True) -> str:
    if not developer_tools and command in {"bison", "flex", "git", "m4", "make"}:
        if shutil.which(command, path=env.get("PATH")) == f"/usr/bin/{command}":
            return ""  # The Apple launcher can prompt to install Command Line Tools.
    try:
        return subprocess.check_output(
            [command, "--version"], env=env, text=True, stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def at_least(output: str, minimum: tuple[int, ...]) -> bool:
    match = re.search(r"\b(\d+\.\d+(?:\.\d+)?)\b", output.partition("\n")[0])
    return match is not None and tuple(int(part) for part in match[1].split(".")) >= minimum


def download_archive(pin: tuple[str, str], directory: Path, *, filename: str | None = None,
                     headers: dict[str, str] | None = None) -> Path:
    url, sha256 = pin
    archive = directory / (filename or url.rsplit("/", 1)[1])
    print(f"Downloading {archive.name}", flush=True)
    try:
        download_file(url, archive, headers=headers)
    except URLError as exc:
        raise SourceError(f"Could not download {archive.name} from {url}: {exc}") from exc
    if digest(archive) != sha256:
        raise SourceError(f"SHA-256 mismatch for {url}")
    return archive


def install_tool(name: str, env: dict[str, str]) -> None:
    local_directory(TOOL_ROOT)
    dest = TOOL_ROOT / name
    if dest.exists() or dest.is_symlink():
        raise SourceError(f"Cannot use the existing tool at {dest}. Remove that directory and retry.")
    logs = local_directory(TOOL_ROOT / "logs")
    log = logs / f"{name}.log"
    if log.is_symlink():
        raise SourceError(f"Refusing to write through a build tool log symlink: {log}")
    print(f"Preparing {name} under {TOOL_ROOT}", flush=True)
    with TemporaryDirectory(prefix=f".{name}-", dir=TOOL_ROOT) as directory:
        temp = Path(directory)
        prefix = temp / "install"
        prefix.mkdir()

        def run(*command: str, cwd: Path = temp) -> None:
            _run(list(command), env=env, log=log, cwd=cwd)

        if name == "rust":
            machine = platform.machine()
            if machine not in RUST_HOST_HASHES:
                raise SourceError(f"Unsupported macOS architecture for Rust: {machine}")
            host, rustc, cargo, std = RUST_HOST_HASHES[machine]
            for component, target, sha256 in (
                ("rustc", host, rustc), ("cargo", host, cargo),
                ("rust-std", host, std), ("rust-std", RUST_TARGET, RUST_IOS_HASH),
            ):
                package = f"{component}-{RUST_VERSION}-{target}"
                archive = download_archive((f"{RUST_DIST}/{package}.tar.xz", sha256), temp)
                member = f"{component}-{target}" if component == "rust-std" else component
                run("/usr/bin/tar", "-xf", str(archive), "-C", str(prefix),
                    "--strip-components", "2", "--exclude", "*/manifest.in",
                    f"{package}/{member}")
                archive.unlink()
        elif name == "bison":
            machine = platform.machine()
            if machine not in BISON_HASHES:
                raise SourceError(f"Unsupported macOS architecture for Bison: {machine}")
            try:
                with urlopen("https://ghcr.io/token?service=ghcr.io&scope=repository:homebrew/core/bison:pull",
                             timeout=30) as response:
                    token = json.load(response)["token"]
            except (URLError, ValueError, KeyError) as exc:
                raise SourceError(f"Could not request public access to the Bison release: {exc}") from exc
            sha256 = BISON_HASHES[machine]
            archive = download_archive(
                (f"https://ghcr.io/v2/homebrew/core/bison/blobs/sha256:{sha256}", sha256), temp,
                filename=f"bison-3.8.2-{machine}.tar.gz", headers={"Authorization": f"Bearer {token}"},
            )
            run("/usr/bin/tar", "-xf", str(archive), "-C", str(prefix), "--strip-components", "2")
            run(str(prefix / "bin/bison"), "--print-datadir")
        elif name == "ninja":
            archive = download_archive(NINJA, temp)
            (prefix / "bin").mkdir()
            run("/usr/bin/ditto", "-x", "-k", str(archive), str(prefix / "bin"))
            (prefix / "bin/ninja").chmod(0o755)
        elif name == "cmake":
            archive = download_archive(CMAKE, temp)
            run("/usr/bin/tar", "-xf", str(archive))
            apps = list(temp.rglob("CMake.app"))
            if len(apps) != 1 or not (apps[0] / "Contents/bin/cmake").is_file():
                raise SourceError("The pinned CMake archive did not contain its expected app bundle")
            apps[0].rename(prefix / "CMake.app")
        else:
            archive = download_archive(FLEX, temp)
            src = temp / "src"
            src.mkdir()
            run("/usr/bin/tar", "-xf", str(archive), "-C", str(src), "--strip-components", "1")
            options = ["--prefix=/install", "--disable-nls", "--disable-dependency-tracking", "M4=/usr/bin/m4"]
            try:
                run("./configure", *options, cwd=src)
            except SourceError as exc:
                if (src / "config.log").is_file():
                    detail = logs / "flex-config.log"
                    if not detail.is_symlink():
                        (src / "config.log").replace(detail)
                raise exc
            run("/usr/bin/make", f"-j{min(os.cpu_count() or 4, 8)}", cwd=src)
            run("/usr/bin/make", "install", f"DESTDIR={temp}", cwd=src)
        prefix.rename(dest)


def configure_build_tools(env: dict[str, str]) -> None:
    """Prefer project-local tools, falling back to PATH."""
    search_path = env.get("PATH", os.defpath)
    for name, relative_bin in TOOL_BINS.items():
        dest = TOOL_ROOT / name
        bin_dir = dest / relative_bin
        if LOCAL.is_symlink() or TOOL_ROOT.is_symlink() or dest.is_symlink():
            raise SourceError(f"Refusing to use a symlink as a build tool directory: {dest}")
        if bin_dir.is_dir():
            search_path = os.pathsep.join((str(bin_dir), search_path))
    env["PATH"] = search_path
