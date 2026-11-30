#!/usr/bin/env python3
"""Restore all pinned runtime files from the official Madeira release IPA."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
import plistlib
import shutil
import stat
import sys

sys.dont_write_bytecode = True

import tempfile
import time
import urllib.request
import zipfile

from runtime_manifest import (
    RuntimeManifestError,
    expected_by_root,
    load_runtime_manifest,
    verify_tree,
)
from xcode_cache import display_path, local_work_root

ROOT = Path(__file__).resolve().parents[1]
LOCAL = local_work_root()
RUNTIME_ROOT = LOCAL / "runtime"
RELEASE_CACHE = LOCAL / "source-runtime"
RELEASE_IPA = RELEASE_CACHE / "Madeira-0.2.0.ipa"
RUNTIME_PREFIX = "Payload/Madeira.app/"
DOWNLOAD_TIMEOUT_SECONDS = 60
DOWNLOAD_ATTEMPTS = 3


def checked_local_path(path: Path) -> Path:
    """Ensure a path and all existing parents are real paths beneath LOCAL."""
    local_resolved = LOCAL.resolve(strict=False)
    try:
        path.resolve(strict=False).relative_to(local_resolved)
    except ValueError as exc:
        raise RuntimeManifestError(f"Runtime restore path must remain under {LOCAL}: {path}") from exc
    cursor = path
    while cursor != LOCAL and not cursor.exists() and not cursor.is_symlink():
        cursor = cursor.parent
    if cursor.is_symlink():
        raise RuntimeManifestError(f"Refusing to use a symlink in local runtime paths: {cursor}")
    if cursor.exists() and not cursor.is_dir() and cursor != path:
        raise RuntimeManifestError(f"Expected a directory in local runtime paths: {cursor}")
    return path


def ensure_directory(path: Path) -> None:
    local_work_root(create=True)
    checked_local_path(path)
    if path.is_symlink():
        raise RuntimeManifestError(f"Refusing to use a symlink in local runtime paths: {path}")
    path.mkdir(parents=True, exist_ok=True)
    if not path.is_dir() or path.is_symlink():
        raise RuntimeManifestError(f"Expected a real directory under {LOCAL}: {path}")


def remove_empty_release_cache(*, required: bool = False) -> None:
    if RELEASE_CACHE.is_symlink() or not RELEASE_CACHE.is_dir():
        return
    try:
        RELEASE_CACHE.rmdir()
    except OSError as exc:
        if required and RELEASE_CACHE.is_dir() and not any(RELEASE_CACHE.iterdir()):
            raise RuntimeManifestError(f"Could not remove empty release cache directory: {RELEASE_CACHE}") from exc


def release_source(manifest: dict) -> dict:
    sources = manifest["sources"]
    if len(sources) != 1 or sources[0].get("id") != "official-v0.2.0-ipa":
        raise RuntimeManifestError("Runtime restoration requires only the official Madeira v0.2.0 IPA source")
    source = sources[0]
    if (source.get("type") != "public official Madeira release IPA"
            or not isinstance(source.get("url"), str) or not source["url"].startswith("https://")
            or source.get("archive_prefix") != RUNTIME_PREFIX
            or not isinstance(source.get("sha256"), str) or len(source["sha256"]) != 64
            or not isinstance(source.get("size_bytes"), int) or source["size_bytes"] <= 0):
        raise RuntimeManifestError("Official Madeira IPA source record is incomplete or unsafe")
    return source


def digest_and_size(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(chunk)
            h.update(chunk)
    return h.hexdigest(), size


def verify_release_ipa(path: Path, source: dict) -> None:
    if path.is_symlink() or not path.is_file():
        raise RuntimeManifestError(f"Official Madeira IPA is missing or not a regular file: {path}")
    actual_sha, actual_size = digest_and_size(path)
    if actual_size != source["size_bytes"] or actual_sha != source["sha256"]:
        raise RuntimeManifestError(
            f"Official Madeira IPA failed its pinned size/SHA-256: expected "
            f"{source['size_bytes']} bytes, {source['sha256']}; got {actual_size} bytes, {actual_sha}"
        )


def download_release_ipa(source: dict) -> tuple[Path, bool]:
    """Download and verify the official IPA into .local; return path and whether created here."""
    ensure_directory(RELEASE_CACHE)
    if RELEASE_IPA.is_symlink():
        raise RuntimeManifestError(f"Refusing to use a symlink as the release cache file: {RELEASE_IPA}")
    if RELEASE_IPA.exists():
        verify_release_ipa(RELEASE_IPA, source)
        return RELEASE_IPA, False

    last_error: Exception | None = None
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{RELEASE_IPA.name}.", suffix=".part", dir=RELEASE_CACHE
        )
        temporary = Path(temporary_name)
        descriptor_open = True
        try:
            request = urllib.request.Request(
                source["url"], headers={"User-Agent": "pal3-2-ios-runtime-restore/1"}
            )
            h = hashlib.sha256()
            size = 0
            with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
                with os.fdopen(descriptor, "wb") as output:
                    descriptor_open = False
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > source["size_bytes"]:
                            raise RuntimeManifestError("Official Madeira IPA download exceeds its pinned size")
                        output.write(chunk)
                        h.update(chunk)
                    output.flush()
                    os.fsync(output.fileno())
            actual_sha = h.hexdigest()
            if size != source["size_bytes"] or actual_sha != source["sha256"]:
                raise RuntimeManifestError(
                    f"Downloaded official Madeira IPA failed its pinned size/SHA-256: "
                    f"expected {source['size_bytes']} bytes, {source['sha256']}; "
                    f"got {size} bytes, {actual_sha}"
                )
            if RELEASE_IPA.exists() or RELEASE_IPA.is_symlink():
                raise RuntimeManifestError(f"Release cache path appeared during download: {RELEASE_IPA}")
            os.replace(temporary, RELEASE_IPA)
            print(f"[PASS] Downloaded official Madeira IPA: {display_path(RELEASE_IPA, ROOT)}")
            print(f"[PASS] Official IPA size/SHA-256: {size} bytes / {actual_sha}")
            return RELEASE_IPA, True
        except Exception as exc:
            last_error = exc
            if descriptor_open:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            if temporary.exists() and not temporary.is_symlink():
                temporary.unlink()
            if isinstance(exc, RuntimeManifestError) or attempt == DOWNLOAD_ATTEMPTS:
                break
            time.sleep(attempt)
    remove_empty_release_cache()
    raise RuntimeManifestError(f"Could not obtain the pinned official Madeira IPA: {last_error}") from last_error


def safe_archive_member(archive: zipfile.ZipFile, name: str) -> zipfile.ZipInfo:
    try:
        info = archive.getinfo(name)
    except KeyError as exc:
        raise RuntimeManifestError(f"Official IPA is missing runtime entry: {name}") from exc
    path = PurePosixPath(name)
    mode = info.external_attr >> 16
    if (path.is_absolute() or not path.parts or ".." in path.parts or "." in path.parts
            or "\\" in name or info.is_dir() or stat.S_ISLNK(mode)):
        raise RuntimeManifestError(f"Unsafe runtime entry in official IPA: {name}")
    return info


def verify_archive_inventory(archive: zipfile.ZipFile, manifest: dict, source: dict) -> None:
    names = archive.namelist()
    if len(names) != len(set(names)):
        raise RuntimeManifestError("Official Madeira IPA contains duplicate ZIP entry names")
    expected = {row["path"]: row for row in manifest["files"]}
    roots = set(expected_by_root(manifest))
    actual: set[str] = set()
    for name in names:
        if not name.startswith(source["archive_prefix"]):
            continue
        relative = name[len(source["archive_prefix"]):]
        parts = PurePosixPath(relative).parts
        if not parts or parts[0] not in roots or name.endswith("/"):
            continue
        safe_archive_member(archive, name)
        actual.add(PurePosixPath(relative).as_posix())
    missing = sorted(set(expected) - actual)
    extra = sorted(actual - set(expected))
    if missing or extra:
        raise RuntimeManifestError(
            f"Official IPA runtime paths differ from the manifest: missing={missing[:8]}, extra={extra[:8]}"
        )


def verify_app_identity(archive: zipfile.ZipFile, source: dict) -> None:
    plist_name = source["archive_prefix"] + "Info.plist"
    try:
        info = plistlib.loads(archive.read(plist_name))
    except (KeyError, plistlib.InvalidFileException) as exc:
        raise RuntimeManifestError("Official IPA is missing a readable Madeira Info.plist") from exc
    identity = {
        "CFBundleIdentifier": info.get("CFBundleIdentifier"),
        "CFBundleShortVersionString": info.get("CFBundleShortVersionString"),
        "CFBundleVersion": info.get("CFBundleVersion"),
    }
    if identity != source.get("identity_verified"):
        raise RuntimeManifestError(f"Official IPA app identity differs from the manifest: {identity}")


def copy_verified_stream(stream, destination: Path, expected: dict, label: str) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.{os.getpid()}.part")
    if temporary.exists() or temporary.is_symlink():
        raise RuntimeManifestError(f"Refusing to overwrite a runtime restore temporary: {temporary}")
    h = hashlib.sha256()
    size = 0
    try:
        with temporary.open("xb") as output:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > expected["size_bytes"]:
                    raise RuntimeManifestError(f"{label} exceeds its pinned byte size")
                output.write(chunk)
                h.update(chunk)
            output.flush()
            os.fsync(output.fileno())
        if size != expected["size_bytes"] or h.hexdigest() != expected["sha256"]:
            raise RuntimeManifestError(
                f"{label} failed its per-file manifest check: expected {expected['size_bytes']} bytes, "
                f"{expected['sha256']}; got {size} bytes, {h.hexdigest()}"
            )
        os.replace(temporary, destination)
    except Exception:
        if temporary.exists() and not temporary.is_symlink():
            temporary.unlink()
        raise


def verified_existing_runtime(expected_roots: dict) -> bool:
    if RUNTIME_ROOT.is_symlink():
        raise RuntimeManifestError(f"Refusing to use a symlink as the restored runtime: {RUNTIME_ROOT}")
    if not RUNTIME_ROOT.exists():
        return False
    if not RUNTIME_ROOT.is_dir():
        raise RuntimeManifestError(f"Restored runtime path is not a directory: {RUNTIME_ROOT}")
    entries = list(RUNTIME_ROOT.iterdir())
    if any(path.is_symlink() or not path.is_dir() for path in entries):
        raise RuntimeManifestError("Restored runtime must contain only real resource-root directories")
    actual_roots = {path.name for path in entries}
    if actual_roots != set(expected_roots):
        raise RuntimeManifestError(
            f"Restored runtime roots differ from the manifest: expected {sorted(expected_roots)}, "
            f"found {sorted(actual_roots)}"
        )
    for name, expected in expected_roots.items():
        verify_tree(RUNTIME_ROOT / name, expected, f"Restored runtime root {name}")
    return True


def restore_runtime() -> Path:
    manifest = load_runtime_manifest()
    expected_roots = expected_by_root(manifest)
    source = release_source(manifest)
    ensure_directory(LOCAL)
    if verified_existing_runtime(expected_roots):
        print(f"[PASS] Restored runtime already matches {len(manifest['files'])} pinned files at "
              f"{display_path(RUNTIME_ROOT, ROOT)}")
        return RUNTIME_ROOT

    temporary_root: Path | None = None
    archive_path: Path | None = None
    downloaded_here = False
    try:
        archive_path, downloaded_here = download_release_ipa(source)
        verify_release_ipa(archive_path, source)
        temporary_root = Path(tempfile.mkdtemp(prefix=".runtime-restore-", dir=LOCAL))
        for name in expected_roots:
            (temporary_root / name).mkdir()

        with zipfile.ZipFile(archive_path) as archive:
            verify_app_identity(archive, source)
            verify_archive_inventory(archive, manifest, source)
            for row in manifest["files"]:
                relative = row["path"]
                member = source["archive_prefix"] + relative
                info = safe_archive_member(archive, member)
                if info.file_size != row["size_bytes"]:
                    raise RuntimeManifestError(f"Official IPA entry has unexpected size: {relative}")
                target = temporary_root.joinpath(*PurePosixPath(relative).parts)
                with archive.open(info) as stream:
                    copy_verified_stream(
                        stream,
                        target,
                        {"size_bytes": row["size_bytes"], "sha256": row["sha256"]},
                        f"Official release runtime file {relative}",
                    )

        for name, expected in expected_roots.items():
            verify_tree(temporary_root / name, expected, f"Newly restored runtime root {name}")

        # The archive is a one-run input; do not retain a second runtime cache after publishing.
        archive_path.unlink()
        remove_empty_release_cache(required=True)
        if RUNTIME_ROOT.exists() or RUNTIME_ROOT.is_symlink():
            raise RuntimeManifestError(f"Refusing to replace an existing restored runtime: {RUNTIME_ROOT}")
        os.replace(temporary_root, RUNTIME_ROOT)
        temporary_root = None

        total_bytes = sum(row["size_bytes"] for row in manifest["files"])
        print(f"[PASS] Restored {len(manifest['files'])} files from the official Madeira v0.2.0 IPA")
        print(f"[PASS] Verified {total_bytes} runtime bytes against {display_path(manifest['_path'], ROOT)} "
              f"SHA-256 {manifest['_sha256']}")
        print(f"[PASS] Removed downloaded release IPA and empty cache directory")
        print(f"[PASS] Runtime root: {display_path(RUNTIME_ROOT, ROOT)}")
        return RUNTIME_ROOT
    finally:
        if temporary_root is not None and temporary_root.exists() and not temporary_root.is_symlink():
            shutil.rmtree(temporary_root)
        if archive_path is not None and archive_path.exists() and downloaded_here:
            archive_path.unlink()
        remove_empty_release_cache()


def main() -> int:
    try:
        restore_runtime()
        return 0
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
