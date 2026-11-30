"""Report and optionally prepare the dependencies used by build.sh."""
from __future__ import annotations

import os
from pathlib import Path
import platform
import shlex
import subprocess
import sys

from bootstrap_build_tools import (
    TOOL_BINS, TOOL_ROOT, at_least, configure_build_tools, install_tool, local_directory, version,
)
from native import RUST_TARGET, has_modern_bison, rust_target_installed, verify_build_tools
from preflight import LOCAL, TOOLCHAIN_REQUIREMENTS, inspect_toolchain
from source import SourceError

SYSTEM_TOOLS = ("/usr/bin/tar", "/usr/bin/ditto", "/usr/bin/zip")
HOST_TOOLS = ("git", "patch", "make", "bash")
IOS_SETTINGS = "在 Xcode → Settings → Components → Platform Support 中安装 iOS，然后等待安装完成。"
METAL_SETTINGS = "在 Xcode → Settings → Components → Other Components 中可下载安装 Metal Toolchain。"


def report(label: str, ready: bool | None, detail: str = "") -> None:
    status = {True: "通过", False: "需处理", None: "待检查"}[ready]
    print(f"[{status}] {label}" + (f"  {detail}" if detail else ""), flush=True)


def show_toolchain(checks: dict[str, tuple[bool | None, str]]) -> None:
    for name, (ready, detail) in checks.items():
        report(TOOLCHAIN_REQUIREMENTS[name], ready, detail)


def inspect_host_tools(env: dict[str, str], developer_tools: bool, first_launch: bool | None) -> bool:
    ready = True
    for path in SYSTEM_TOOLS:
        available = os.path.isfile(path) and os.access(path, os.X_OK)
        report(path, available, "" if available else "请修复 macOS 提供的工具。")
        ready = ready and available
    for name in HOST_TOOLS:
        output = version(name, env, developer_tools=developer_tools)
        if not output and first_launch is False and name in {"git", "make"}:
            report(name, None, "完成 Xcode 首次启动后复查。")
        else:
            report(name, bool(output), output.splitlines()[0] if output else "命令不可用，请检查 Xcode 或 PATH。")
            ready = ready and bool(output)
    return ready


def inspect_local_tools(env: dict[str, str], developer_tools: bool) -> list[str]:
    versions = {
        name: version(name, env, developer_tools=developer_tools)
        for name in ("cmake", "ninja", "bison", "flex", "cargo", "rustc")
    }
    checks = (
        ("cmake", "CMake ≥ 3.31", at_least(versions["cmake"], (3, 31)), "cmake"),
        ("ninja", "Ninja", bool(versions["ninja"]), "ninja"),
        ("bison", "GNU Bison ≥ 3", has_modern_bison(versions["bison"]), "bison"),
        ("flex", "Flex", bool(versions["flex"]), "flex"),
        ("cargo", "Cargo ≥ 1.93", at_least(versions["cargo"], (1, 93)), "rust"),
        ("rustc", "rustc ≥ 1.93", at_least(versions["rustc"], (1, 93)), "rust"),
    )
    missing = set()
    for name, label, ready, installer in checks:
        output = versions[name]
        report(label, ready, output.splitlines()[0] if output else "命令不可用。")
        if not ready:
            missing.add(installer)
    target_ready = bool(versions["rustc"]) and rust_target_installed(env)
    report(f"Rust 目标 {RUST_TARGET}", target_ready, "" if target_ready else "未检测到目标标准库。")
    if not target_ready:
        missing.add("rust")
    return [name for name in TOOL_BINS if name in missing]


def run_setup(step: str, command: list[str], env: dict[str, str]) -> None:
    print(f"\n{step}\n  {shlex.join(command)}", flush=True)
    result = subprocess.run(command, env=env, check=False)
    if result.returncode:
        raise SourceError(f"{step}未完成（退出码 {result.returncode}）。处理上方错误后重新运行 ./build.sh。")


def check_build_environment(*, install_tools: bool = False) -> dict[str, str]:
    if sys.version_info < (3, 9) or platform.system() != "Darwin":
        raise SourceError("本项目需要 macOS 和 Python 3.9 或更新版本。")

    env = os.environ.copy()
    env.pop("TOOLCHAINS", None)
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "GIT_TERMINAL_PROMPT": "0"})
    developer_dir = env.get("DEVELOPER_DIR") or "/Applications/Xcode.app/Contents/Developer"
    env["DEVELOPER_DIR"] = developer_dir
    original_path = env.get("PATH", os.defpath)
    configure_build_tools(env)

    print(f"pal3-2-ios 编译环境检查\nXcode 开发工具路径  {developer_dir}", flush=True)
    report("Python ≥ 3.9", True, f"{platform.python_version()}（{sys.executable}）")
    checks = inspect_toolchain(env)
    show_toolchain(checks)
    probe_env = env
    developer_tools = os.access(Path(developer_dir) / "usr/bin/xcodebuild", os.X_OK)
    command_line_tools = Path("/Library/Developer/CommandLineTools")
    if not developer_tools and (command_line_tools / "usr/bin/clang").is_file():
        developer_tools = True
        probe_env = {**env, "DEVELOPER_DIR": str(command_line_tools)}
    host_ready = inspect_host_tools(probe_env, developer_tools, checks["first_launch"][0])
    missing = inspect_local_tools(probe_env, developer_tools)

    if not checks["xcode"][0]:
        print("请从 https://developer.apple.com/download/all/ 下载上方列出的完整 Xcode 版本，放入 /Applications。", flush=True)
        print('若安装在其他位置，可运行 DEVELOPER_DIR="/路径/Xcode.app/Contents/Developer" ./build.sh。', flush=True)
        raise SourceError("准备好指定版本的 Xcode 后，重新运行 ./build.sh。")

    if all(ready for ready, _ in checks.values()) and host_ready and not missing:
        if install_tools:
            configure_build_directories(env)
        print("编译环境已就绪。", flush=True)
        return env

    if not checks["first_launch"][0]:
        print("• Xcode 首次启动需要管理员权限。脚本会显示 Apple 协议，请阅读并按提示输入 agree。"
              "也可以手动打开所选 Xcode，按界面提示完成首次启动。", flush=True)
    if not checks["ios"][0]:
        print(f"• 如仍缺少 iOS 真机 SDK，脚本会打开所选 Xcode。{IOS_SETTINGS}", flush=True)
    if not checks["metal"][0]:
        print(f"• 如仍缺少所需 Metal Toolchain，脚本会通过 xcodebuild 下载。{METAL_SETTINGS}", flush=True)
    if missing:
        print(f"• 待安装的本地工具包  {', '.join(missing)}，保存到 {TOOL_ROOT}/。", flush=True)
    if not host_ready:
        raise SourceError("请先修复上方列出的系统或主机构建工具，再运行 ./build.sh。")

    if not install_tools:
        raise SourceError("环境尚未就绪。运行 ./build.sh 可进入安装流程。")
    if not sys.stdin.isatty():
        raise SourceError("请在交互式终端运行 ./build.sh，确认安装所需依赖。")
    if input("现在准备缺少的依赖并继续构建？[y/N] ").strip().lower() not in {"y", "yes"}:
        raise SourceError("已取消依赖安装。准备好后可重新运行 ./build.sh。")

    configure_build_directories(env)
    if not checks["first_launch"][0]:
        sudo_xcode = ["/usr/bin/sudo", "/usr/bin/env", f"DEVELOPER_DIR={developer_dir}", "/usr/bin/xcodebuild"]
        run_setup("阅读并同意 Xcode 软件许可", [*sudo_xcode, "-license"], env)
        run_setup("安装 Xcode 首次启动所需的系统组件", [*sudo_xcode, "-runFirstLaunch"], env)
        checks = inspect_toolchain(env)
        show_toolchain(checks)
        if not checks["xcode"][0] or not checks["first_launch"][0]:
            raise SourceError("Xcode 首次启动配置尚未完成。请打开所选 Xcode 检查提示，再运行 ./build.sh。")
        if not inspect_host_tools(env, True, True):
            raise SourceError("请修复上方列出的主机构建工具，再运行 ./build.sh。")
        print("重新检查本地构建工具。", flush=True)
        missing = inspect_local_tools(env, developer_tools=True)

    if not checks["ios"][0]:
        xcode_app = Path(developer_dir).resolve().parent.parent
        run_setup(IOS_SETTINGS, ["/usr/bin/open", str(xcode_app)], env)
        input("iOS 平台支持安装完成后，按回车重新检查。")
        checks = inspect_toolchain(env)
        show_toolchain(checks)
        if not checks["ios"][0]:
            raise SourceError("仍无法使用所需的 iOS 真机 SDK。请检查平台安装进度及 Xcode 安装是否完整，再运行 ./build.sh。")

    if not checks["metal"][0]:
        run_setup("下载所选 Xcode 的 Metal Toolchain", ["/usr/bin/xcodebuild", "-downloadComponent", "metalToolchain"], env)
        checks = inspect_toolchain(env)
        show_toolchain(checks)
    if not all(ready for ready, _ in checks.values()):
        raise SourceError("Xcode 组件检查未通过。请按上方提示处理后重新运行 ./build.sh。")

    for name in missing:
        install_tool(name, env)
        env["PATH"] = original_path
        configure_build_tools(env)
    if missing and inspect_local_tools(env, developer_tools=True):
        raise SourceError(f"本地构建工具复查未通过。请检查上方版本和 {TOOL_ROOT / 'logs'} 下的安装日志。")
    verify_build_tools(env, include_xcode=False)
    print("编译环境已就绪。", flush=True)
    return env


def configure_build_directories(env: dict[str, str]) -> None:
    temp_dir = str(local_directory(LOCAL / "preflight/tmp"))
    env.update({
        "TMPDIR": temp_dir,
        "TMP": temp_dir,
        "TEMP": temp_dir,
        "XDG_CACHE_HOME": str(local_directory(LOCAL / "cache/preflight")),
    })
