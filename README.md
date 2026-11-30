# pal3-2-ios —《仙剑奇侠传三》iOS 独立构建工具

本项目用于在 macOS 上从固定版本的上游源码与校验清单出发，编译生成适用于 iOS / iPadOS 的未签名《仙剑奇侠传三》（PAL3）运行容器安装包（`bin/pal3.ipa`）。

构建产物集成了 **Madeira**（Wine + FEX + DXMT）iOS 运行环境、内置 **StikJIT** 辅助组件、**PAL3patch** 分辨率与字体适配配置、中文字体支持以及专为触屏定制的 **PAL3 双区域视角优化触控布局**。

> [!IMPORTANT]
> **合规与版权前提**：本仓库**仅包含**构建脚本、适配补丁与 SHA-256 校验清单，**不包含、亦不分发**任何《仙剑奇侠传三》游戏本体文件、第三方手柄模组二进制、微软字体文件或预编译 `.ipa` 安装包。所有构建均在用户本地完成，仅供拥有正版游戏的个人在自有设备上学习与自用，**严禁公开二次分发打包后的 IPA 文件**。

---

## 目录

- [运行预览](#运行预览)
- [功能特性](#功能特性)
- [环境与软件前提](#环境与软件前提)
- [游戏本体与触控/手柄组件下载说明](#游戏本体与触控手柄组件下载说明)
- [详细使用步骤与命令](#详细使用步骤与命令)
  - [1. 检查编译环境](#1-检查编译环境)
  - [2. 执行编译打包](#2-执行编译打包)
  - [3. 签名安装与权限要求](#3-签名安装与权限要求)
  - [4. 手动放入游戏目录并开始游戏](#4-手动放入游戏目录并开始游戏)
  - [5. 清理构建临时文件与缓存](#5-清理构建临时文件与缓存)
- [在 LiveContainer 中安装、配对与开启 JIT](#在-livecontainer-中安装配对与开启-jit)
- [触控布局与配置说明](#触控布局与配置说明)
- [原生手柄模组（PAL3Gamepad）使用说明](#原生手柄模组pal3gamepad使用说明)
- [构建架构与安全校验说明](#构建架构与安全校验说明)
- [开源项目版权与第三方许可声明](#开源项目版权与第三方许可声明)

---

## 运行预览

![主菜单与定制触控手柄布局](screenshots/001.PNG)
*游戏主菜单与定制虚拟手柄触控布局（同时保留屏幕直接点击交互）*

| 宽屏高清对话与宋体文字渲染 | 宽屏 3D 场景与过场光影表现 |
| :---: | :---: |
| ![宽屏剧情对话与立绘](screenshots/002.PNG) | ![宽屏场景与诗词过场](screenshots/003.PNG) |

---

## 功能特性

- **零双份空间占用**：安装包仅打包运行时与适配补丁（不包含游戏本体）；安装后用户直接将游戏文件夹放入应用「文件」目录即可运行，避免包内与沙盒占用双份存储空间。
- **全链路 SHA-256 锁定构建**：所有上游源码提交（Commit）、Git 子模块、官方运行时文件（1,334 个文件）、补丁压缩包与构建工具均通过 `tools/inputs.lock.json` 与 `tools/runtime-manifest.json` 进行字节级大小与 SHA-256 校验。
- **本机高速隔离编译**：所有下载缓存、16 个原生静态库编译（FEX、Wine、FFmpeg、FreeType、LLVM、DXMT、Rust 配对库）及 Xcode `DerivedData` 均固定在本机用户临时目录（`$(getconf DARWIN_USER_TEMP_DIR)/pal3`）内完成，兼容外置盘或虚拟机共享目录工作区。
- **PAL3 专属触控与界面定制**：内置单游戏启动页（实时显示 JIT 状态、增强内存额度与游戏目录就绪状态）、横竖屏自适应切换，以及专为《仙剑三》调校的双视角触控手柄布局。

---

## 环境与软件前提

### 1. 构建主机要求（macOS）

| 软件 / 组件 | 版本要求 | 说明与获取方式 |
| :--- | :--- | :--- |
| **macOS** | 支持运行 Xcode 27.2 的 macOS（推荐 Apple Silicon） | 构建脚本必须在 macOS 下运行 |
| **Xcode** | **Xcode 27.2（构建号 `27B52`）** | 从 [Apple Developer Downloads](https://developer.apple.com/download/all/) 下载并放入 `/Applications/Xcode.app`（或通过 `DEVELOPER_DIR` 指定路径） |
| **iOS 真机 SDK** | **iOS 27.2 SDK（`iphoneos`）** 与 Clang | 在 `Xcode → Settings → Components → Platform Support` 中安装 iOS 平台支持 |
| **Metal Toolchain** | **`com.apple.dt.toolchain.Metal.32023.922.4`（构建号 `27B47`）** | 若缺失，`./build.sh` 可自动调用 `xcodebuild -downloadComponent metalToolchain` 下载，也可在 `Xcode → Settings → Components → Other Components` 中安装 |
| **Python** | **Python ≥ 3.9** | 完整的 Xcode 通常已自带可用 Python，也可从 [python.org](https://www.python.org/downloads/macos/) 安装 |
| **系统基础命令** | `git`、`patch`、`make`、`bash`、`tar`、`ditto`、`zip` | macOS 系统及 Xcode 首次启动配置（`-runFirstLaunch`）自带 |
| **本地编译工具链** | **CMake ≥ 3.31**、**Ninja**、**GNU Bison ≥ 3**、**Flex**、**Rust / Cargo ≥ 1.93**（含 `aarch64-apple-ios` 目标标准库） | **无需手动预装**：若本机缺失或版本不符，`./build.sh` 会在征得你确认后自动下载固定版本、校验 SHA-256 并准备到本机临时构建目录中 |

### 2. 运行设备要求（iPhone / iPad）

- **系统与架构**：64 位（`arm64`）iPhone 或 iPad（基础运行目标 iOS 18.0+；使用内置 StikJIT 需 iOS 26.0+，或配合外部 StikDebug 使用）。
- **签名与权限**：本项目生成的 `bin/pal3.ipa` 为**未签名（Unsigned）**包。使用侧载工具签名安装时必须包含：
  1. **开发者调试签名（`get-task-allow`）**：开启 JIT 动态编译所必需；
  2. **增强内存上限权限（`com.apple.developer.kernel.increased-memory-limit`）**：运行 Wine + FEX + DXMT 所必需（如使用支持扩展虚拟地址空间的签名工具，建议同时保留 `extended-virtual-addressing`）。

---

## 游戏本体与触控/手柄组件下载说明

本项目不会自动下载商业游戏或创意工坊模组，请提前在 Windows PC 上通过官方正版渠道获取：

### 1. 《仙剑奇侠传三》Windows 游戏本体（必需，安装 App 后放入手机）

1. 在 Windows PC 上安装并登录 **Steam 客户端**。
2. 前往 Steam 商店购买并下载安装 **《仙剑奇侠传三》**：
   - **Steam 商店页面**：https://store.steampowered.com/app/1536070/ （App ID：`1536070`）
3. 在 Steam 库中右键《仙剑奇侠传三》→ **管理 → 浏览本地文件**，即可找到包含 `PAL3.exe`、`basedata/`、`movie/`、`music/`、`scene/`、`snd/` 等文件的完整游戏文件夹。
   - **注意**：编译 IPA 时**不需要**选择该游戏文件夹；编译安装好 App 后，直接将该游戏文件夹拷入手机即可。

### 2. `PAL3Gamepad` 触控与手柄支持插件（强烈推荐，编译时可选打入）

为了使屏幕虚拟手柄摇杆、双区域视角滑动与物理手柄在《仙剑奇侠传三》中生效，建议在编译时打入社区手柄插件 `PAL3Gamepad`：

1. 在已拥有游戏的 Steam 客户端中，打开创意工坊项目 **`3750452312`** 并点击 **「订阅」** 等待下载完成：
   - **Steam 创意工坊页面**：https://steamcommunity.com/sharedfiles/filedetails/?id=3750452312
   - **作者发布与功能说明（Bilibili）**：https://www.bilibili.com/video/BV1JCHT6kEug/
2. 在 Steam 安装目录下找到创意工坊下载文件夹，常见路径为：
   ```text
   steamapps/workshop/content/1536070/3750452312/
   ```
3. 将该文件夹（需包含唯一一个 `PAL3Gamepad.dll` 及附带配置/说明文件）复制到你的 Mac 上（直接使用文件夹或压缩为 `.zip` 均可），在运行 `./build.sh` 提示时拖入终端即可。

---

## 详细使用步骤与命令

请在终端进入本项目根目录后执行以下命令：

### 1. 检查编译环境

仅检测当前 Mac 的 Xcode、SDK、Metal Toolchain 及编译工具状态（不下载、不开始构建）：

```sh
./build.sh --check
```

若你的 Xcode 安装在非默认位置（不在 `/Applications/Xcode.app`），可通过 `DEVELOPER_DIR` 指定：

```sh
DEVELOPER_DIR="/你的路径/Xcode.app/Contents/Developer" ./build.sh --check
```

### 2. 执行编译打包

运行主构建脚本：

```sh
./build.sh
```

脚本会按以下流程自动引导完成：

1. **环境检测与依赖准备**：列出所有工具检测结果；如有缺失的本地工具（如 CMake、Ninja、GNU Bison、Rust 等）或未完成的 Xcode 首次配置/Metal Toolchain 下载，会提示 `现在准备缺少的依赖并继续构建？[y/N]`，输入 `y` 确认后自动下载并校验安装。
2. **选择触控/手柄插件（可选）**：
   - 终端提示 `选择 PAL3Gamepad 触控/手柄插件文件夹或 ZIP（可选）` 时，将前面准备好的 `3750452312` 插件文件夹或 `.zip` 直接拖入终端并回车；
   - 若暂不打包手柄插件，直接按**回车键**跳过。
3. **自动拉取、编译与校验**：
   - 自动下载校验 `PAL3patch v5.1` 适配补丁、`simsun.ttc` 字体与官方 Madeira `v0.2.0` 运行时资源；
   - 检出固定提交的 Madeira 源码与子模块，应用 `patches/madeira-v0.2.0-pal3.patch`，下载校验 `StikJIT 1.9.0`；
   - 在本机临时目录从源码编译全部 16 个原生静态库与 4 个 FEX 生成头文件，调用 `xcodebuild` 归档打包并进行完整回验。
4. **获取产物**：
   构建成功后，产物输出在项目根目录下的 **`bin/`** 文件夹中：
   - 未签名安装包：`bin/pal3.ipa`
   - SHA-256 校验文件：`bin/pal3.ipa.sha256`

> [!NOTE]
> 为防止误覆盖已有构建结果，当 `bin/pal3.ipa` 已存在时再次运行 `./build.sh` 会报错退出。重新构建前可先移走旧包，或运行 `./clean.sh --all`。

### 3. 签名安装与权限要求

使用你常用的签名/侧载工具（如 AltStore / SideStore / Feather / Xcode / 开发者证书签名工具等）对 `bin/pal3.ipa` 进行签名并安装到 iPhone 或 iPad，确保签名保留 **`get-task-allow`** 与 **`increased-memory-limit`** 权限。

### 4. 手动放入游戏目录并开始游戏

1. **首次打开应用初始化目录**：在手机上先打开一次刚安装的 **「仙剑奇侠传3」**（英文系统下名称为 **Pal3**），应用会自动在沙盒文稿目录下创建好 `wine/drive_c` 目录并配置好中文字体。
2. **复制游戏文件夹**：打开 iOS / iPadOS 系统自带的 **「文件」（Files）** App（也可通过 Mac Finder「文件」页签或爱思/iMazing 文件共享），将完整的 Windows 版《仙剑奇侠传三》文件夹复制到以下路径：
   - **简体中文系统路径**：`我的 iPhone / 仙剑奇侠传3 / wine / drive_c / PAL3`
   - **英文系统路径**：`On My iPhone / Pal3 / wine / drive_c / PAL3`
   > 即确保 `PAL3.exe`、`basedata` 等游戏文件位于该 `PAL3` 文件夹内。
3. **启动游戏**：切回 **「仙剑奇侠传3」** 应用：
   - 应用检测到 `wine/drive_c/PAL3` 文件夹存在后，会自动将随包携带的 4 个适配补丁文件（`PAL3.dll`、`PAL3patch.dll`、`PAL3patch.conf`、`config.ini`）及可选 `plugins/PAL3Gamepad.dll` 原地补入该目录，并清理可能与 DXMT 冲突的 PC 端 `d3d9.dll` / `wined3d.dll`；
   - 在主页确认 **「JIT 实时状态」**（已开启）、**「内存额度」**（已授权）与 **「游戏目录」**（已就绪）三项均变为就绪状态后，点击 **「启动游戏」** 即可进入游戏。

### 5. 清理构建临时文件与缓存

构建过程中的全部临时文件、源码缓存、原生编译产物与 Xcode `DerivedData` 均存放在 macOS 用户临时目录 `$(getconf DARWIN_USER_TEMP_DIR)/pal3` 下。可使用 `./clean.sh` 按需清理：

```sh
# 清理本机全部编译临时文件与缓存（默认保留已生成的 bin/pal3.ipa 与 bin/pal3.ipa.sha256）
./clean.sh

# 仅预览将要删除的目录与文件清单，不执行实际删除
./clean.sh --dry-run

# 仅清理 Xcode DerivedData 与模块缓存（保留已编译好的 C++/Rust 原生静态库与下载缓存，便于快速二次打包）
./clean.sh --xcode-only

# 彻底清理全部临时文件、缓存，并一并删除 bin/pal3.ipa 与 bin/pal3.ipa.sha256
./clean.sh --all

# 若上次构建被强制终止导致构建锁状态无法自动确认，强制解锁并执行清理
./clean.sh --force
```

---

## 在 LiveContainer 中安装、配对与开启 JIT

如果你将 `bin/pal3.ipa` 安装在 **LiveContainer** 容器内运行（而非作为独立桌面 App 侧载），本项目已专门集成 LiveContainer 内置自启 JIT（`Built-in StikJIT`）兼容支持。请严格按以下顺序完成设置与设备配对：

### 1. 前置要求

- **LiveContainer 版本**：使用 **LiveContainer `3.8.13` 或更新版本**（LiveContainer 本身需具备 `get-task-allow` 开发调试签名及 `Increased Memory Limit` 增强内存权限）。
- **iOS 版本与本地回环 VPN**：内置 StikJIT 需要 **iOS 26.0 或更高版本**，并在手机上安装本地回环隧道工具（如 **StosVPN** 或 **LocalDevVPN**），用于本机无线调试端口回环通信。

### 2. 开启辅助进程支持并重装应用

由于内置 JIT 依赖包内的独立扩展子进程（`MadeiraJITHelper.appex`）反向挂载主程序，必须在 LiveContainer 中为其开启辅助进程支持：

1. 将 `bin/pal3.ipa` 导入 LiveContainer；
2. 在 LiveContainer 应用列表中长按 **「仙剑奇侠传3 / Pal3」**，进入该应用的独立设置（Settings）；
3. 开启 **`Helper Process Support`**（辅助进程支持）开关；
4. **重新导入/覆盖安装一次 `bin/pal3.ipa`**（开启 `Helper Process Support` 后必须重装一次该应用，LiveContainer 才会正确注册并处理包内的 `.appex` 扩展）；
5. 从 LiveContainer 启动游戏时，请使用 **全屏模式（Full Screen）** 运行。

### 3. 完成设备无线调试配对（首次仅需配置一次）

进入「仙剑奇侠传3」主页后，点击 **「JIT 实时状态」右侧的齿轮图标 `⚙️`** 打开 **JIT 设置与设备配对** 页面，任选以下一种方式完成配对：

- **方式一：手机本机免电脑 Wi-Fi 配对（推荐）**
  1. 确保手机已连接任意 **Wi-Fi 网络**（iOS 远程配对服务依赖 Wi-Fi 接口广播，蜂窝数据下无法发起配对）；
  2. 在游戏内 JIT 设置页点击本机配对按钮，当系统弹窗询问 **“允许查找并连接本地网络上的设备”** 时点击 **「允许」**；
  3. 系统随后会弹出 **「要信任此电脑吗？」** 提示框，点击 **「信任」** 并输入手机锁屏密码，即可直接在机内生成并保存配对记录，全程无需电脑。
- **方式二：导入已有的配对文件（`.mobiledevicepairing` / `.plist`）**
  1. 如果你之前已经为 SideStore、StikDebug 或 LiveContainer 生成过配对文件，直接在游戏内 JIT 设置页点击导入并选择该配对文件即可；
  2. 如需通过电脑重新生成，可将手机用数据线连接电脑（在手机上点选「信任」），使用 [idevice_pair](https://github.com/jkcoxson/idevice_pair) 或 `jitterbugpair` 导出 `<UDID>.mobiledevicepairing` 文件并传至手机「文件」App，再在游戏 JIT 设置页导入。

### 4. 启用 LiveContainer 内置 JIT

完成配对后，仍在游戏内的 `⚙️` JIT 设置页面确认以下两项设置：

1. 开启 **`Allow built-in JIT in LiveContainer`**（允许在 LiveContainer 中使用内置 JIT）兼容开关；
2. 将上方的 **`JIT method`** 手动选择为 **`Built-in StikJIT`**（注意：请勿保留为 `Automatic`，否则当手机同时装有外部 StikDebug 时，`Automatic` 可能会优先尝试跳转外部应用而非调用内置辅助进程）。

设置完成后返回游戏主页：先确保后台已连接开启 **StosVPN**（或 LocalDevVPN），再点按主页的 **「JIT 实时状态」** 卡片，等待 1～2 秒显示为绿色的 **「已开启」** 即可。

> [!TIP]
> **LiveContainer 下的游戏目录放置位置**：在 LiveContainer 中长按「仙剑奇侠传3 / Pal3」，选择 **「Open Data Folder」（打开数据文件夹）**，即可直接定位到该应用的沙盒目录；再进入其中的 `Documents / wine / drive_c /` 目录，将完整的 `PAL3` 游戏文件夹放入 `Documents/wine/drive_c/PAL3` 即可。

---

## 触控布局与配置说明

- **PAL3 优化布局**：
  - **左下区域（显示虚拟摇杆 LS）**：控制角色移动；
  - **右侧区域（正常方向 RS 触控区）**：滑动控制镜头旋转；
  - **左上区域（X/Y 双向反转 RS 触控区）**：向左滑使镜头向右转，贴合单手/双拇指操作习惯；
  - **中央区域**：保留直接触屏点击，方便直接点按《仙剑三》鼠标驱动的菜单与对话选项；
  - **默认按键映射**：`B` 确认、`A` 取消、`Y` 地图、`X` 菜单；`LB`/`RB` 切换大类，`LT`/`RT` 切换子分类；`View` 切换领队角色，`Menu` 对应 Start。
- **游戏内设置与存档保护**：
  - 游戏运行中可呼出菜单调整画面比例、帧率、分辨率、音量缓冲及编辑当前触控按键位置/透明度/大小；
  - 首次完成目录初始化后，应用会在 `Documents/PalIOS-install-state.json` 记录状态，后续启动**自动保留**你的游戏存档（`save/`）以及你自行修改过的 `PAL3patch.conf`、`config.ini` 和 `plugins/PAL3Gamepad.toml`。

---

## 原生手柄模组（PAL3Gamepad）使用说明

### 1. 安装方式（二选一）

- **编译时打包（推荐）**：运行 `./build.sh` 时按提示拖入 Steam 创意工坊 `3750452312` 插件目录或 `.zip`，应用首次初始化游戏目录时会自动补入 `wine/drive_c/PAL3/plugins/PAL3Gamepad.dll` 及默认配置文件。
- **后续手动放入**：若编译时跳过了插件选择，也可随时通过 iOS「文件」App 将 `PAL3Gamepad.dll`（及附带的 `PAL3Gamepad.toml` 等文件）手动复制到 `wine/drive_c/PAL3/plugins/` 目录下（注意：启用状态的文件名必须为 `PAL3Gamepad.dll`，不能带有 `.disabled` 后缀）。

### 2. 启用与停用模组

无需手动修改文件名，可在以下两处随时切换开关（底层会自动将 `PAL3/plugins/PAL3Gamepad.dll` 与 `PAL3Gamepad.dll.disabled` 互改，且停用状态在后续启动校验中会自动保留，不会被重新覆盖开启）：

1. **启动游戏前**：点击主页右上角 **「Madeira 设置」→「PAL3」→「原生手柄模组」**，切换后直接点击「启动游戏」即刻生效；
2. **游戏运行中**：呼出暂停菜单 → **「PAL3 游戏设置」→「原生手柄模组」→「启用原生手柄模组」**，切换后退出并重新启动游戏生效。

### 3. 在游戏内呼出「手柄模组设置」界面

> [!IMPORTANT]
> 模组设置界面直接挂载在游戏 3D 场景渲染循环上，**必须先进入 3D 地图探索场景**（读取存档「旧的回忆」，或「新的开始」看完片头动画与初始对话后能自由操控主角走动时）才能打开；**主标题菜单、过场动画与读盘画面均不可呼出**。

进入 3D 地图场景后，可通过以下任意一种方式呼出模组内部设置界面：

1. **暂停菜单一键呼出（推荐，最适合触屏）**：打开游戏内暂停菜单，点击 **「手柄模组设置」**，菜单会自动收起并向游戏发送呼出热键，直接弹出模组设置面板（若本次运行未加载模组，该按钮会置灰提示需重启生效）。
2. **手柄 / 虚拟按键组合呼出**：先同时按住 **`LT + RT`**（Switch 手柄为 `ZL + ZR`，PS 手柄为 `L2 + R2`），保持按住的同时按一下 **`View / Back`**（左侧菜单键 `Select` / `Share` / `-`；屏幕虚拟触控对应左上角 `LT` + 右上角 `RT` + 左下角 `View`）。
3. **软键盘 / 外接键盘单键呼出**：在暂停菜单点击 **「键盘」**（或使用外接键盘），点按数字 `1` 左侧的重音符键 **`` ` ``**（`~` 键，不要同时按 `Ctrl`）即可弹出。

### 4. 可调参数与配置文件保存

- **主要可调项**：在模组设置界面内可调整确认/取消键互换（A/B 交换）、右摇杆视角速度与反转、左右摇杆死区、现代快捷战斗 / 经典菜单战斗模式、游戏内按键图标样式（Xbox / PlayStation / Switch）以及御剑飞行速度等。
- **配置保存与保护**：所有修改会自动保存在 `wine/drive_c/PAL3/plugins/PAL3Gamepad.toml`（也可直接在「文件」App 中手动编辑该文件），后续应用启动校验会自动保留你的配置文件，不会覆盖。

---

## 构建架构与安全校验说明

- **仓库目录结构**：
  - `build.sh` / `tools/build.py`：主构建入口与打包回验脚本
  - `clean.sh` / `tools/clean.py`：本机临时缓存与产物清理脚本
  - `patches/madeira-v0.2.0-pal3.patch`：基于 Madeira `v0.2.0` 的 PAL3 单游戏前端、目录安装器与触控布局集成补丁
  - `patches/madeira-v0.2.0-native-build.patch`：原生静态库交叉编译兼容补丁
  - `inputs/`：应用图标（`AppIcon-1024.png`）、PAL3 适配文件清单与字体来源说明
  - `tools/inputs.lock.json` / `tools/runtime-manifest.json`：全量源码、依赖与运行时文件 SHA-256 哈希锁清单
- **零签名与隐私安全**：构建全程传入 `CODE_SIGNING_ALLOWED=NO`，不读取本机任何 Apple ID、开发者证书或描述文件，也不会上传任何本地数据。

---

## 开源项目版权与第三方许可声明

本项目基于众多优秀的开源软件构建。各上游项目、库及资源的著作权归其各自作者与权利人所有：

### 1. 本仓库许可证（Project License）

本仓库中的集成补丁（`patches/madeira-v0.2.0-pal3.patch` 等）衍生自 [Madeira](https://github.com/willfaust/Madeira)（`v0.2.0`）。根据 GNU GPL v3 条款，本仓库代码与补丁遵循 **GNU General Public License v3.0 or later（[`LICENSE`](LICENSE)）** 发布，并保留上游作者授予的 **Madeira Converter Exception, version 1（[`LICENSE-EXCEPTION.md`](LICENSE-EXCEPTION.md)）** 附加许可条款（编译生成的 IPA 包内 `legal/` 与 `licenses/` 目录亦完整附带了 GPL-3.0、LGPL-2.1 及各组件许可证原文）。

### 2. 核心上游开源项目与编译链接组件

| 项目 / 组件名称 | 作者 / 上游仓库 | 许可证（License） | 在本项目中的使用方式 |
| :--- | :--- | :--- | :--- |
| **Madeira** (`v0.2.0`) | Will Faust · [willfaust/Madeira](https://github.com/willfaust/Madeira) | **GPL-3.0-or-later**（含 Madeira Converter Exception v1） | 构建时克隆固定提交 `5fda6a0e9543e5de1df010aff35748ab913fd0d9` 并从官方发行包校验提取运行时资源 |
| **Wine** (`11.4` / Madeira fork) | WineHQ & contributors · [winehq.org](https://www.winehq.org/) / [willfaust/wine](https://github.com/willfaust/wine) | **LGPL-2.1-or-later**（上游）/ 见包内 `legal/LICENSES/LGPL-2.1.txt` 与 Madeira 许可说明 | 构建时编译 `libntdll_unix.a`、`libwin32u_unix.a`、`libwineserver.a` 及提取 PE 运行时模块 |
| **FEX-Emu** (Madeira fork) | FEX-Emu Team · [FEX-Emu/FEX](https://github.com/FEX-Emu/FEX) / [willfaust/FEX](https://github.com/willfaust/FEX) | **MIT License** | 构建时从固定子模块编译 `libFEXCore.a` 等 x86/x86_64 转译核心静态库及生成头文件 |
| **FEX 子模块依赖** (`fmt`, `unordered_dense`, `xxHash`, `SoftFloat-3e`, `range-v3`, `jemalloc`, `rpmalloc`) | 各对应开源作者（Victor Zverovich, Martin Leitner-Ankerl, Yann Collet, John R. Hauser, Eric Niebler 等） | **MIT** / **BSD-2-Clause** / **BSD-3-Clause** / **BSL-1.0** / **0BSD** | 随 FEX 子模块在构建时静态编译链接 |
| **DXMT** (Madeira fork) | 3Shain & contributors · [3Shain/dxmt](https://github.com/3Shain/dxmt) / [willfaust/dxmt](https://github.com/willfaust/dxmt) | **MIT** / **LGPL-2.1-or-later**（含 D3D9 前端 [LGPL-2.1]、DirectX-Headers [MIT]、NVAPI headers [MIT]） | 构建时编译 `libdxmt_combined.a`（Direct3D 至 Apple Metal 转换层） |
| **LLVM Project** | LLVM Developer Group · [llvm/llvm-project](https://github.com/llvm/llvm-project) | **Apache-2.0 WITH LLVM-exception** | 构建时拉取固定源码提交编译 `LLVMPasses` / `LLVMBitWriter` 供 DXMT 着色器编译使用 |
| **FFmpeg** (`7.1.1`) | FFmpeg developers · [ffmpeg.org](https://ffmpeg.org/) | **LGPL-2.1-or-later**（编译参数显式指定 `--disable-gpl --disable-nonfree --disable-version3`） | 构建时编译 `libavcodec.a`、`libavformat.a`、`libavutil.a`、`libswresample.a` |
| **FreeType** | The FreeType Project · [freetype.org](https://freetype.org/) | **FreeType License (FTL)** / **GPL-2.0-or-later** | 构建时编译供 Wine `dwrite` / 字体光栅化链接使用 |
| **GnuTLS** (`3.8.9`) / **Nettle & Hogweed** (`3.10.1`) / **GMP** (`6.3.0`) | GnuTLS / Niels Möller / GNU Project | **LGPL-2.1-or-later** / **LGPL-3.0-or-later** | 随 Madeira 固定源码校验提取 `libgnutls.a`、`libnettle.a`、`libhogweed.a`、`libgmp.a` |
| **StikJIT** (`1.9.0`) | StikDebug Team · [StikDebug/StikJIT](https://github.com/StikDebug/StikJIT) | **MPL-2.0** | 构建时从官方 GitHub Release 下载 `StikJIT.xcframework.zip` 并校验嵌入 |
| **Madeira Rust 配对组件及依赖 Crates** (`madeira_rppairing`, `idevice` 等) | Will Faust & crates.io 各组件作者 | 各 crate 声明许可（MIT / Apache-2.0 / BSD 等） | 构建时由 `notices.py` 自动扫描 `Cargo.lock` 并将全部第三方许可证写入包内 `legal/LICENSES-rppairing-crates.txt` |
| **Madeira 运行时图形与兼容层组件** (`MoltenVK`, `Mesa`, `DXVK`, `vkd3d-proton`, `dxbc-spirv`, `dxil-spirv`, `LuaJIT`, `Zstandard`, `libdisplay-info`) | Khronos / Mesa3D / Philip Rebohle / Hans-Kristian Arntzen / Mike Pall / Meta 等 | **Apache-2.0** / **MIT** / **zlib** / **LGPL-2.1** / **BSD** | 随官方 Madeira 运行时还原，完整许可证文本均保留在应用包内 `licenses/` 目录下 |
| **PAL3patch（仙剑三分辨率补丁 `v5.1`）** | 章博阳 (zhangboyang) · [zhangboyang/PAL3patch](https://github.com/zhangboyang/PAL3patch) | 原作者版权所有（源码仓库内各模块含 MIT / BSD / LGPL 等声明，发行包未附单独再分发许可；详见 `inputs/pal3-support/zhangboyang-PAL3patch-README.md`） | 本仓库不直接包含其二进制；构建预检时由脚本从作者官方 GitHub Release 自动下载供本地个人构建使用 |

### 3. 本地构建辅助工具（仅在编译机临时目录使用，不打入 IPA）

构建过程中按需自动下载至本机临时目录的工具包括：**CMake**（BSD-3-Clause）、**Ninja**（Apache-2.0）、**GNU Bison**（GPL-3.0-or-later with Bison Exception）、**Flex**（BSD-like）、**Rust Toolchain**（MIT / Apache-2.0）以及 **llvm-mingw**（ISC / Apache-2.0 WITH LLVM-exception），其版权归各自项目所有。

### 4. 非开源 / 专有权利声明

- **《仙剑奇侠传三》游戏本体及相关商标/美术资源**：著作权与商标权归软星科技（北京）有限公司 / 中手游等相关权利人所有。本项目与官方无任何关联，不包含任何游戏本体资源，用户须自行通过合法正版渠道购买获取。
- **PAL3Gamepad 创意工坊模组**：著作权归模组原作者及其引用的第三方开源库（如 SDL [zlib] 等）所有。本仓库不包含该模组，由用户自行前往 Steam 创意工坊下载并在本地选择性使用。
- **SimSun（宋体 `simsun.ttc`）字体**：著作权归北京中易中标电子信息技术有限公司 / Microsoft Corporation 所有，**不受** Wine LGPL 或 GPL 许可证覆盖（详见 `inputs/fonts/README.md`）。本仓库不包含该字体文件，仅在用户本机执行个人构建时从微软官方字体服务地址拉取缓存。
- **Apple Metal Shader Converter 及系统框架**：`libmetalirconverter.dylib` 等组件受 Apple 专有许可协议约束（详见应用包内 `d3d12/` 许可说明）。
