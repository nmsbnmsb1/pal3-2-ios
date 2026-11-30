#!/usr/bin/env python3
"""Fetch the pinned Madeira source and stage the PAL3 integration under .local."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.request import Request, urlopen
import zipfile
from pathlib import PurePosixPath

from xcode_cache import local_work_root

ROOT = Path(__file__).resolve().parents[1]
LOCAL = local_work_root()
LOCK_PATH = ROOT / "tools/inputs.lock.json"


class SourceError(RuntimeError):
    pass


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _run(command: list[str], *, env: dict[str, str], log: Path, cwd: Path | None = None) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        result = subprocess.run(command, cwd=cwd, env=env, stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        tail = "\n".join(log.read_text(errors="replace").splitlines()[-50:])
        raise SourceError(f"Command failed ({result.returncode}); log: {log}\n{tail}")


def _git(repo: Path, *args: str, env: dict[str, str], log: Path) -> str:
    try:
        return subprocess.check_output(["git", "-C", str(repo), *args], env=env, text=True).strip()
    except subprocess.CalledProcessError as exc:
        raise SourceError(f"Could not verify pinned source checkout {repo}: git {args[0]}") from exc


def _under_local(path: Path) -> None:
    base = local_work_root(create=True)
    try:
        path.resolve(strict=False).relative_to(base.resolve())
    except ValueError as exc:
        raise SourceError(f"Generated source path must stay under {base}: {path}") from exc


def _validate_checkout(repo: Path, lock: dict, env: dict[str, str], log: Path) -> None:
    source = lock["source"]
    commit = source["tag_commit"]
    if _git(repo, "rev-parse", "HEAD", env=env, log=log) != commit:
        raise SourceError(f"Madeira source cache is not pinned at {commit}: {repo}")
    origin = _git(repo, "remote", "get-url", "origin", env=env, log=log)
    if origin.rstrip("/") not in {source["repo_url"], source["repo_url"].removesuffix(".git")}:
        raise SourceError(f"Unexpected Madeira source origin in cache: {origin}")
    if _git(repo, "status", "--porcelain", "--untracked-files=all", env=env, log=log):
        raise SourceError(f"Pinned Madeira source cache has local changes; preserving it: {repo}")
    for relative, expected in source["required_submodules"].items():
        path = repo / relative
        if not path.is_dir() or path.is_symlink():
            raise SourceError(f"Pinned source dependency has not been populated: {relative}")
        actual = _git(path, "rev-parse", "HEAD", env=env, log=log)
        if actual != expected:
            raise SourceError(f"Pinned source dependency {relative} is {actual}, expected {expected}")


def _populate_submodules(repo: Path, pins: dict, env: dict[str, str], log: Path) -> None:
    for relative, expected in pins.items():
        root, _, nested = relative.partition("/")
        parent = repo / root if nested else repo
        member = nested or root
        child = parent / member
        if (child / ".git").exists():
            actual = _git(child, "rev-parse", "--verify", "HEAD", env=env, log=log)
            if actual == expected:
                continue
        gitlink = _git(parent, "ls-tree", "HEAD", "--", member, env=env, log=log)
        if not gitlink.startswith(f"160000 commit {expected}\t"):
            raise SourceError(f"Submodule pin does not match the checked-out gitlink: {relative}")
        update = ["git", "-C", str(parent), "submodule", "update", "--init", "--depth", "1", "--", member]
        try:
            _run(update, env=env, log=log)
        except SourceError:
            # A shallow clone can finish just before submodule update tries to fetch
            # an older gitlink. Retry the exact commit once the child Git directory exists.
            if not (child / ".git").exists():
                _run(update, env=env, log=log)
            else:
                _run(["git", "-C", str(child), "fetch", "--depth", "1", "origin", expected], env=env, log=log)
                _run(["git", "-C", str(child), "checkout", "--detach", expected], env=env, log=log)


def fetch_pinned_source(run: Path) -> Path:
    """Clone the exact upstream commit once; no branch or moving HEAD is checked out."""
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    source = lock["source"]
    commit = source["tag_commit"]
    if source["tag"] != "v0.2.0" or commit != "5fda6a0e9543e5de1df010aff35748ab913fd0d9":
        raise SourceError("Unexpected Madeira release pin in tools/inputs.lock.json")
    cache_root = LOCAL / "source-cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    cache = cache_root / f"madeira-{commit}"
    _under_local(cache)
    temp_root = LOCAL / "tmp" / f"source-{commit}"
    temp_root.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["TMPDIR"] = str(temp_root)
    env["TMP"] = str(temp_root)
    env["TEMP"] = str(temp_root)
    env["GIT_TERMINAL_PROMPT"] = "0"
    log = run / "source-fetch.log"
    if cache.exists() or cache.is_symlink():
        if cache.is_symlink() or not cache.is_dir():
            raise SourceError(f"Pinned source cache path is not a real directory: {cache}")
        _populate_submodules(cache, source["required_submodules"], env, log)
        _validate_checkout(cache, lock, env, log)
        return cache

    temp_checkout = cache_root / f".madeira-{commit}-{os.getpid()}.tmp"
    _under_local(temp_checkout)
    if temp_checkout.exists() or temp_checkout.is_symlink():
        raise SourceError(f"Refusing to overwrite an incomplete source checkout: {temp_checkout}")
    _run(["git", "clone", "--filter=blob:none", "--no-checkout", source["repo_url"], str(temp_checkout)],
         env=env, log=log)
    _run(["git", "-C", str(temp_checkout), "checkout", "--detach", commit], env=env, log=log)
    _populate_submodules(temp_checkout, source["required_submodules"], env, log)
    _validate_checkout(temp_checkout, lock, env, log)
    os.replace(temp_checkout, cache)
    return cache


def _hardlink_copy(source: str, target: str) -> str:
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)
    return target


def download_file(url: str, destination: Path, *, headers: dict[str, str] | None = None) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".part")
    request = Request(url, headers={"User-Agent": "pal3-2-ios-Build/1.0", **(headers or {})})
    try:
        with urlopen(request, timeout=90) as response, temporary.open("wb") as stream:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                stream.write(chunk)
        os.replace(temporary, destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _install_stikjit(run: Path, target: Path, source: dict) -> dict:
    release = source["stikjit_release"]
    _under_local(run)
    downloads = run / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    archive = downloads / release["archive_filename"]
    try:
        download_file(release["url"], archive)
    except Exception as exc:
        raise SourceError(f"Could not download pinned StikJIT release: {exc}") from exc
    if archive.stat().st_size != release["archive_bytes"] or digest(archive) != release["archive_sha256"]:
        archive.unlink(missing_ok=True)
        raise SourceError("Downloaded StikJIT 1.9.0 release does not match its pinned size/SHA-256")

    expected = source["stikjit_xcframework_sha256"]
    prefix = "StikJIT.xcframework/"
    observed = {}
    target.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive) as package:
            for info in package.infolist():
                if info.is_dir():
                    continue
                if not info.filename.startswith(prefix):
                    raise SourceError(f"Unexpected file in StikJIT archive: {info.filename}")
                relative = info.filename.removeprefix(prefix)
                relative_path = PurePosixPath(relative)
                if relative_path.is_absolute() or ".." in relative_path.parts:
                    raise SourceError(f"Unsafe path in StikJIT archive: {info.filename}")
                data = package.read(info)
                actual = hashlib.sha256(data).hexdigest()
                if relative not in expected or actual != expected[relative]:
                    raise SourceError(f"StikJIT release file failed its pinned hash: {relative}")
                destination = target.joinpath(*relative_path.parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
                mode = (info.external_attr >> 16) & 0o777
                os.chmod(destination, mode or 0o644)
                observed[relative] = actual
    except zipfile.BadZipFile as exc:
        raise SourceError("Downloaded StikJIT release is not a valid ZIP archive") from exc
    if observed != expected:
        raise SourceError(f"StikJIT release inventory differs: expected {len(expected)}, got {len(observed)}")
    return {
        "url": release["url"],
        "archive": str(archive.relative_to(run)),
        "bytes": archive.stat().st_size,
        "sha256": release["archive_sha256"],
        "framework_files": observed,
    }


def stage_patched_source(run: Path) -> Path:
    """Create the isolated Xcode source tree."""
    _under_local(run)
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    source = lock["source"]
    upstream = fetch_pinned_source(run)
    source_root = run / "source"
    app = source_root / "app"
    if source_root.exists() or source_root.is_symlink():
        raise SourceError(f"Refusing to overwrite staged source directory: {source_root}")
    source_root.mkdir(parents=True)
    shutil.copytree(upstream / "app", app, copy_function=_hardlink_copy, symlinks=True,
                    ignore=shutil.ignore_patterns(".git"))
    shutil.copytree(upstream / "FEX", source_root / "FEX", copy_function=_hardlink_copy, symlinks=True,
                    ignore=shutil.ignore_patterns(".git"))
    shutil.copytree(upstream / "build", source_root / "build", copy_function=_hardlink_copy, symlinks=True)
    for name in ("COPYING", "LICENSE-EXCEPTION.md"):
        _hardlink_copy(str(upstream / name), str(source_root / name))

    tracked_inputs = {}
    for relative, expected in source["source_files"].items():
        original = upstream / relative
        staged = source_root / relative
        if (not original.is_file() or not staged.is_file()
                or original.stat().st_size != expected["bytes"]
                or digest(original) != expected["sha256"]
                or digest(staged) != expected["sha256"]):
            raise SourceError(f"Pinned source-tree input failed its hash: {relative}")
        _git(upstream, "cat-file", "-e", f"HEAD:{relative}", env=os.environ.copy(), log=run / "source-fetch.log")
        tracked_inputs[relative] = {"bytes": original.stat().st_size, "sha256": expected["sha256"]}
    (run / "upstream-source-inputs.json").write_text(
        json.dumps(tracked_inputs, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    patch = ROOT / source["patch"]["path"]
    if patch.stat().st_size != source["patch"]["bytes"] or digest(patch) != source["patch"]["sha256"]:
        raise SourceError("PAL3 integration patch failed its pinned hash")
    env = os.environ.copy()
    temp = run / "tmp"
    temp.mkdir(parents=True, exist_ok=True)
    env["TMPDIR"] = str(temp)
    env["TMP"] = str(temp)
    env["TEMP"] = str(temp)
    _run(["patch", "-C", "-p1", "-i", str(patch)], env=env,
         log=run / "source-patch-check.log", cwd=source_root)
    _run(["patch", "-N", "-p1", "-i", str(patch)], env=env,
         log=run / "source-patch.log", cwd=source_root)

    icon = ROOT / source["app_icon"]["path"]
    if icon.stat().st_size != source["app_icon"]["bytes"] or digest(icon) != source["app_icon"]["sha256"]:
        raise SourceError("PAL3 app icon failed its pinned hash")
    icon_target = app / "Madeira/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png"
    icon_target.unlink(missing_ok=True)
    shutil.copy2(icon, icon_target)

    framework_target = app / "Frameworks/StikJIT.xcframework"
    if framework_target.exists():
        shutil.rmtree(framework_target)
    stikjit_record = _install_stikjit(run, framework_target, source)
    (run / "stikjit-download.json").write_text(
        json.dumps(stikjit_record, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    layout = (app / "Madeira/TouchControlPresets.swift").read_text(encoding="utf-8")
    start = layout.index("    static let builtIns: [ControlPreset] = {")
    end = layout.index("    static let maxNameLength", start)
    block = layout[start:end]
    if "if PalIOSBuild.singleGame {" not in block or "\n        }\n        return" not in block:
        raise SourceError("Could not isolate the PAL3-only built-in preset branch")
    pal3_block = block.split("if PalIOSBuild.singleGame {", 1)[1].split("\n        }\n        return", 1)[0]
    pal = (app / "Madeira/PalIOSSingleGame.swift").read_text(encoding="utf-8")
    if (pal3_block.count("ControlPreset(id:") != 1
            or "pal3MobileDualCameraID" not in pal3_block
            or "xboxID" in pal3_block
            or "Xbox 原布局" in layout
            or "ControlPresetLayout.pal3MobileDualCameraID" not in pal
            or "final class PalGameInstaller: ObservableObject" not in pal
            or 'appendingPathComponent("PAL3", isDirectory: true)' not in pal
            or 'forResource: "PalGameManifest"' not in pal
            or 'forResource: "PalWineFontsManifest"' not in pal
            or "Self.hasGameDirectory(in: destination)" not in pal
            or "Self.install(resourceRoot: resourceRoot, manifest: manifest" not in pal):
        raise SourceError("Staged PAL3 layout or bundled game/font installation checks failed")
    return app
