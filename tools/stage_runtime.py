#!/usr/bin/env python3
"""Restore and verify the pinned runtime against its file manifest."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import os
import re
import shutil
from pathlib import Path, PurePosixPath

from restore_runtime import restore_runtime
from runtime_manifest import (
    RuntimeManifestError,
    digest_file,
    expected_by_root,
    load_runtime_manifest,
    verify_tree,
)
from xcode_cache import display_path, local_work_root

ROOT = Path(__file__).resolve().parents[1]
LOCAL = local_work_root()
RESTORE_ROOTS = ("i386-windows", "gl", "vulkan", "licenses", "d3d12")
ALLOWED_ARM64EC_OMISSIONS = {"EpicGamesLauncher.exe", "dock-notices.txt", "dockhost.exe"}
NTDLL_ARCHIVE = "app/Madeira/libntdll_unix.a"


def root_summary(entries: dict[str, dict[str, int | str]]) -> dict[str, int]:
    return {
        "files": len(entries),
        "bytes": sum(int(row["size_bytes"]) for row in entries.values()),
    }


def verify_arm64ec_with_allowed_omissions(app_root: Path, expected: dict[str, dict[str, int | str]]) -> dict:
    actual = {}
    for name in sorted(app_root.rglob("*")):
        if name.is_symlink():
            raise RuntimeManifestError(f"Symlink in staged arm64ec runtime root: {name}")
        if name.is_file():
            rel = name.relative_to(app_root).as_posix()
            actual[rel] = {"size_bytes": name.stat().st_size, "sha256": digest_file(name)}

    missing = set(expected) - set(actual)
    extra = set(actual) - set(expected)
    changed = {path for path in set(expected) & set(actual) if expected[path] != actual[path]}
    if missing != ALLOWED_ARM64EC_OMISSIONS or extra or changed:
        raise RuntimeManifestError(
            "Unexpected arm64ec runtime inventory; only the generic launcher, dock notices, and dock host "
            f"may be omitted (missing={sorted(missing)}, extra={sorted(extra)[:8]}, changed={sorted(changed)[:8]})"
        )
    return actual


def stage(app: Path) -> None:
    if not app.is_dir() or app.name != "PAL3.app":
        raise SystemExit(f"Expected generated PAL3.app directory: {app}")
    manifest = load_runtime_manifest()
    expected_roots = expected_by_root(manifest)
    if not set(RESTORE_ROOTS).issubset(expected_roots):
        raise SystemExit("Runtime manifest does not contain every package-restored resource root")
    runtime_root = restore_runtime()

    for name in RESTORE_ROOTS:
        source = runtime_root / name
        target = app / name
        if target.is_symlink():
            raise SystemExit(f"Refusing to replace a symlinked package runtime root: {target}")
        if target.exists():
            if not target.is_dir():
                raise SystemExit(f"Refusing to replace a non-directory package runtime root: {target}")
            shutil.rmtree(target)
        shutil.copytree(source, target, symlinks=False)

    # These belong only to the generic desktop/Steam frontend, not the PAL3 target.
    (app / "arm64ec-windows/EpicGamesLauncher.exe").unlink(missing_ok=True)
    (app / "Give-to-Claude-with-log-and-cfg.txt").unlink(missing_ok=True)

    staged_roots = {}
    for name, expected in expected_roots.items():
        target = app / name
        if name == "arm64ec-windows":
            actual = verify_arm64ec_with_allowed_omissions(target, expected)
            status = "verified with documented generic Dock omissions"
        else:
            actual = verify_tree(target, expected, f"Staged runtime root {name}")
            status = "verified"
        staged_roots[name] = {
            **root_summary(actual),
            "status": status,
        }

    if (app / "PAL3/d3d9.dll").exists() or (app / "PAL3/wined3d.dll").exists():
        raise SystemExit("A PAL3-local D3D override would bypass the validated DXMT runtime route")

    report_id = os.environ.get("PALIOS_BUILD_ID")
    if report_id:
        if Path(report_id).name != report_id or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", report_id):
            raise SystemExit("PALIOS_BUILD_ID must use UTC format YYYYMMDDTHHMMSSZ")
        report_root = LOCAL / "runs" / report_id
    else:
        report_root = LOCAL
    link_report = report_root / "source-link-inputs.json"
    with link_report.open(encoding="utf-8") as stream:
        link = json.load(stream)
    native = next((item for item in link["inputs"] if item["path"] == NTDLL_ARCHIVE), None)
    archive = report_root / "source" / NTDLL_ARCHIVE
    if native is None or not archive.is_file() or native["sha256"] != digest_file(archive):
        raise SystemExit("The Wine archive differs from this run's recorded link input")

    report = {
        "app": str(app),
        "runtime_root": str(runtime_root),
        "runtime_manifest": {
            "path": str(manifest["_path"].relative_to(ROOT)),
            "sha256": manifest["_sha256"],
            "verified_files": len(manifest["files"]),
        },
        "restored_roots": staged_roots,
        "libntdll_unix_sha256": native["sha256"],
        "excluded": [
            "PAL3/d3d9.dll",
            "PAL3/wined3d.dll",
            "arm64ec-windows/EpicGamesLauncher.exe",
            "Give-to-Claude-with-log-and-cfg.txt",
            "compat (LÖVE runtime)",
            "x86_64-vcruntime",
        ],
    }
    report_path = report_root / "runtime-staging-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    copied = sum(staged_roots[name]["files"] for name in RESTORE_ROOTS)
    print(f"Staged {copied} files from {display_path(runtime_root, ROOT)} after manifest validation.")
    print(f"Runtime manifest: {display_path(manifest['_path'], ROOT)} (SHA-256 {manifest['_sha256']})")
    print(f"Runtime report: {report_path}")


parser = argparse.ArgumentParser()
parser.add_argument("--app", required=True, type=Path)
args = parser.parse_args()
stage(args.app)
