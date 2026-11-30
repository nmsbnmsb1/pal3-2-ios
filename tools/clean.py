#!/usr/bin/env python3
"""Remove pal3-2-ios build temporary/cache files from macOS local temp storage (and any legacy .local)."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import errno
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from xcode_cache import darwin_temp_base, display_path, local_work_root, xcode_cache

ROOT = Path(__file__).resolve().parents[1]
LOCAL = local_work_root()
LOCK = LOCAL / ".pal3-2-ios.lock"
LEGACY_LOCAL = ROOT / ".local"
LEGACY_LOCK = LEGACY_LOCAL / ".pal3-2-ios.lock"
BIN_DIR = ROOT / "bin"
TOOLS = ROOT / "tools"
OUTPUT_NAMES = frozenset({"pal3.ipa", "Pal3.ipa", "pal3.ipa.sha256", "Pal3.ipa.sha256"})
PUBLISH_TEMP_RE = re.compile(r"^\.(?:pal3|Pal3)\.ipa(?:\.sha256)?\.[0-9]{8}T[0-9]{6}Z\.publish$")


class CleanError(RuntimeError):
    pass


def validate_work_dir(directory: Path, label: str) -> None:
    if directory.is_symlink():
        raise CleanError(f"拒绝通过符号链接清理 {label}: {directory}")
    if directory.exists() and not directory.is_dir():
        raise CleanError(f"预期的 {label} 不是目录: {directory}")
    legacy_inputs = directory / "inputs"
    if legacy_inputs.exists() or legacy_inputs.is_symlink():
        raise CleanError(f"在 {directory} 下发现旧版 inputs 目录，请先移出后再清理: {legacy_inputs}")


def ensure_no_symlink_parents(path: Path, anchor: Path) -> None:
    """Verify no parent directory between anchor and path.parent is a symlink."""
    anchor_resolved = anchor.resolve()
    parent_resolved = path.parent.resolve(strict=False)
    if parent_resolved != anchor_resolved:
        try:
            parent_resolved.relative_to(anchor_resolved)
        except ValueError as exc:
            raise CleanError(f"拒绝删除允许范围之外的路径: {path}") from exc

    current = path.parent
    while True:
        if current.is_symlink():
            raise CleanError(f"路径父级包含符号链接，拒绝删除: {current}")
        if current == anchor or current.resolve(strict=False) == anchor_resolved:
            break
        if current.parent == current:
            raise CleanError(f"无法验证路径归属范围: {path}")
        current = current.parent


def ensure_safe_target(path: Path, allowed_anchors: tuple[Path, ...]) -> None:
    if not path.is_absolute():
        raise CleanError(f"清理目标必须是绝对路径: {path}")
    root_resolved = ROOT.resolve()
    temp_resolved = darwin_temp_base()
    if path.resolve(strict=False) in {root_resolved, TOOLS.resolve(), temp_resolved}:
        raise CleanError(f"拒绝删除受保护的根目录: {path}")

    for anchor in allowed_anchors:
        anchor_resolved = anchor.resolve()
        try:
            path.parent.resolve(strict=False).relative_to(anchor_resolved)
        except ValueError:
            continue
        ensure_no_symlink_parents(path, anchor)
        if not path.is_symlink():
            resolved = path.resolve(strict=False)
            if resolved != anchor_resolved:
                try:
                    resolved.relative_to(anchor_resolved)
                except ValueError as exc:
                    raise CleanError(f"目标解析后越出允许目录: {path} -> {resolved}") from exc
        return

    raise CleanError(f"目标不在允许清理的安全目录范围内: {path}")


def is_build_or_clean_process(pid: int) -> bool:
    """Best-effort check whether a live PID belongs to pal3-2-ios build/clean."""
    try:
        cmdline = subprocess.check_output(
            ["/bin/ps", "-p", str(pid), "-o", "command="],
            text=True, stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return True
    if not cmdline:
        return False
    lowered = cmdline.lower()
    return any(token in lowered for token in ("build.py", "clean.py", "build.sh", "clean.sh", "pal3-2-ios"))


def inspect_lock_at(lock_path: Path, *, force: bool = False) -> tuple[str, int | None]:
    """Return ('none' | 'stale' | 'active', pid) for a given lock directory."""
    if not lock_path.exists() and not lock_path.is_symlink():
        return ("none", None)
    if lock_path.is_symlink() or not lock_path.is_dir():
        if force:
            return ("stale", None)
        raise CleanError(f"发现无效的构建锁路径: {lock_path}（可使用 --force 强制清理）")

    owner = lock_path / "pid"
    if not owner.exists() and not owner.is_symlink():
        try:
            entries = os.listdir(lock_path)
        except OSError:
            entries = ["?"]
        if not entries or force:
            return ("stale", None)
        raise CleanError(f"构建锁缺少可读的 PID 文件: {lock_path}（确认无构建运行后可使用 --force）")

    if owner.is_symlink() or not owner.is_file():
        if force:
            return ("stale", None)
        raise CleanError(f"构建锁 PID 文件无效: {owner}（确认无构建运行后可使用 --force）")

    try:
        pid = int(owner.read_text(encoding="utf-8").strip())
    except (OSError, ValueError) as exc:
        if force:
            return ("stale", None)
        raise CleanError(f"无法读取构建锁 PID: {lock_path}（可使用 --force 强制清理）") from exc

    if pid <= 0:
        if force:
            return ("stale", None)
        raise CleanError(f"构建锁记录了无效 PID ({pid}): {lock_path}")
    if pid == os.getpid():
        return ("active", pid)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return ("stale", pid)
    except PermissionError as exc:
        if force:
            return ("stale", pid)
        raise CleanError(
            f"无法检查构建锁进程 PID {pid} 的状态: {lock_path}。"
            "如确认当前没有正在运行的构建，请运行 ./clean.sh --force。"
        ) from exc
    else:
        if force and not is_build_or_clean_process(pid):
            return ("stale", pid)
        return ("active", pid)


def clear_stale_lock_at(lock_path: Path, *, force: bool = False) -> None:
    state, pid = inspect_lock_at(lock_path, force=force)
    if state == "none":
        return
    if state == "active":
        raise CleanError(f"检测到构建或清理进程仍在运行 (PID {pid}，锁: {lock_path})，拒绝清理。")

    if lock_path.is_symlink():
        lock_path.unlink()
    elif lock_path.is_dir():
        for entry in list(lock_path.iterdir()):
            if entry.is_symlink() or entry.is_file():
                entry.unlink()
            else:
                raise CleanError(f"构建锁目录包含非预期子目录，拒绝自动清理: {entry}")
        lock_path.rmdir()
    else:
        lock_path.unlink()

    pid_note = f" (已退出 PID {pid})" if pid is not None else ""
    print(f"已清理残留构建锁{pid_note}: {lock_path}", flush=True)


def acquire_lock(*, force: bool = False) -> bool:
    """Acquire <DARWIN_USER_TEMP_DIR>/pal3/.pal3-2-ios.lock; return True if pal3 dir was created here."""
    validate_work_dir(LOCAL, "本机 pal3 构建目录")
    if LEGACY_LOCAL.exists() or LEGACY_LOCAL.is_symlink():
        validate_work_dir(LEGACY_LOCAL, "项目旧版 .local 目录")
        clear_stale_lock_at(LEGACY_LOCK, force=force)

    created_local = not LOCAL.exists()
    local_work_root(create=True)
    clear_stale_lock_at(LOCK, force=force)
    try:
        LOCK.mkdir()
    except FileExistsError as exc:
        owner = LOCK / "pid"
        detail = owner.read_text(encoding="utf-8").strip() if owner.is_file() and not owner.is_symlink() else "unknown"
        raise CleanError(f"另一个构建或清理进程正在运行 (PID {detail})。") from exc
    (LOCK / "pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    return created_local


def remove_empty_dir_quietly(directory: Path) -> None:
    if directory.is_symlink() or not directory.is_dir():
        return
    ds_store = directory / ".DS_Store"
    if ds_store.is_symlink() or ds_store.is_file():
        try:
            ds_store.unlink()
        except OSError:
            pass
    for attempt in range(5):
        try:
            directory.rmdir()
            print(f"已删除: {directory}", flush=True)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.EBUSY):
                return
            try:
                remaining = [name for name in os.listdir(directory) if name != ".DS_Store"]
            except FileNotFoundError:
                return
            if remaining:
                return
            if (directory / ".DS_Store").is_file():
                try:
                    (directory / ".DS_Store").unlink()
                except OSError:
                    pass
            time.sleep(0.1 * (attempt + 1))


def release_lock(*, remove_local_dir: bool) -> None:
    if not LOCK.is_symlink() and LOCK.is_dir():
        pid_file = LOCK / "pid"
        if not pid_file.is_symlink() and pid_file.is_file():
            try:
                pid_file.unlink()
            except OSError:
                pass
        try:
            LOCK.rmdir()
        except OSError:
            pass

    if remove_local_dir:
        remove_empty_dir_quietly(LOCAL)


def _remove_tree_python(path: Path) -> None:
    """Fallback lstat-based recursive remover that never traverses symlinks."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return
    mode = st.st_mode
    if stat.S_ISLNK(mode):
        path.unlink()
        return
    if not stat.S_ISDIR(mode):
        try:
            path.unlink()
        except PermissionError:
            subprocess.run(["/usr/bin/chflags", "-h", "nouchg", str(path)], capture_output=True)
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
            path.unlink()
        return

    try:
        os.chmod(path, stat.S_IRWXU)
    except OSError:
        pass

    for attempt in range(5):
        try:
            with os.scandir(path) as it:
                names = [entry.name for entry in it]
        except FileNotFoundError:
            return
        for name in names:
            _remove_tree_python(path / name)
        try:
            path.rmdir()
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.EBUSY):
                raise
            if attempt == 4:
                remaining = sorted(os.listdir(path)) if path.is_dir() else []
                sample = ", ".join(remaining[:5]) or "unknown"
                raise CleanError(
                    f"目录在 5 次重试后仍无法彻底删除: {path}（剩余 {len(remaining)} 项: {sample}）"
                ) from exc
            time.sleep(0.15 * (attempt + 1))


def remove_entry(path: Path, allowed_anchors: tuple[Path, ...]) -> None:
    """Safely and quickly remove a file, symlink, or directory tree."""
    ensure_safe_target(path, allowed_anchors)
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return

    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        try:
            path.unlink()
        except PermissionError:
            subprocess.run(["/usr/bin/chflags", "-h", "nouchg", str(path)], capture_output=True)
            if not stat.S_ISLNK(mode):
                os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
            path.unlink()
        return

    subprocess.run(["/bin/rm", "-rf", "--", str(path)], capture_output=True, text=True)
    if not path.exists() and not path.is_symlink():
        return

    for attempt in range(1, 5):
        subprocess.run(["/usr/bin/chflags", "-R", "-P", "nouchg", str(path)], capture_output=True)
        subprocess.run(["/bin/chmod", "-R", "-P", "u+rwX", str(path)], capture_output=True)
        time.sleep(0.15 * attempt)
        subprocess.run(["/bin/rm", "-rf", "--", str(path)], capture_output=True, text=True)
        if not path.exists() and not path.is_symlink():
            return

    _remove_tree_python(path)


def find_python_caches() -> list[Path]:
    """Find __pycache__ directories and stray .pyc/.pyo files under tools/ without following symlinks."""
    if not TOOLS.is_dir() or TOOLS.is_symlink():
        return []
    found: list[Path] = []
    stack = [TOOLS]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            entry_path = Path(entry.path)
            try:
                if entry.is_symlink():
                    continue
            except OSError:
                continue
            if entry.name == "__pycache__":
                found.append(entry_path)
            elif entry.is_dir(follow_symlinks=False):
                stack.append(entry_path)
            elif entry.name.endswith((".pyc", ".pyo")):
                found.append(entry_path)
    return sorted(found)


def _output_scan_dirs() -> list[Path]:
    dirs = [ROOT]
    if BIN_DIR.is_symlink():
        raise CleanError(f"拒绝通过符号链接访问输出目录: {BIN_DIR}")
    if BIN_DIR.is_dir():
        dirs.insert(0, BIN_DIR)
    return dirs


def find_temp_publish_files() -> list[Path]:
    """Find interrupted .pal3.ipa.<RUN_ID>.publish staging files in bin/ or ROOT."""
    found: list[Path] = []
    for directory in _output_scan_dirs():
        try:
            with os.scandir(directory) as it:
                for entry in sorted(it, key=lambda e: e.name):
                    if PUBLISH_TEMP_RE.match(entry.name):
                        candidate = Path(entry.path)
                        if not candidate.is_dir() or candidate.is_symlink():
                            found.append(candidate)
        except OSError as exc:
            raise CleanError(f"无法扫描目录 {directory}: {exc}") from exc
    return found


def find_build_outputs() -> list[Path]:
    """Find bin/ (and legacy root-level) pal3.ipa / pal3.ipa.sha256 outputs."""
    outputs: list[Path] = []
    for directory in _output_scan_dirs():
        try:
            with os.scandir(directory) as it:
                for entry in sorted(it, key=lambda e: e.name):
                    if entry.name in OUTPUT_NAMES:
                        candidate = Path(entry.path)
                        if candidate.is_dir() and not candidate.is_symlink():
                            raise CleanError(f"输出文件位置是一个目录，拒绝自动删除: {candidate}")
                        outputs.append(candidate)
        except OSError as exc:
            raise CleanError(f"无法扫描目录 {directory}: {exc}") from exc
    return outputs


def collect_preview_targets(*, xcode_only: bool, include_outputs: bool) -> list[Path]:
    targets: list[Path] = []
    validate_work_dir(LOCAL, "本机 pal3 构建目录")
    if xcode_only:
        xcode_dir = xcode_cache(ROOT)
        if xcode_dir.exists():
            targets.append(xcode_dir)
        return targets

    if LOCAL.is_dir():
        targets.extend(sorted(LOCAL.iterdir()))
        targets.append(LOCAL)

    if LEGACY_LOCAL.exists() or LEGACY_LOCAL.is_symlink():
        validate_work_dir(LEGACY_LOCAL, "项目旧版 .local 目录")
        if LEGACY_LOCAL.is_dir():
            targets.extend(sorted(LEGACY_LOCAL.iterdir()))
        targets.append(LEGACY_LOCAL)

    targets.extend(find_python_caches())
    targets.extend(find_temp_publish_files())
    if include_outputs:
        outputs = find_build_outputs()
        targets.extend(outputs)
        if BIN_DIR.is_dir():
            remaining = {p for p in BIN_DIR.iterdir() if p.name != ".DS_Store"} - set(outputs) - set(find_temp_publish_files())
            if not remaining:
                targets.append(BIN_DIR)
    return targets


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="clean.sh",
        description="清理本机临时目录 pal3 下的全部构建文件与缓存（同时清理旧版 .local 残留）。",
    )
    parser.add_argument("--dry-run", action="store_true", help="仅预览将要删除的文件与目录，不执行实际删除")
    parser.add_argument("--xcode-only", action="store_true", help="仅清理本机临时目录 pal3/xcode 下的 Xcode 缓存")
    parser.add_argument("--all", action="store_true", help="除临时文件和缓存外，一并删除 bin/（及根目录旧版）下的 pal3.ipa 与 pal3.ipa.sha256")
    parser.add_argument("--force", action="store_true", help="当残留构建锁无法确认旧进程状态时强制清理锁")
    args = parser.parse_args()

    if args.all and args.xcode_only:
        parser.error("--all 与 --xcode-only 不能同时使用。")

    try:
        preview = collect_preview_targets(xcode_only=args.xcode_only, include_outputs=args.all)
        kept_outputs = [] if (args.all or args.xcode_only) else find_build_outputs()

        if args.dry_run:
            for lock_path in (LOCK, LEGACY_LOCK):
                state, lock_pid = inspect_lock_at(lock_path, force=args.force)
                if state == "active":
                    print(f"[提示] 当前检测到正在运行的构建/清理锁 (PID {lock_pid}, {lock_path})，实际清理时将会中止。", flush=True)
            if not preview:
                print("没有需要清理的临时文件或缓存。")
            else:
                for path in preview:
                    print(f"将删除: {path}")
            if kept_outputs:
                names = "、".join(display_path(p, ROOT) for p in kept_outputs)
                print(f"将保留最终产物: {names}（如需一并删除请加 --all）")
            return 0

        if not preview:
            print("没有需要清理的临时文件或缓存。")
            if kept_outputs:
                names = "、".join(display_path(p, ROOT) for p in kept_outputs)
                print(f"提示: 已保留最终构建产物 {names}（如需一并删除请运行 ./clean.sh --all）。")
            return 0

        allowed_anchors = (ROOT.resolve(), darwin_temp_base())
        created_local = acquire_lock(force=args.force)
        cleanup_completed = False
        try:
            if args.xcode_only:
                xcode_dir = xcode_cache(ROOT)
                if xcode_dir.exists():
                    print(f"正在删除: {xcode_dir}", flush=True)
                    remove_entry(xcode_dir, allowed_anchors)
            else:
                validate_work_dir(LOCAL, "本机 pal3 构建目录")
                if LOCAL.is_dir():
                    for child in sorted(LOCAL.iterdir()):
                        if child == LOCK:
                            continue
                        print(f"正在删除: {child}", flush=True)
                        remove_entry(child, allowed_anchors)

                if LEGACY_LOCAL.exists() or LEGACY_LOCAL.is_symlink():
                    validate_work_dir(LEGACY_LOCAL, "项目旧版 .local 目录")
                    if LEGACY_LOCAL.is_dir():
                        for child in sorted(LEGACY_LOCAL.iterdir()):
                            print(f"正在删除: {child}", flush=True)
                            remove_entry(child, allowed_anchors)
                        remove_empty_dir_quietly(LEGACY_LOCAL)

                for pycache in find_python_caches():
                    print(f"正在删除: {pycache}", flush=True)
                    remove_entry(pycache, allowed_anchors)

                for publish_tmp in find_temp_publish_files():
                    print(f"正在删除: {publish_tmp}", flush=True)
                    remove_entry(publish_tmp, allowed_anchors)

                if args.all:
                    for output in find_build_outputs():
                        print(f"正在删除: {output}", flush=True)
                        remove_entry(output, allowed_anchors)
                    if BIN_DIR.is_dir():
                        remove_empty_dir_quietly(BIN_DIR)
                elif BIN_DIR.is_dir():
                    remove_empty_dir_quietly(BIN_DIR)

            cleanup_completed = True
        finally:
            should_remove_local = created_local or (not args.xcode_only and cleanup_completed)
            release_lock(remove_local_dir=should_remove_local)

        print("清理完成。", flush=True)
        if kept_outputs:
            names = "、".join(display_path(p, ROOT) for p in kept_outputs)
            print(f"提示: 已保留最终构建产物 {names}（如需一并删除请运行 ./clean.sh --all）。", flush=True)
        return 0
    except KeyboardInterrupt:
        print("\npal3-2-ios clean: 已中止。", file=sys.stderr)
        return 130
    except (CleanError, OSError, subprocess.CalledProcessError) as exc:
        print(f"pal3-2-ios clean: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
