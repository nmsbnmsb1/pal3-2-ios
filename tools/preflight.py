#!/usr/bin/env python3
"""Verify pinned source/build inputs, PAL3 support files, and the Xcode toolchain."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import plistlib
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True

from restore_runtime import checked_local_path, ensure_directory, restore_runtime
from runtime_manifest import load_runtime_manifest
from source import digest, download_file
from xcode_cache import display_path, local_work_root

ROOT = Path(__file__).resolve().parents[1]
INPUTS = ROOT / "inputs"
LOCAL = local_work_root()
DEPENDENCIES = LOCAL / "dependencies"
LOCK_PATH = ROOT / "tools/inputs.lock.json"
EXPECTED_XCODE = ("27.2", "27B52")
EXPECTED_IOS_SDK = "27.2"
EXPECTED_METAL = ("com.apple.dt.toolchain.Metal.32023.922.4", "27B47")
EXPECTED_COMMIT = "5fda6a0e9543e5de1df010aff35748ab913fd0d9"


class PreflightError(RuntimeError):
    pass


def require_file(path: Path) -> None:
    if path.is_symlink() or not path.is_file():
        try:
            shown = path.relative_to(ROOT)
        except ValueError:
            shown = path
        raise PreflightError(f"Required file is missing or not a regular file: {shown}")


def require_dir(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        raise PreflightError(f"Required directory is missing or not a real directory: {path.relative_to(ROOT)}")


def safe_relative(value: str) -> bool:
    path = Path(value)
    return bool(value) and not path.is_absolute() and ".." not in path.parts and "\\" not in value


def downloaded_support_paths(config: dict) -> set[str]:
    return set(config["pal3patch_release"]["members"])


def matches_file(path: Path, size: int, sha256: str) -> bool:
    return not path.is_symlink() and path.is_file() and path.stat().st_size == size and digest(path) == sha256


def restore_dependencies(config: dict, support_files: list[dict], font: dict, font_url: str) -> None:
    support_pins = {
        item["path"]: (item["size"], item["sha256"]) for item in support_files
    }
    release = config["pal3patch_release"]
    patch_members = release["members"]
    download_paths = downloaded_support_paths(config)
    if not download_paths <= support_pins.keys():
        raise PreflightError("Download sources must refer to PAL3 support manifest entries")

    pins = {DEPENDENCIES / "pal3-support" / rel: support_pins[rel]
            for rel in download_paths}
    font_target = DEPENDENCIES / "fonts/simsun.ttc"
    pins[font_target] = (font["bytes"], font["sha256"])
    for target in pins:
        checked_local_path(target)
        ensure_directory(target.parent)
    pending = {target for target, pin in pins.items() if not matches_file(target, *pin)}
    if not pending:
        print(f"[PASS] {len(pins)} downloaded dependencies already match their pinned hashes")
        return

    with TemporaryDirectory(prefix=".dependency-restore-", dir=DEPENDENCIES) as directory:
        temporary = Path(directory)
        support_root = DEPENDENCIES / "pal3-support"
        patch_pending = {rel: member for rel, member in patch_members.items()
                         if support_root / rel in pending}
        staged = {}
        if patch_pending:
            archive = temporary / "PAL3patch.7z"
            download_file(release["url"], archive)
            if digest(archive) != release["sha256"]:
                raise PreflightError("Official PAL3patch archive differs from its pinned SHA-256")
            # Stream the named support files only. The archive also contains PAL3.exe.
            for rel, member in patch_pending.items():
                extracted = temporary / rel
                extracted.parent.mkdir(parents=True, exist_ok=True)
                with extracted.open("wb") as output:
                    subprocess.run(["/usr/bin/tar", "-xOf", str(archive), "--", member],
                                   stdout=output, check=True)
                if extracted.name == "PAL3patch.conf":
                    content = extracted.read_bytes()
                    for original, replacement in release["config_overrides"].items():
                        original_line = f"\r\n{original}\r\n".encode("utf-8")
                        if content.count(original_line) != 1:
                            raise PreflightError(f"Expected one PAL3patch.conf setting: {original}")
                        replacement_line = f"\r\n{replacement}\r\n".encode("utf-8")
                        content = content.replace(original_line, replacement_line)
                    extracted.write_bytes(content)
                staged[support_root / rel] = extracted
        if font_target in pending:
            staged[font_target] = temporary / "simsun.ttc"
            download_file(font_url, staged[font_target])

        for target, path in staged.items():
            if not matches_file(path, *pins[target]):
                raise PreflightError(f"Downloaded dependency failed size/SHA-256 verification: {target.relative_to(DEPENDENCIES)}")
        for target, path in staged.items():
            os.replace(path, target)
    print(f"[PASS] Restored {len(staged)} verified dependencies under {display_path(DEPENDENCIES, ROOT)}")


def verify_inputs() -> None:
    if INPUTS.is_symlink() or not INPUTS.is_dir():
        raise PreflightError("inputs/ must be a real directory inside this project folder")
    if LOCAL.is_symlink():
        raise PreflightError(f"Local build directory must not be a symlink: {LOCAL}")
    if not LOCK_PATH.is_file():
        raise PreflightError(f"Input lock is missing: {LOCK_PATH.relative_to(ROOT)}")
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    if lock.get("schema") != 2:
        raise PreflightError("Unsupported tools/inputs.lock.json schema")

    source = lock["source"]
    if (source.get("tag") != "v0.2.0" or source.get("tag_commit") != EXPECTED_COMMIT
            or source.get("repo_url") != "https://github.com/willfaust/Madeira.git"):
        raise PreflightError("Madeira source must use the exact upstream v0.2.0 commit and repository")
    patch = ROOT / source["patch"]["path"]
    require_file(patch)
    if patch.stat().st_size != source["patch"]["bytes"] or digest(patch) != source["patch"]["sha256"]:
        raise PreflightError("PAL3 integration patch does not match its pinned hash")
    icon = ROOT / source["app_icon"]["path"]
    require_file(icon)
    if icon.stat().st_size != source["app_icon"]["bytes"] or digest(icon) != source["app_icon"]["sha256"]:
        raise PreflightError("PAL3 app icon does not match its pinned hash")

    source_files = source.get("source_files", {})
    prefix = source_files.get("app/Madeira/prefix-template.tar.gz")
    if not prefix or prefix.get("sha256") != lock["fonts"]["wine_prefix_archive_sha256"]:
        raise PreflightError("Wine prefix template source pin and font metadata disagree")
    release = source.get("stikjit_release", {})
    if (release.get("archive_filename") != "StikJIT-1.9.0.xcframework.zip"
            or release.get("archive_bytes") != 1748460
            or release.get("archive_sha256") != "806664393770c68e75f2b6429955bfdd88cfaad09fec2ba70f8ed615ff90c060"
            or release.get("url") != "https://github.com/StikDebug/StikJIT/releases/download/1.9.0/StikJIT.xcframework.zip"):
        raise PreflightError("StikJIT release input is not pinned to the verified official 1.9.0 asset")

    support_config = lock["pal3_support"]
    support_cfg = support_config["manifest"]
    downloaded = downloaded_support_paths(support_config)
    support_manifest_path = ROOT / support_cfg["path"]
    require_file(support_manifest_path)
    if digest(support_manifest_path) != support_cfg["sha256"]:
        raise PreflightError("PAL3 support-file manifest differs from its pinned hash")
    support_root = support_manifest_path.parent
    require_dir(support_root)
    support = json.loads(support_manifest_path.read_text(encoding="utf-8"))
    files = support.get("files")
    if (support.get("mode") != "support-only" or support.get("requires_external_executable") is not True
            or not isinstance(files, list) or len(files) != support_cfg["files"]
            or len(files) != support.get("source_file_count")):
        raise PreflightError("PAL3 support manifest is inconsistent")
    seen, target_names, total = set(), set(), 0
    for item in files:
        rel, target = item.get("path", ""), item.get("target", "")
        if not safe_relative(rel) or not safe_relative(target) or rel in seen or target in target_names:
            raise PreflightError(f"Unsafe or duplicate PAL3 support manifest path: {rel} -> {target}")
        seen.add(rel); target_names.add(target)
        if any(Path(name).name.lower() == "pal3.exe"
               or Path(name).suffix.lower() in {".cpk", ".wav", ".mp3", ".avi", ".mp4"}
               for name in (rel, target)):
            raise PreflightError(f"Commercial game content is not allowed in PAL3 support inputs: {rel}")
        if rel not in downloaded:
            path = support_root / rel
            require_file(path)
            if not matches_file(path, item["size"], item["sha256"]):
                raise PreflightError(f"PAL3 support input differs from its manifest: {rel}")
        total += item["size"]
    if total != support.get("source_bytes") or "PAL3.exe" in target_names:
        raise PreflightError("PAL3 support manifest byte total or game-executable exclusion is inconsistent")
    actual_support = {p.relative_to(support_root) for p in support_root.rglob("*") if p.is_file()}
    expected_support = {Path(rel) for rel in seen - downloaded} | {
        support_manifest_path.relative_to(support_root), Path("zhangboyang-PAL3patch-README.md"),
    }
    if actual_support != expected_support:
        raise PreflightError("PAL3 support directory does not match its manifest and PAL3patch README")

    fonts = lock["fonts"]
    font = fonts["file"]
    font_manifest_path = ROOT / fonts["manifest"]["path"]
    require_file(font_manifest_path)
    if digest(font_manifest_path) != fonts["manifest"]["sha256"]:
        raise PreflightError("Retained SimSun source metadata differs from its pinned hash")
    font_readme = ROOT / fonts["readme"]["path"]
    require_file(font_readme)
    if digest(font_readme) != fonts["readme"]["sha256"]:
        raise PreflightError("Retained SimSun licensing/provenance note differs from its pinned hash")
    font_manifest = json.loads(font_manifest_path.read_text(encoding="utf-8"))
    listed = font_manifest.get("files", [])
    if (len(listed) != 1 or listed[0].get("file") != "simsun.ttc"
            or listed[0].get("size") != font["bytes"] or listed[0].get("sha256") != font["sha256"]):
        raise PreflightError("PAL3 needs only the pinned SimSun file selected by PAL3patch.conf")
    font_dir = font_manifest_path.parent
    actual_fonts = {p.name for p in font_dir.iterdir()
                    if p.is_file() and p.suffix.lower() in {".ttf", ".ttc", ".otf"}}
    if actual_fonts - {"simsun.ttc"}:
        raise PreflightError("inputs/fonts/ has unexpected font files")
    restore_dependencies(support_config, files, font, listed[0]["source"])

    runtime_lock = lock["runtime"]["manifest"]
    manifest_path = ROOT / runtime_lock["path"]
    if digest(manifest_path) != runtime_lock["sha256"]:
        raise PreflightError("Runtime manifest differs from its pinned hash")
    restore_runtime()
    runtime_manifest = load_runtime_manifest()
    print(f"[PASS] upstream Madeira tag v0.2.0 commit {EXPECTED_COMMIT}")
    print(f"[PASS] PAL3 patch and {len(source['required_submodules'])} pinned upstream dependencies")
    print(f"[PASS] Source build expects {len(source['linked_binary_sha256'])} link archives and {len(source['generated_input_sha256'])} FEX headers")
    print("[PASS] Madeira source files and StikJIT release are hash-pinned for temporary build staging")
    print(f"[PASS] {len(files)} PAL3 support files (no game executable or game archives)")
    print(f"[PASS] single SimSun font ({font['bytes']} bytes) and source/licensing metadata")
    print(f"[PASS] official runtime manifest and restored {len(runtime_manifest['files'])} runtime files")


def walk_objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk_objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_objects(child)


TOOLCHAIN_REQUIREMENTS = {
    "xcode": f"Xcode {EXPECTED_XCODE[0]}（构建号 {EXPECTED_XCODE[1]}）",
    "first_launch": "Xcode 软件许可与首次启动配置",
    "ios": f"iOS {EXPECTED_IOS_SDK} 真机 SDK（iphoneos）和 Clang",
    "metal": f"Metal Toolchain {EXPECTED_METAL[0]}（构建号 {EXPECTED_METAL[1]}）",
}


def metal_components(raw: str) -> list[tuple[str, str, str]]:
    decoder = json.JSONDecoder()
    for index, char in enumerate(raw):
        if char not in "[{":
            continue
        try:
            data, _ = decoder.raw_decode(raw[index:])
        except json.JSONDecodeError:
            continue
        return [
            (identifier, str(item.get("buildVersion", "")), str(item.get("status", "")).lower())
            for item in walk_objects(data)
            if (identifier := item.get("toolchainIdentifier", item.get("identifier")))
        ]
    return []


def query_toolchain(*command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    except OSError as exc:
        return subprocess.CompletedProcess(command, 1, "", str(exc))


def query_error(result: subprocess.CompletedProcess[str]) -> str:
    lines = (result.stderr.strip() or result.stdout.strip()).splitlines()
    return next((line.strip() for line in reversed(lines) if "error:" in line.lower()),
                lines[-1].strip() if lines else f"退出码 {result.returncode}")


def inspect_toolchain(env: dict[str, str]) -> dict[str, tuple[bool | None, str]]:
    checks = dict.fromkeys(TOOLCHAIN_REQUIREMENTS, (None, "选定所需版本的 Xcode 后检查。"))
    developer_dir = env.get("DEVELOPER_DIR")
    if not developer_dir:
        selected = query_toolchain("/usr/bin/xcode-select", "-p", env=env)
        developer_dir = selected.stdout.strip()
    xcodebuild = Path(developer_dir) / "usr/bin/xcodebuild"
    if not developer_dir or not os.access(xcodebuild, os.X_OK):
        checks["xcode"] = (False, f"在 {developer_dir or '当前开发工具路径'} 下找不到完整的 Xcode。")
        return checks

    env = {**env, "DEVELOPER_DIR": developer_dir}
    xcode = query_toolchain(str(xcodebuild), "-version", env=env)
    first_launch = query_toolchain(str(xcodebuild), "-checkFirstLaunchStatus", env=env)
    license_required = bool(xcode.returncode and "-license" in (xcode.stdout + xcode.stderr))
    pending = bool(first_launch.returncode) or license_required
    version = next((line.removeprefix("Xcode ") for line in xcode.stdout.splitlines()
                    if line.startswith("Xcode ")), "")
    build = next((line.removeprefix("Build version ") for line in xcode.stdout.splitlines()
                  if line.startswith("Build version ")), "")
    if xcode.returncode and pending:
        # Xcode may block -version while the license or system packages are pending.
        try:
            with (Path(developer_dir) / "../version.plist").open("rb") as stream:
                info = plistlib.load(stream)
            version, build = info.get("CFBundleShortVersionString"), info.get("ProductBuildVersion")
        except (OSError, ValueError, plistlib.InvalidFileException):
            pass
    if (version, build) != EXPECTED_XCODE:
        detail = f"检测到 Xcode {version}（构建号 {build}）。" if version and build else query_error(xcode)
        checks["xcode"] = (False, detail)
        return checks

    checks["xcode"] = (True, "")
    if xcode.returncode and not pending:
        checks["xcode"] = (False, query_error(xcode))
        return checks
    checks["first_launch"] = (not pending, "请阅读并同意协议，然后完成首次启动配置。" if pending else "")
    deferred = (None, "完成 Xcode 首次启动后复查。")

    sdk = query_toolchain("/usr/bin/xcrun", "--sdk", "iphoneos", "--show-sdk-version", env=env)
    sdk_version = sdk.stdout.strip()
    if sdk.returncode:
        checks["ios"] = deferred if pending else (False, f"无法查询 iphoneos SDK。{query_error(sdk)}")
    elif sdk_version != EXPECTED_IOS_SDK:
        checks["ios"] = (False, f"当前 iphoneos SDK 版本为 {sdk_version}。")
    else:
        clang = query_toolchain("/usr/bin/xcrun", "--sdk", "iphoneos", "--find", "clang", env=env)
        if clang.returncode:
            checks["ios"] = deferred if pending else (False, f"无法定位 iOS Clang。{query_error(clang)}")
        else:
            checks["ios"] = (True, "")

    metal = query_toolchain(str(xcodebuild), "-showComponent", "MetalToolchain", "-json", env=env)
    components = metal_components(metal.stdout)
    if not metal.returncode and (*EXPECTED_METAL, "installed") in components:
        checks["metal"] = (True, "")
    elif pending:
        checks["metal"] = deferred
    elif components:
        found = "；".join(f"{identifier}（{build}，{status}）" for identifier, build, status in components)
        checks["metal"] = (False, f"检测到 {found}。")
    else:
        detail = f" {query_error(metal)}" if metal.returncode else ""
        checks["metal"] = (False, "未检测到所需版本。" + detail)
    return checks


def verify_toolchain(env: dict[str, str] | None = None) -> None:
    if platform.system() != "Darwin":
        raise PreflightError("This project requires macOS and Xcode")
    checks = inspect_toolchain(os.environ if env is None else env)
    problems = [f"{TOOLCHAIN_REQUIREMENTS[name]}  {detail}" for name, (ready, detail) in checks.items() if not ready]
    if problems:
        raise PreflightError("请运行 ./build.sh --check 查看安装方法。\n" + "\n".join(problems))
    print("[通过] " + "、".join(TOOLCHAIN_REQUIREMENTS.values()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs-only", action="store_true", help="Verify files/runtime without querying Xcode")
    args = parser.parse_args()
    try:
        verify_inputs()
        if not args.inputs_only:
            verify_toolchain()
        return 0
    except (PreflightError, OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"preflight: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
