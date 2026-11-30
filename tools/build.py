#!/usr/bin/env python3
"""Build an unsigned support-only PAL3 IPA with optional PAL3Gamepad plugin."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile
import zlib

sys.dont_write_bytecode = True

from check_build_environment import check_build_environment
from preflight import DEPENDENCIES, LOCK_PATH, PreflightError, downloaded_support_paths, matches_file
from native import stage_native_outputs
from source import SourceError, digest, stage_patched_source
from xcode_cache import local_work_root, xcode_cache

ROOT = Path(__file__).resolve().parents[1]
LOCAL = local_work_root()
INPUTS = ROOT / "inputs"
SUPPORT = INPUTS / "pal3-support"
SUPPORT_MANIFEST = SUPPORT / "manifest.json"
FONT = DEPENDENCIES / "fonts/simsun.ttc"
FONT_MANIFEST = INPUTS / "fonts/windows-fonts.json"
FONT_README = INPUTS / "fonts/README.md"
OUTPUT_DIR = ROOT / "bin"
OUTPUT = OUTPUT_DIR / "pal3.ipa"
SIDECAR = OUTPUT_DIR / "pal3.ipa.sha256"
LOCK = LOCAL / ".pal3-2-ios.lock"
TOOLCHAIN = "com.apple.dt.toolchain.Metal.32023.922.4"
WINE_LGPL_SHA256 = "e237fa56668030e928551ddd60f05df5fe957f75eab874bbd017e085ed722e7c"
SUPPORT_TARGETS = {
    "PAL3.dll",
    "PAL3patch.conf",
    "PAL3patch.dll",
    "config.ini",
}
USER_SETTINGS = ["PAL3patch.conf", "config.ini", "plugins/PAL3Gamepad.toml"]
REPLACED_GAME_FILES = {name.casefold() for name in SUPPORT_TARGETS} | {"d3d9.dll", "wined3d.dll"}


class BuildError(RuntimeError):
    pass


def _clear_stale_lock() -> None:
    if not LOCK.exists() and not LOCK.is_symlink():
        return
    if LOCK.is_symlink() or not LOCK.is_dir():
        return
    owner = LOCK / "pid"
    if owner.is_symlink() or not owner.is_file():
        if not os.listdir(LOCK):
            try:
                LOCK.rmdir()
            except OSError:
                pass
        return
    try:
        pid = int(owner.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return
    if pid <= 0 or pid == os.getpid():
        return
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        try:
            owner.unlink()
            LOCK.rmdir()
            print(f"Removed stale build lock for exited PID {pid}.", flush=True)
        except OSError:
            pass
    except PermissionError:
        pass


def acquire_build_lock() -> None:
    local_work_root(create=True)
    _clear_stale_lock()
    try:
        LOCK.mkdir()
    except FileExistsError as exc:
        owner = LOCK / "pid"
        detail = owner.read_text(encoding="utf-8").strip() if owner.is_file() and not owner.is_symlink() else "unknown"
        raise BuildError(f"A build or cleanup may already be running (PID {detail}, lock {LOCK}).") from exc
    (LOCK / "pid").write_text(f"{os.getpid()}\n", encoding="utf-8")


def release_build_lock() -> None:
    if LOCK.is_symlink() or not LOCK.is_dir():
        return
    pid = LOCK / "pid"
    if pid.is_file() and not pid.is_symlink():
        pid.unlink()
    try:
        LOCK.rmdir()
    except OSError:
        pass


def prefix_font_defaults(archive_path: Path) -> list[dict[str, object]]:
    source = json.loads(LOCK_PATH.read_text(encoding="utf-8"))["source"]
    expected = source["source_files"]["app/Madeira/prefix-template.tar.gz"]
    if (not archive_path.is_file() or archive_path.stat().st_size != expected["bytes"]
            or digest(archive_path) != expected["sha256"]):
        raise BuildError("Staged Madeira Wine prefix template failed its source pin")
    entries: list[dict[str, object]] = []
    with tarfile.open(archive_path, "r:gz") as archive:
        for member in archive.getmembers():
            parts = PurePosixPath(member.name).parts
            if (not member.isfile() or len(parts) < 3
                    or tuple(part.lower() for part in parts[-3:-1]) != ("windows", "fonts")):
                continue
            name = parts[-1]
            if PurePosixPath(name).suffix.lower() not in {".ttf", ".ttc"}:
                continue
            stream = archive.extractfile(member)
            if stream is None:
                raise BuildError(f"Could not read Wine prefix font baseline: {member.name}")
            h = hashlib.sha256()
            size = 0
            with stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    size += len(chunk)
                    h.update(chunk)
            if size != member.size:
                raise BuildError(f"Wine prefix font size differs: {member.name}")
            entries.append({"path": name, "size": size, "sha256": h.hexdigest()})
    entries.sort(key=lambda item: str(item["path"]))
    if len({item["path"] for item in entries}) != len(entries):
        raise BuildError("The Wine prefix template has duplicate font names.")
    return entries


def prompt_payload(label: str, guidance: str, optional: bool = False) -> Path | None:
    print(f"\n{label}\n{guidance}")
    prompt = "文件夹或 .zip 路径（回车跳过）: " if optional else "文件夹或 .zip 路径: "
    while True:
        try:
            raw = input(prompt).strip()
        except EOFError as exc:
            if optional:
                return None
            raise BuildError("需要在交互式终端中选择插件文件夹或 ZIP。") from exc
        if not raw and optional:
            return None
        path_text = raw.strip().strip("\"'“”‘’")
        if not path_text:
            if optional:
                return None
            print("请输入文件夹或 ZIP 路径。")
            continue
        path_options = [path_text]
        try:
            shell_parts = shlex.split(path_text)
        except ValueError:
            shell_parts = []
        if len(shell_parts) == 1 and shell_parts[0] != path_text:
            path_options.append(shell_parts[0])
        candidate = next(
            (Path(value).expanduser() for value in path_options
             if Path(value).expanduser().is_dir() or Path(value).expanduser().is_file()),
            Path(path_options[0]).expanduser(),
        )
        if not candidate.is_dir() and not candidate.is_file():
            print("文件或目录不存在，请重试。支持直接拖入终端生成的反斜杠转义路径。")
            continue
        candidate = candidate.resolve()
        if candidate.is_file() and candidate.suffix.casefold() != ".zip":
            print("文件格式不支持，请选择文件夹或 .zip 文件。")
            continue
        return candidate


def unpack_zip(source: Path, destination: Path) -> Path:
    max_files = 100_000
    max_uncompressed_bytes = 8 * 1024**3
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            if len(entries) > max_files:
                raise BuildError(f"ZIP 文件包含过多条目（上限 {max_files}）。")
            total = sum(info.file_size for info in entries if not info.is_dir())
            if total > max_uncompressed_bytes:
                raise BuildError("ZIP 解压后超过 8 GiB，请选择已解压的目录。")
            destination.mkdir(parents=True)
            destination_root = destination.resolve()
            seen: set[str] = set()
            actual_total = 0
            for info in entries:
                raw_name = info.filename
                if not raw_name or "\x00" in raw_name:
                    raise BuildError("ZIP 中有空文件名或无效文件名。")
                normalized = raw_name.replace("\\", "/")
                member = PurePosixPath(normalized)
                parts = member.parts
                if (member.is_absolute() or not parts or any(part in {"..", "."} for part in parts)
                        or any(":" in part for part in parts)):
                    raise BuildError(f"ZIP 中有不安全路径：{raw_name}")
                key = "/".join(parts).casefold()
                if key in seen:
                    raise BuildError(f"ZIP 中有重复路径：{raw_name}")
                seen.add(key)
                mode = info.external_attr >> 16
                file_type = stat.S_IFMT(mode)
                if stat.S_ISLNK(mode) or file_type not in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG):
                    raise BuildError(f"ZIP 中有不支持的特殊文件：{raw_name}")
                target = destination.joinpath(*parts)
                try:
                    target.resolve(strict=False).relative_to(destination_root)
                except ValueError as exc:
                    raise BuildError(f"ZIP 路径越出解压目录：{raw_name}") from exc
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with archive.open(info) as stream, target.open("xb") as output:
                    while True:
                        chunk = stream.read(1024 * 1024)
                        if not chunk:
                            break
                        if written + len(chunk) > info.file_size or actual_total + len(chunk) > max_uncompressed_bytes:
                            raise BuildError("ZIP 实际解压数据超过清单大小或 8 GiB 上限。")
                        output.write(chunk)
                        written += len(chunk)
                        actual_total += len(chunk)
                if written != info.file_size:
                    raise BuildError(f"ZIP 文件长度不符：{raw_name}")
    except (OSError, EOFError, zipfile.BadZipFile, RuntimeError, zlib.error) as exc:
        if isinstance(exc, BuildError):
            raise
        raise BuildError(f"无法安全解压 ZIP：{source.name}: {exc}") from exc
    return destination


def zip_member_count(source: Path, filename: str) -> int:
    try:
        with zipfile.ZipFile(source) as archive:
            return sum(
                1 for info in archive.infolist()
                if not info.is_dir()
                and PurePosixPath(info.filename.replace("\\", "/")).name.casefold() == filename.casefold()
            )
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise BuildError(f"无法读取 ZIP 文件：{source.name}: {exc}") from exc


def materialize_payload(source: Path, destination: Path) -> Path:
    if source.is_dir():
        return source
    return unpack_zip(source, destination)


def source_files(root: Path) -> list[Path]:
    files: list[Path] = []
    def walk_error(error: OSError) -> None:
        raise BuildError(f"无法读取游戏或模组目录：{error}") from error

    for directory, dirs, names in os.walk(root, followlinks=False, onerror=walk_error):
        current = Path(directory)
        for name in list(dirs):
            item = current / name
            if item.is_symlink():
                raise BuildError(f"游戏或模组目录包含符号链接，不能安全打包：{item.relative_to(root)}")
        for name in names:
            item = current / name
            if item.is_symlink() or not stat.S_ISREG(item.lstat().st_mode):
                raise BuildError(f"游戏或模组目录包含非普通文件，不能安全打包：{item.relative_to(root)}")
            files.append(item)
    return sorted(files, key=lambda item: item.relative_to(root).as_posix().casefold())


def copy_mod_tree(source: Path, plugin_target: Path) -> list[Path]:
    files = source_files(source)
    dlls = [item for item in files if item.name.casefold() == "pal3gamepad.dll"]
    if len(dlls) != 1:
        raise BuildError(f"手柄插件文件夹必须恰有一个 PAL3Gamepad.dll，找到 {len(dlls)} 个。")
    copied: list[Path] = []
    for item in files:
        relative = item.relative_to(source)
        target = (plugin_target / "PAL3Gamepad.dll" if item == dlls[0]
                  else plugin_target / relative)
        if target.exists() and item.name.casefold() != "pal3gamepad.dll":
            raise BuildError(f"手柄模组文件与游戏目录冲突：{target.relative_to(plugin_target.parent)}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        copied.append(target)
    return copied


def stage_game_support(run: Path, app_source: Path, mod_source: Path | None) -> Path:
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    downloaded = downloaded_support_paths(lock["pal3_support"])
    if not SUPPORT_MANIFEST.is_file():
        raise BuildError(f"PAL3 support manifest is missing: {SUPPORT_MANIFEST}")
    original = json.loads(SUPPORT_MANIFEST.read_text(encoding="utf-8"))
    if original.get("mode") != "support-only" or original.get("requires_external_executable") is not True:
        raise BuildError("PAL3 adapter manifest must describe the four support files")
    files = original.get("files", [])
    if len(files) != len(SUPPORT_TARGETS) or len(files) != original.get("source_file_count"):
        raise BuildError(f"PAL3 support-file inventory must contain exactly {len(SUPPORT_TARGETS)} entries")
    if {item["target"] for item in files} != SUPPORT_TARGETS:
        raise BuildError("PAL3 support manifest differs from the declared adapter inventory")

    support_root = run / "game-resource"
    game_root = support_root / "PAL3"
    if support_root.exists():
        raise BuildError(f"Refusing to overwrite PAL3 package staging directory: {support_root}")
    game_root.mkdir(parents=True)
    staged_files: dict[str, dict[str, object]] = {}

    if mod_source is not None:
        plugin_root = game_root / "plugins"
        plugin_root.mkdir(parents=True, exist_ok=True)
        mod_files = copy_mod_tree(mod_source, plugin_root)
        for staged in mod_files:
            relative = staged.relative_to(game_root).as_posix()
            staged_files[relative] = {
                "path": relative,
                "size": staged.stat().st_size,
                "sha256": digest(staged),
            }

    support_items: dict[str, dict[str, object]] = {}
    for source_item in files:
        source_rel, target_rel = source_item["path"], source_item["target"]
        input_root = DEPENDENCIES / "pal3-support" if source_rel in downloaded else SUPPORT
        source = input_root / source_rel
        if not matches_file(source, source_item["size"], source_item["sha256"]):
            raise BuildError(f"PAL3 support input failed its manifest: {source_rel}")
        target = game_root / target_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        os.chmod(target, 0o644)
        support_items[target_rel] = {
            "path": target_rel,
            "size": target.stat().st_size,
            "sha256": digest(target),
        }
    staged_files.update(support_items)

    ordered_files = [staged_files[path] for path in sorted(staged_files, key=str.casefold)]
    source_bytes = sum(int(item["size"]) for item in ordered_files)

    manifest = {
        "mode": "support-only",
        "requires_external_executable": True,
        "gamepad_included": mod_source is not None,
        "preserve_existing": USER_SETTINGS,
        "source_file_count": len(ordered_files),
        "source_bytes": source_bytes,
        "files": ordered_files,
    }
    (support_root / "PalGameManifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    font_root = support_root / "Pal3WineFonts"
    font_root.mkdir()
    font_pin = lock["fonts"]["file"]
    if not matches_file(FONT, font_pin["bytes"], font_pin["sha256"]):
        raise BuildError(f"Downloaded SimSun font failed its pinned size/SHA-256: {FONT}")
    font_target = font_root / "simsun.ttc"
    shutil.copy2(FONT, font_target)
    os.chmod(font_target, 0o644)
    font_files = [{"path": "simsun.ttc", "size": font_target.stat().st_size, "sha256": digest(font_target)}]
    if font_files[0]["sha256"] != font_pin["sha256"]:
        raise BuildError("SimSun font changed while it was copied to the package staging directory")
    metadata = []
    for source, target_name in ((FONT_README, "README.md"), (FONT_MANIFEST, "windows-fonts.json")):
        if not source.is_file():
            raise BuildError(f"SimSun provenance/licensing metadata is missing: {source}")
        target = font_root / target_name
        shutil.copy2(source, target)
        os.chmod(target, 0o644)
        metadata.append({"path": target_name, "size": target.stat().st_size, "sha256": digest(target)})
    font_manifest = {
        "source": "PAL3patch.conf uireplacefont_facename selects SimSun (simsun.ttc)",
        "notice": "Pal3WineFonts/README.md",
        "source_file_count": 1,
        "source_bytes": font_files[0]["size"],
        "files": font_files,
        "known_wine_defaults": prefix_font_defaults(app_source / "Madeira/prefix-template.tar.gz"),
        "metadata": metadata,
    }
    (support_root / "PalWineFontsManifest.json").write_text(
        json.dumps(font_manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return support_root


def run_logged(command: list[str], log: Path, env: dict[str, str]) -> None:
    with log.open("x", encoding="utf-8") as stream:
        result = subprocess.run(command, env=env, stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        tail = "\n".join(log.read_text(errors="replace").splitlines()[-50:])
        raise BuildError(f"Command failed ({result.returncode}); log: {log}\n{tail}")


def verify_package_app(app: Path) -> dict[str, object]:
    manifest_path = app / "PalGameManifest.json"
    font_manifest_path = app / "PalWineFontsManifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("mode") != "support-only" or manifest.get("requires_external_executable") is not True:
        raise BuildError("The staged PAL3 manifest does not describe the support-only mode.")
    files = manifest.get("files", [])
    targets = {item["path"] for item in files}
    if (len(files) != manifest.get("source_file_count") or len(targets) != len(files)
            or not SUPPORT_TARGETS <= targets or "PAL3.exe" in targets
            or manifest.get("preserve_existing") != USER_SETTINGS):
        raise BuildError("The PAL3 package manifest differs from the support-only adapter inventory.")
    total = 0
    for item in files:
        path = app / "PAL3" / item["path"]
        if not path.is_file() or path.stat().st_size != item["size"]:
            raise BuildError(f"Bundled PAL3 file is missing or has the wrong size: {item['path']}")
        if item.get("sha256") and digest(path) != item["sha256"]:
            raise BuildError(f"Bundled PAL3 adapter/plugin file failed SHA-256 verification: {item['path']}")
        total += item["size"]
    if total != manifest.get("source_bytes"):
        raise BuildError("PAL3 file inventory byte total differs from the package manifest.")
    actual = {p.relative_to(app / "PAL3").as_posix() for p in (app / "PAL3").rglob("*") if p.is_file()}
    if actual != targets:
        raise BuildError(f"PAL3 bundle differs from its file inventory: missing={sorted(targets - actual)}, unexpected={sorted(actual - targets)}")
    if manifest.get("gamepad_included") is True:
        if "plugins/PAL3Gamepad.dll" not in targets:
            raise BuildError("The selected gamepad mod is missing from PAL3/plugins/.")
    elif targets != SUPPORT_TARGETS:
        raise BuildError("Unexpected extra files in PAL3 support-only bundle without gamepad mod.")

    font_manifest = json.loads(font_manifest_path.read_text(encoding="utf-8"))
    font_files = font_manifest.get("files", [])
    if len(font_files) != font_manifest.get("source_file_count"):
        raise BuildError("Wine font manifest count does not match.")
    font_total = 0
    for item in font_files:
        path = app / "Pal3WineFonts" / item["path"]
        if not path.is_file() or path.stat().st_size != item["size"] or digest(path) != item["sha256"]:
            raise BuildError(f"Bundled Wine font failed verification: {item['path']}")
        font_total += item["size"]
    if (len(font_files) != 1 or font_files[0].get("path") != "simsun.ttc"
            or font_total != font_manifest.get("source_bytes")):
        raise BuildError("The Wine font overlay count/bytes or required SimSun font is missing.")
    allowed_metadata = {x["path"] for x in font_manifest.get("metadata", [])}
    for item in font_manifest.get("metadata", []):
        path = app / "Pal3WineFonts" / item["path"]
        if item["path"] not in {"README.md", "windows-fonts.json"} or not path.is_file() or digest(path) != item["sha256"]:
            raise BuildError(f"Wine font source/license metadata failed verification: {item['path']}")
    actual_fonts = {p.name for p in (app / "Pal3WineFonts").iterdir() if p.is_file()}
    if actual_fonts != {x["path"] for x in font_files} | allowed_metadata:
        raise BuildError("Wine font overlay has unexpected/missing files.")

    with (app / "Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    if info.get("CFBundleIdentifier") != "local.pal3-2-ios.pal3" or info.get("UIFileSharingEnabled") is not True:
        raise BuildError("App bundle identity or Files document sharing setting is incorrect.")
    if (app / "_CodeSignature").exists() or (app / "embedded.mobileprovision").exists():
        raise BuildError("Candidate app contains a signature or provisioning profile.")
    for path in ("PlugIns/MadeiraJITHelper.appex", "PlugIns/MadeiraMemoryHost.appex",
                 "Frameworks/StikJIT.framework/StikJIT", "legal/LICENSE", "legal/THIRD-PARTY-NOTICES.md"):
        if not (app / path).exists():
            raise BuildError(f"Required helper/runtime/license file is missing: {path}")
    if not matches_file(app / "legal/LICENSES/LGPL-2.1.txt", 26434, WINE_LGPL_SHA256):
        raise BuildError("The package is missing the verified Wine LGPL 2.1 license text")
    support_bytes = sum(int(item["size"]) for item in files if item["path"] in SUPPORT_TARGETS)
    return {"mod_files": len(files) - len(SUPPORT_TARGETS), "mod_bytes": total - support_bytes,
            "support_files": len(SUPPORT_TARGETS), "support_bytes": support_bytes,
            "fonts": len(font_files), "font_bytes": font_total,
            "bundle_id": info["CFBundleIdentifier"]}


def verify_candidate(ipa: Path, run: Path, env: dict[str, str]) -> dict[str, object]:
    with zipfile.ZipFile(ipa) as archive:
        bad = archive.testzip()
        if bad is not None:
            raise BuildError(f"IPA CRC validation failed: {bad}")
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise BuildError("IPA contains duplicate ZIP entry names.")
        app_info_name = "Payload/PAL3.app/Info.plist"
        if app_info_name not in names:
            raise BuildError("IPA is missing Payload/PAL3.app/Info.plist.")
        paths = {name[len("Payload/PAL3.app/"):] for name in names if name.startswith("Payload/PAL3.app/")}
        if any(path.startswith("_CodeSignature/") for path in paths) or "embedded.mobileprovision" in paths:
            raise BuildError("The IPA has a signature or provisioning profile.")
        if "PAL3/PAL3.exe" in paths:
            raise BuildError("The support-only IPA unexpectedly contains PAL3.exe.")

    extract = run / "verification"
    extract.mkdir()
    subprocess.run(["/usr/bin/ditto", "-x", "-k", str(ipa), str(extract)], env=env, check=True)
    app = extract / "Payload/PAL3.app"
    detail = verify_package_app(app)
    detail["sha256"] = digest(ipa)
    detail["bytes"] = ipa.stat().st_size
    detail["archive_entries"] = len(names)
    return detail


def main(run_id: str | None = None) -> int:
    if OUTPUT_DIR.is_symlink() or (OUTPUT_DIR.exists() and not OUTPUT_DIR.is_dir()):
        raise BuildError(f"Expected a real output directory: {OUTPUT_DIR}")
    if OUTPUT.exists() or OUTPUT.is_symlink() or SIDECAR.exists() or SIDECAR.is_symlink():
        raise BuildError(f"Refusing to replace existing output: {OUTPUT} or {SIDECAR}")
    os.environ.pop("TOOLCHAINS", None)
    os.environ.update(check_build_environment(install_tools=True))
    while True:
        mod_input = prompt_payload(
            "选择 PAL3Gamepad 触控/手柄插件文件夹或 ZIP（可选）",
            "在 Windows PC 的 Steam 客户端订阅并下载创意工坊项目 3750452312，再选择其中包含 PAL3Gamepad.dll 和作者说明的文件夹或 ZIP。Steam 常见下载路径：steamapps/workshop/content/1536070/3750452312/。\n"
            "Steam 创意工坊：https://steamcommunity.com/sharedfiles/filedetails/?id=3750452312\n"
            "作者发布说明：https://www.bilibili.com/video/BV1JCHT6kEug/\n"
            "若暂不打包该插件，直接回车跳过。",
            optional=True,
        )
        if mod_input is None:
            break
        try:
            if mod_input.is_dir():
                plugin_count = sum(item.name.casefold() == "pal3gamepad.dll" for item in source_files(mod_input))
            else:
                plugin_count = zip_member_count(mod_input, "PAL3Gamepad.dll")
        except BuildError as exc:
            print(f"{exc}，请重新选择。")
            continue
        if plugin_count != 1:
            print(f"请选择恰含一个 PAL3Gamepad.dll 的目录或 ZIP；当前找到 {plugin_count} 个。")
            continue
        break
    run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", run_id):
        raise BuildError("Run ID must use UTC format YYYYMMDDTHHMMSSZ.")
    run = LOCAL / "runs" / run_id
    if run.exists() or run.is_symlink():
        raise BuildError(f"Build run already exists; preserving it: {run}")
    run.mkdir(parents=True)
    print(f"Local build workspace: {run}", flush=True)
    selected_inputs = run / "selected-inputs"
    selected_inputs.mkdir()
    mod_source = (materialize_payload(mod_input, selected_inputs / "gamepad-zip")
                  if mod_input is not None else None)
    if mod_source is not None:
        plugin_matches = [item for item in source_files(mod_source)
                          if item.name.casefold() == "pal3gamepad.dll"]
        if len(plugin_matches) != 1:
            raise BuildError(f"模组 ZIP 解压后应恰有一个 PAL3Gamepad.dll，当前找到 {len(plugin_matches)} 个。")
    for name in ("tmp", "candidate", "results", "cache"):
        (run / name).mkdir()
    (run / "cache/clang-module").mkdir()
    (run / "cache/swift-module").mkdir()
    (run / "cache/sdk-stat").mkdir()
    env = os.environ.copy()
    env.pop("TOOLCHAINS", None)
    env["TMPDIR"] = str(run / "tmp")
    env["TMP"] = str(run / "tmp")
    env["TEMP"] = str(run / "tmp")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["CLANG_MODULE_CACHE_PATH"] = str(run / "cache/clang-module")
    env["SWIFT_MODULECACHE_PATH"] = str(run / "cache/swift-module")
    env["SDK_STAT_CACHE_DIR"] = str(run / "cache/sdk-stat")
    env["PALIOS_BUILD_ID"] = run_id

    preflight = subprocess.run([sys.executable, str(ROOT / "tools/preflight.py"), "--inputs-only"],
                               env=env, capture_output=True, text=True)
    if preflight.returncode:
        raise BuildError("Pinned input preflight failed:\n" + preflight.stdout + preflight.stderr)
    print(preflight.stdout, end="", flush=True)
    app_source = stage_patched_source(run)
    source_lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))["source"]
    source_cache = LOCAL / "source-cache" / f"madeira-{source_lock['tag_commit']}"
    native = stage_native_outputs(source_cache, app_source.parent, source_lock, run, env)
    support_root = stage_game_support(run, app_source, mod_source)
    (run / "source-link-inputs.json").write_text(json.dumps({
        "upstream": {"url": source_lock["repo_url"], "tag": source_lock["tag"], "commit": source_lock["tag_commit"]},
        "patch": source_lock["patch"],
        "inputs": [{"path": path, "sha256": native["outputs"][path]}
                   for path in sorted(source_lock["linked_binary_sha256"])],
        "generated_fex_inputs": {path: native["outputs"][path]
                                 for path in source_lock["generated_input_sha256"]},
        "native_build": "native-build.json",
        "upstream_tracked_inputs": source_lock["source_files"],
        "stikjit_release": source_lock["stikjit_release"],
    }, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    archive = run / "Pal3.xcarchive"
    xcode_work = xcode_cache(ROOT, create=True) / run_id
    xcode_work.mkdir(mode=0o700)
    xcode_env = env.copy()
    for name, directory in (
        ("TMPDIR", "tmp"), ("CLANG_MODULE_CACHE_PATH", "clang-module"),
        ("SWIFT_MODULECACHE_PATH", "swift-module"), ("SDK_STAT_CACHE_DIR", "sdk-stat"),
    ):
        target = xcode_work / directory
        target.mkdir()
        xcode_env[name] = str(target)
    xcode_env.update(TMP=xcode_env["TMPDIR"], TEMP=xcode_env["TMPDIR"])
    derived = xcode_work / "derived-data"
    print(f"Xcode DerivedData: {derived}", flush=True)
    result = run / "results/Pal3.xcresult"
    xcode_command = [
        "xcodebuild", "-toolchain", TOOLCHAIN,
        "-project", str(app_source / "Madeira.xcodeproj"),
        "-scheme", "Madeira", "-configuration", "Debug",
        "-destination", "generic/platform=iOS",
        "-archivePath", str(archive), "-derivedDataPath", str(derived),
        "-resultBundlePath", str(result),
        "MADEIRA_BUNDLE_IDENTIFIER=local.pal3-2-ios.pal3",
        "CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO", "CODE_SIGN_IDENTITY=", "archive",
    ]
    run_logged(xcode_command, run / "xcodebuild.log", xcode_env)

    package_dir = run / "package"
    staged_app = package_dir / "staged/Payload/PAL3.app"
    staged_app.parent.mkdir(parents=True)
    subprocess.run(["/usr/bin/ditto", str(archive / "Products/Applications/Madeira.app"), str(staged_app)],
                   env=env, check=True)
    if (staged_app / "PAL3").exists() or (staged_app / "PalGameManifest.json").exists():
        raise BuildError("The compiled app unexpectedly already contains PAL3 game resources.")
    shutil.copytree(support_root / "PAL3", staged_app / "PAL3")
    shutil.copy2(support_root / "PalGameManifest.json", staged_app / "PalGameManifest.json")
    shutil.copytree(support_root / "Pal3WineFonts", staged_app / "Pal3WineFonts")
    shutil.copy2(support_root / "PalWineFontsManifest.json", staged_app / "PalWineFontsManifest.json")
    subprocess.run([sys.executable, str(ROOT / "tools/stage_runtime.py"), "--app", str(staged_app)],
                   env=env, check=True)
    candidate = run / "candidate/pal3.ipa"
    subprocess.run(["/usr/bin/zip", "-qry", "-X", str(candidate), "Payload"],
                   cwd=staged_app.parent.parent, env=env, check=True)
    detail = verify_candidate(candidate, run, env)

    if OUTPUT_DIR.is_symlink() or (OUTPUT_DIR.exists() and not OUTPUT_DIR.is_dir()):
        raise BuildError(f"Expected a real output directory: {OUTPUT_DIR}")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    publish_stage = OUTPUT_DIR / f".{OUTPUT.name}.{run_id}.publish"
    sidecar_temp = OUTPUT_DIR / f".{SIDECAR.name}.{run_id}.publish"
    try:
        with candidate.open("rb") as src_stream, publish_stage.open("xb") as dst_stream:
            shutil.copyfileobj(src_stream, dst_stream, length=4 * 1024 * 1024)
            dst_stream.flush()
            os.fsync(dst_stream.fileno())
        os.chmod(publish_stage, 0o644)
        if digest(publish_stage) != detail["sha256"]:
            raise BuildError("Output staging copy differs from the verified candidate IPA.")
        with sidecar_temp.open("x", encoding="utf-8") as sidecar_stream:
            sidecar_stream.write(f"{detail['sha256']}  {OUTPUT.name}\n")
            sidecar_stream.flush()
            os.fsync(sidecar_stream.fileno())
        os.chmod(sidecar_temp, 0o644)
        os.replace(publish_stage, OUTPUT)
        os.replace(sidecar_temp, SIDECAR)
    except Exception:
        publish_stage.unlink(missing_ok=True)
        sidecar_temp.unlink(missing_ok=True)
        raise

    report = (
        f"# PAL3 unsigned support-only IPA {run_id}\n\n"
        f"- IPA: `{OUTPUT}`\n- SHA-256: `{detail['sha256']}`\n- Bytes: `{detail['bytes']}`\n"
        f"- Bundle ID: `{detail['bundle_id']}`\n- PAL3 adapter/support files: `{detail['support_files']}` ({detail['support_bytes']} bytes)\n"
        f"- Optional gamepad/touch plugin files: `{detail['mod_files']}` files ({detail['mod_bytes']} bytes)\n"
        f"- Wine fonts: `{detail['fonts']}` ({detail['font_bytes']} bytes; SimSun only)\n"
        "- Source: upstream Madeira v0.2.0 pinned commit 5fda6a0e9543e5de1df010aff35748ab913fd0d9 plus patches/madeira-v0.2.0-pal3.patch\n"
        "- Native link inputs: 16 static libraries and four FEX headers, generated from pinned sources (native-build.json)\n"
        "- Game payload: not bundled; user copies the PAL3 folder to `仙剑奇侠传3/wine/drive_c/PAL3` in the iOS Files app\n- Signing/provisioning: none\n"
        "- Adapter files: `PAL3.dll`, `PAL3patch.conf`, `PAL3patch.dll`, and `config.ini`.\n"
        f"- Xcode archive: `{archive}`\n- Derived data: `{derived}`\n- Result bundle: `{result}`\n"
        f"- Validation report: `{run / 'validation-report.json'}`\n"
    )
    (run / "validation-report.md").write_text(report, encoding="utf-8")
    (run / "validation-report.json").write_text(json.dumps(detail, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(f"\nUnsigned IPA: {OUTPUT}")
    print(f"SHA-256: {detail['sha256']}")
    print(f"PAL3 adapter files: {detail['support_files']}; optional plugin files: {detail['mod_files']}; fonts: {detail['fonts']}")
    print(f"Validation report: {run / 'validation-report.md'}")
    print(
        "\n============================================================\n"
        "游戏文件手动放置说明（本安装包不含游戏本体）：\n"
        "1. 将 bin/pal3.ipa 签名安装到设备后，先打开一次「仙剑奇侠传3」应用\n"
        "   （首次打开会自动在「文件」App 中生成应用目录及 wine/drive_c 目录）。\n"
        "2. 打开 iPhone / iPad 的「文件」App，将完整的 Windows《仙剑奇侠传三》游戏文件夹复制到：\n"
        "   我的 iPhone / 仙剑奇侠传3 / wine / drive_c / PAL3\n"
        "   （英文系统路径：On My iPhone / Pal3 / wine / drive_c / PAL3）\n"
        "3. 返回应用即可直接开始游戏。\n"
        "============================================================",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="build.sh", description=__doc__)
    parser.add_argument("--run-id", help="Unique UTC ID YYYYMMDDTHHMMSSZ; defaults to current UTC second")
    parser.add_argument("--check", action="store_true", help="仅检查并列出编译环境和安装方法")
    args = parser.parse_args()
    locked = False
    try:
        if args.check:
            check_build_environment()
            raise SystemExit(0)
        acquire_build_lock()
        locked = True
        raise SystemExit(main(args.run_id))
    except (BuildError, PreflightError, SourceError, OSError) as exc:
        print(f"pal3-2-ios build: {exc}", file=sys.stderr)
        raise SystemExit(1)
    except subprocess.CalledProcessError as exc:
        print(f"pal3-2-ios build: command failed ({exc.returncode}): {exc.cmd}", file=sys.stderr)
        raise SystemExit(exc.returncode or 1)
    except (EOFError, KeyboardInterrupt):
        print("\npal3-2-ios build: 已中止。", file=sys.stderr)
        raise SystemExit(130)
    finally:
        if locked:
            release_build_lock()
