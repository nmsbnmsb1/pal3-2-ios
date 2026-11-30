#!/bin/bash
set -euo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if [[ "$(uname -s)" != Darwin ]]; then
    printf '%s\n' '[缺少] 本项目需要 macOS 和完整的 Xcode。' >&2
    exit 1
fi

DEFAULT_DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
if [[ -z "${DEVELOPER_DIR:-}" ]]; then
    DEVELOPER_DIR="$DEFAULT_DEVELOPER_DIR"
    if [[ ! -x "$DEVELOPER_DIR/usr/bin/xcodebuild" ]]; then
        SELECTED_DIR="$(/usr/bin/xcode-select -p 2>/dev/null || true)"
        if [[ -n "$SELECTED_DIR" && -x "$SELECTED_DIR/usr/bin/xcodebuild" ]]; then
            DEVELOPER_DIR="$SELECTED_DIR"
        fi
    fi
elif [[ -d "$DEVELOPER_DIR/Contents/Developer" ]]; then
    DEVELOPER_DIR="$DEVELOPER_DIR/Contents/Developer"
fi
if [[ -d "$DEVELOPER_DIR" ]]; then
    DEVELOPER_DIR="$(cd -- "$DEVELOPER_DIR" && pwd -P)"
fi
export DEVELOPER_DIR

# /usr/bin/python3 is an Apple launcher that can trigger a tools installer
# on a clean Mac. Prefer the actual bundled interpreter in that case.
PATH_PYTHON="$(type -P python3 || true)"
if [[ "$PATH_PYTHON" == /usr/bin/python3 ]]; then
    PATH_PYTHON=""
fi
for PYTHON in "$PATH_PYTHON" "$DEVELOPER_DIR/usr/bin/python3" /Library/Developer/CommandLineTools/usr/bin/python3; do
    if [[ -n "$PYTHON" && -x "$PYTHON" ]] &&
        "$PYTHON" -B -c 'import sys; sys.exit(sys.version_info < (3, 9))' </dev/null 2>/dev/null; then
        exec "$PYTHON" -B "$PROJECT_ROOT/tools/build.py" "$@"
    fi
done

printf '%s\n' 'pal3-2-ios 编译环境检查' >&2
printf '%s\n' '[需处理] 未找到可运行的 Python 3.9 或更新版本。完整的 Xcode 通常自带 Python，也可从 https://www.python.org/downloads/macos/ 安装。' >&2
if [[ ! -x "$DEVELOPER_DIR/usr/bin/xcodebuild" ]]; then
    printf '[需处理] %s 下未找到完整的 Xcode。请从 https://developer.apple.com/download/all/ 下载 Xcode 27.2（构建号 27B52）。\n' "$DEVELOPER_DIR" >&2
    printf '%s\n' '将 Xcode.app 放入 /Applications。若使用其他位置，可运行 DEVELOPER_DIR="/路径/Xcode.app/Contents/Developer" ./build.sh。' >&2
fi
printf '%s\n' '[待检查] Xcode 协议与首次启动、iOS SDK、Metal Toolchain 和 Rust iOS 目标。' >&2
for TOOL in cmake ninja bison flex cargo rustc; do
    TOOL_PATH="$(type -P "$TOOL" || true)"
    if [[ -n "$TOOL_PATH" ]]; then
        printf '[待检查] %s  %s，版本和可用性待验证。\n' "$TOOL" "$TOOL_PATH" >&2
    else
        printf '[未在 PATH 找到] %s  启用 Python 后再检查项目本地工具。\n' "$TOOL" >&2
    fi
done
printf '%s\n' '安装上述前置软件后，再运行 ./build.sh。' >&2
exit 1
