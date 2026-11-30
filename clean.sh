#!/bin/bash
set -euo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if [[ "$(uname -s)" != Darwin ]]; then
    printf '%s\n' '[错误] 本项目清理脚本需要在 macOS 上运行。' >&2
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

# Avoid /usr/bin/python3 on a clean Mac without Command Line Tools, as Apple's
# stub launcher can pop up an interactive installer dialog.
PATH_PYTHON="$(type -P python3 || true)"
if [[ "$PATH_PYTHON" == /usr/bin/python3 ]]; then
    PATH_PYTHON=""
fi

for PYTHON in \
    "$PATH_PYTHON" \
    "$DEVELOPER_DIR/usr/bin/python3" \
    /Library/Developer/CommandLineTools/usr/bin/python3 \
    /opt/homebrew/bin/python3 \
    /usr/local/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/Current/bin/python3
do
    if [[ -n "$PYTHON" && -x "$PYTHON" ]] &&
        "$PYTHON" -B -c 'import sys; sys.exit(sys.version_info < (3, 9))' </dev/null 2>/dev/null; then
        export PYTHONDONTWRITEBYTECODE=1
        exec "$PYTHON" -B "$PROJECT_ROOT/tools/clean.py" "$@"
    fi
done

printf '%s\n' 'pal3-2-ios clean: 未找到可运行的 Python 3.9 或更新版本。请确保已安装 Xcode 或 Python 3.9+。' >&2
exit 1
