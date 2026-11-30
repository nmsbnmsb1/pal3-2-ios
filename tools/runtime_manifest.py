#!/usr/bin/env python3
"""Load and verify the pinned file-by-file Madeira runtime manifest."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
LOCK_PATH = ROOT / "tools/inputs.lock.json"


class RuntimeManifestError(ValueError):
    pass


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_runtime_manifest() -> dict:
    try:
        lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
        pin = lock["runtime"]["manifest"]
        manifest_path = ROOT / pin["path"]
        expected_sha256 = pin["sha256"]
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeManifestError(f"Runtime manifest pin is missing or invalid in {LOCK_PATH}") from exc

    try:
        manifest_path.resolve().relative_to(ROOT.resolve())
    except ValueError as exc:
        raise RuntimeManifestError("Runtime manifest path must remain inside the project") from exc
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise RuntimeManifestError(f"Runtime manifest is missing or not a regular file: {manifest_path}")

    raw = manifest_path.read_bytes()
    actual_sha256 = digest_bytes(raw)
    if actual_sha256 != expected_sha256:
        raise RuntimeManifestError(
            f"Runtime manifest failed its pinned SHA-256: expected {expected_sha256}, got {actual_sha256}"
        )
    try:
        manifest = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeManifestError(f"Runtime manifest is not valid UTF-8 JSON: {manifest_path}") from exc

    schema = manifest.get("schema")
    if schema != 2:
        raise RuntimeManifestError(f"Unsupported runtime manifest schema: {manifest.get('schema')}")
    runtime = manifest.get("runtime")
    if not isinstance(runtime, dict) or runtime.get("restored_root") != ".local/runtime":
        raise RuntimeManifestError("Runtime manifest must restore files to .local/runtime")
    sources = manifest.get("sources")
    if (not isinstance(sources, list) or len(sources) != 1 or not isinstance(sources[0], dict)
            or sources[0].get("id") != "official-v0.2.0-ipa"):
        raise RuntimeManifestError("Runtime manifest must have only the official Madeira v0.2.0 IPA source")
    source = sources[0]
    source_sha = source.get("sha256")
    if (source.get("type") != "public official Madeira release IPA"
            or not isinstance(source.get("url"), str) or not source["url"].startswith("https://")
            or source.get("archive_prefix") != "Payload/Madeira.app/"
            or not isinstance(source.get("size_bytes"), int) or source["size_bytes"] <= 0
            or not isinstance(source_sha, str) or len(source_sha) != 64
            or any(c not in "0123456789abcdef" for c in source_sha)):
        raise RuntimeManifestError("Official Madeira IPA source metadata is incomplete or invalid")
    source_ids = {source["id"]}
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise RuntimeManifestError("Runtime manifest must contain a non-empty files list")

    seen: set[str] = set()
    for row in files:
        if not isinstance(row, dict):
            raise RuntimeManifestError("Runtime manifest file rows must be objects")
        if set(row) != {"path", "sha256", "size_bytes", "source_id"}:
            raise RuntimeManifestError("Runtime manifest rows may contain only path, size, hash, and source ID")
        rel = row.get("path")
        if not isinstance(rel, str):
            raise RuntimeManifestError("Runtime manifest file row is missing a relative path")
        path = PurePosixPath(rel)
        if (path.is_absolute() or not path.parts or ".." in path.parts or "." in path.parts
                or "\\" in rel or path.as_posix() != rel):
            raise RuntimeManifestError(f"Unsafe runtime manifest path: {rel}")
        if rel in seen:
            raise RuntimeManifestError(f"Duplicate runtime manifest path: {rel}")
        seen.add(rel)
        size = row.get("size_bytes")
        sha256 = row.get("sha256")
        if not isinstance(size, int) or size < 0:
            raise RuntimeManifestError(f"Invalid byte size in runtime manifest: {rel}")
        if not isinstance(sha256, str) or len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256):
            raise RuntimeManifestError(f"Invalid SHA-256 in runtime manifest: {rel}")
        if row.get("source_id") not in source_ids:
            raise RuntimeManifestError(f"Unknown provenance source for runtime file: {rel}")
    if [row["path"] for row in files] != sorted(seen):
        raise RuntimeManifestError("Runtime manifest file rows must be sorted by relative path")

    manifest["_path"] = manifest_path
    manifest["_sha256"] = actual_sha256
    return manifest


def expected_by_root(manifest: dict) -> dict[str, dict[str, dict[str, int | str]]]:
    roots: dict[str, dict[str, dict[str, int | str]]] = {}
    for row in manifest["files"]:
        path = PurePosixPath(row["path"])
        if len(path.parts) < 2:
            raise RuntimeManifestError(f"Runtime file must be under a root directory: {row['path']}")
        roots.setdefault(path.parts[0], {})[PurePosixPath(*path.parts[1:]).as_posix()] = {
            "size_bytes": row["size_bytes"],
            "sha256": row["sha256"],
        }
    return roots


def inventory_tree(root: Path) -> dict[str, dict[str, int | str]]:
    if root.is_symlink() or not root.is_dir():
        raise RuntimeManifestError(f"Runtime root is missing or not a real directory: {root}")
    inventory: dict[str, dict[str, int | str]] = {}
    for item in sorted(root.rglob("*")):
        if item.is_symlink():
            raise RuntimeManifestError(f"Symlink in runtime tree: {item}")
        if not item.is_file():
            continue
        inventory[item.relative_to(root).as_posix()] = {
            "size_bytes": item.stat().st_size,
            "sha256": digest_file(item),
        }
    return inventory


def verify_file(path: Path, expected: dict[str, int | str], label: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise RuntimeManifestError(f"{label} is missing or not a regular file: {path}")
    actual = {"size_bytes": path.stat().st_size, "sha256": digest_file(path)}
    if actual != expected:
        raise RuntimeManifestError(f"{label} differs from the runtime manifest: {path}")


def verify_tree(root: Path, expected: dict[str, dict[str, int | str]], label: str) -> dict[str, dict[str, int | str]]:
    actual = inventory_tree(root)
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    changed = sorted(path for path in set(expected) & set(actual) if expected[path] != actual[path])
    if missing or extra or changed:
        parts = []
        if missing:
            parts.append(f"missing={missing[:8]}")
        if extra:
            parts.append(f"extra={extra[:8]}")
        if changed:
            parts.append(f"changed={changed[:8]}")
        raise RuntimeManifestError(f"{label} differs from the pinned runtime manifest: " + "; ".join(parts))
    return actual
