<div align="center">

# Maimai-Win-Launcher

**适用于舞萌手台 Windows 主机的舞萌游戏启动器，避免频繁使用鼠标和键盘，支持触摸屏与按键操作**

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078D6?style=flat-square&logo=windows)](https://github.com/dhc316/Maimai-Win-Launcher)
[![CI](https://github.com/dhc316/Maimai-Win-Launcher/actions/workflows/ci.yml/badge.svg)](https://github.com/dhc316/Maimai-Win-Launcher/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Hardware](https://img.shields.io/badge/Hardware-全系内屏与外键%20(串口%20%2F%20IO4%20%2F%20mmlio%20%2F%20ADX%20%2F%20NPro%20%2F%20PDX%20%2F%20FLTouch)-FF5E9C?style=flat-square)](#触屏与外键操作一览)
[![License](https://img.shields.io/badge/License-CC%20BY--NC--SA%204.0-20A88A?style=flat-square)](LICENSE)

</div>

---

在自制舞萌机台 / 手台 Windows 主机上玩游戏，你一定遇到过这些痛点：
- 机台外壳只露出 **下屏正圆 + 上屏 12:5 矩形**，Windows 任务栏和软件窗口的四个角全被圆框挡死，点不到关闭按钮；
- 每次换游戏、开工具软件、调音量或关机，都要弯腰去摸鼠标和键盘；
- 启动器一旦占着触摸串口（`COM3`），进游戏后触摸屏直接失灵；外键映射在键盘模式时，开个记事本还会乱打一串 `qwedcxza`。

**Maimai-Win-Launcher** 就是为此而生的 **Windows 圆屏启动器与机台桌面外壳**：开机直接进入舞萌 DX PRiSM 风格的圆形主界面，**全程只用手台 8 个实体外键和 34 区触摸屏**即可选游戏、启动/关闭任意软件、切换设置甚至重启关机；**打开任何 Windows 软件窗口时，都会自动将其缩放并归位到圆屏内可完整展示的合适尺寸**，四角和标题栏按钮绝不被机台圆框遮挡；进入游戏前自动安全释放 COM 串口并切回全屏，退出游戏无缝回归桌面。

<div align="center">
<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/home_v2_apps.png" alt="v2.0 圆形触控主界面（桌面软件环 + 上屏实时监控）" width="100%" /><br/>
      <b>主页第 1 页 · 1:1 物理触控软件环 + 上屏硬件监控</b>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/home_v2_cmds.png" alt="v2.0 3D 翻转快捷指令环（中心游戏库不动）" width="100%" /><br/>
      <b>主页第 2 页 · 3D 翻转快捷指令环（告别 Alt+F4）</b>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/game_select.png" alt="舞萌 DX 风格选游戏轮播页" width="100%" /><br/>
      <b>游戏库 · 3D 轮播选游戏页面</b>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/dual_2p_companion.png" alt="2P 双竖屏拼接伴随监控模式（方案 A）" width="100%" /><br/>
      <b>2P 双竖屏拼接（方案 A）· 副屏监控仪表盘与大时钟</b>
    </td>
  </tr>
</table>
</div>

---

## v2.0.0 首个正式版（First Stable Release）

经过多轮深度 Debug 与主流舞萌手台、内屏协议及多分辨率单/双屏适配，**Maimai-Win-Launcher v2.0.0 首个正式版**正式发布！至此，项目最初设想的绝大多数核心功能已完整落地：全手台 8 外键 + 34 区内屏操控、1:1 传感器触控软件环、3D 翻转快捷指令环、窗口自动缩放防遮挡、上屏 12:5 现代任务栏与实时硬件监控、1080P / 2K / 4K 单屏与 2P 双竖屏拼接预设、外圈 8 键 RGB 联动、内置 34 区硬件测试、一键检查更新与可跳过实操引导。

> **实机验证说明**：本版本目前仅在 **HDX 1080P 单屏** 机台环境完成实机验证；其余手台/内屏协议（SEGA IO4 / Maimoller `mmlio` / ADX / NPro / PDX / FLTouch）以及 2K/4K、2P 双竖屏拼接模式均基于公开协议与 **360 项**全隔离单元测试实现，尚未经过除 HDX 1080P 以外设备的实机测试，非常欢迎各路机台玩家实机体验并通过 [Issue](https://github.com/dhc316/Maimai-Win-Launcher/issues) 反馈！

### v2.0.0 深度加固与修复亮点
- **输入安全与操作事务全面加固**：为关机/重启/退出/紧急恢复增加 `450ms` 最短确认间隔与触摸-点击同区去重，杜绝单次物理操作穿透二次确认；切换页面/Tab、失焦、开菜单或进入游戏时立即清除危险确认态；3D 翻页期间锁定旧页操作；按功能键独立防抖不再误吞不同键的快速连按；本地键盘严格服从后端输入所有权。
- **游戏交接与硬件可靠性升级**：重复启动同一游戏返回幂等防重（HTTP 409）；桌面 `.lnk` 快捷方式自动解析目标以触发游戏前硬件预释放；游戏退出增加连续防抖；LED 熄灯末帧偶发写入异常不再永久锁死后续游戏启动；串口触屏重连首帧基线消抖；系统监控后台线程异常自恢复。
- **2P 双屏校准、DPI 定位与多显示器隔离**：2P 校准窗口精准落位主控半屏并实时约束边界、保存失败不关闭窗口；原生 Win32 物理坐标定位避免高 DPI 漂移且隐藏窗口更新几何绝不游戏期闪现；自动防遮挡仅管理当前机台显示器窗口，不误拉维护副屏窗口；更新器新增新版启动存活检查与崩溃自动回滚重启旧版。
- **菜单与引导体验打磨**：菜单 `A3/A6` 与 3/6 号键跨通道统一防抖、`E1` 直达硬件测试、`A2` 补齐下滑对称、打开菜单立即订阅事件并同步最新表单；重看新手引导默认保护已有主页软件不被清空。

## v1.5.0 新特性

- **主页环形翻页 → 快捷指令环（中心游戏库不动）**：在主页按 **6 号键 / 3 号键**（或轻触左右蓝箭头 / 内屏 `A6·A3`），外围软件环以 **3D 卡片翻转动画**切换至 8 项环形快捷指令（`B1~B8`：**退出本软件**、**窗口归位**、**显示桌面**、**静音切换**、**紧急恢复**、**锁定屏幕**、**重启电脑**、**关闭电脑**），中心八边形游戏库始终稳稳居中不动；危险操作带二次点击 / 1 号键确认防误触，从此退出本软件不再需要 `Alt + F4`。
- **修复菜单页外键翻页触发两次 & 新增紧凑翻页箭头**：后端新增跨源（键盘 + WinMM/HID 150ms）与微动消抖（60ms）去重（硬件测试模式保持原始全量信号），菜单页前端同步防抖并在左右边缘加入不挤占空间的紧凑型青蓝翻页箭头（对应 6/3 号键与 `A6/A3` 触控区）。
- **新手教程升级 + 可跳过实操引导**：首次使用向导新增快捷指令翻页说明，完成后可选择进入 **4 步交互式实操引导**（手把手体验主页翻页、快捷指令与进出游戏库，每步随时可点「跳过引导」），也可在「菜单 → 系统设置 → 功能实操引导」随时重温。

## v1.4.0 新特性

- **1080P / 2K / 4K 单屏与 2P 双竖屏拼接预设（双屏方案 A）**：在「系统设置 → 分辨率与单/双屏预设」中内置 **7 档预设**（`自动识别`、`1080P / 2K / 4K 单屏`、`1080P / 2K / 4K 2P 双屏拼接`如 `2160×1920` / `2880×2560` / `4320×3840`），彻底修复双竖屏下画面被居中劈成两半的问题。支持一键切换 **1P 左半屏 / 2P 右半屏为主控**，主控半屏运行完整圆屏桌面与上屏任务栏，副半屏自动渲染 PRiSM PLUS 伴随监控屏与大时钟，且支持将调试窗口一键移至 **2P 圆屏 / 2P 上屏** 不被误判遮挡。
- **上屏 12:5 实时硬件监控**：基于纯原生 Win32 API（零第三方依赖），在上屏信息卡片与 2P 副屏仪表盘实时展示 **CPU 占用、内存使用量、网络状态（LAN / WLAN / 离线）与运行时长**。

## v1.3.0 新特性

- **专属图标**：单文件 Windows 版打包时嵌入 `frontend/assets/app_icon.ico`。
- **34 区触屏 + 8 外键实时诊断**：打开面板的「硬件测试」页，点击「进入测试模式」查看输入来源、按键及触区状态。测试期间机台输入不会切页或关闭面板；离开测试页、关闭面板、启动游戏或进入游玩模式时退出测试。
- **外圈 8 键 RGB 联动**：支持 PRiSM 引导色、彩虹流光和熄灯，按键白光反馈持续 180 ms。复用 Maimoller HID、NPro WinUSB 输入句柄；独立串口灯板默认不占端口，需要时选择与触屏不同的串口（如 `COM4`，默认 115200 bps）。[BD15070_4 数据包参考](https://github.com/Sucareto/Mai2Touch/blob/master/Mai2LED/README.md)。
- **一键检查更新**：从设置页检查 [GitHub Releases](https://github.com/dhc316/Maimai-Win-Launcher/releases/latest)。源码版仅检查；打包版需有同名资产 `Maimai-Win-Launcher.exe`（≤ 200 MiB）及发布说明中的 64 位 SHA256。确认后下载并校验，通过才替换重启。若需回退，退出启动器后用同目录的 `.exe.<随机标识>.bak` 备份恢复原文件。

![硬件测试页：34 区触屏与 8 个外键](docs/images/hardware_test.png)

## 核心卖点与功能亮点

### 1. 彻底告别键鼠：全系内屏触控 + 8 外键 + 原生 USB HID / WinUSB 全接管
- **标准舞萌 34 区串口内屏**：默认读取 `COM3`（9600 bps，支持面板内扫描并热切换端口），自动完成握手、5-bit 抗噪帧校验、断流重连与视觉波纹反馈。
- **全面覆盖 AquaMai 生态主流内屏与手台协议（纯 Win32 原生驱动，零第三方依赖）**：
  - **SEGA IO4**（USB HID `0x0CA3:0x0021`）：完整 1~8 号低电平外键 + Select，支持 1P / 2P 切换。
  - **Maimoller IO V2 / `mmlio`**（USB HID `0x0E8F:0x1224`）：一体化 **8 外键 + 34 区 HID 内屏触控**，无需串口。
  - **ADX / NDX HID**（`0x2E3C/0x2E4C`）与 **NPro DX HID / WinUSB**（`0x2E3C:0x5751/5752` & WinUSB GAME 管道）：一体化 **8 外键 + 34 区内屏触控**。
  - **PDX 独占电容内屏（新版 + AT32 旧版）**（WinUSB `0x3356:0x3003`）与 **FLTouch 独占电容内屏（飞龙等）**（WinUSB `0x227D:0x0103`，自动识别 Eraser / Compact 布局）：内置 1440×1440 34 区多边形坐标映射与多指追踪。
  > 实机说明：**目前仅在 HDX 手台完成实机测试**；SEGA IO4 / Maimoller (`mmlio`) / ADX / NPro / PDX / FLTouch 均基于公开硬件协议实现并已通过完整模拟协议单元测试，非常欢迎持有对应硬件的玩家实机试用并通过 [Issue](https://github.com/dhc316/Maimai-Win-Launcher/issues) 反馈！
- **8 个实体外键与内圈 `A1~A8` 触控区完全同步**：无论是拍外圈实体键，还是直接摸对应位置的内圈屏幕，都能完成导航、确认、返回、打开/关闭软件与系统菜单操作。
- **游戏前按顺序交接硬件**：从游戏库、主页软件或快捷方式启动已登记游戏时，先停灯效、熄灯并关闭独立灯板串口，再依次释放触摸串口、HID、WinUSB。任何一路未确认释放都会取消启动。进入游玩模式和紧急恢复也按此顺序释放。
- **底层低级键盘钩子防误打字**：拦截 `q w e d c x z a` 防止在记事本/终端里误输入字母；检测到你在打字其他常规字符时自动避让 5 秒，进入游戏或打开面板时自动让出控制权。

### 2. 1:1 还原舞萌传感器排布的渐进式圆屏桌面
- **严格贴合 34 区传感器几何形状**：中心八边形 `C1·C2` 固定为**游戏库入口**，常用软件按 **第 1 圈 `B1~B8` → 第 2 圈四角 `E2/E4/E6/E8` → 第 3 圈四边菱形 `E1/E3/E5/E7`** 逐圈对称展开，轻触不串区、观感整齐统一。
- **自适应 9:16 竖屏分辨率**：以 `1080×1920` 为逻辑基准等比缩放，完整兼容 1080P、2K、4K 竖屏与开发调试横屏预览。
- **支持自由配置游戏与工具软件**：游戏库不限 `Sinmai.exe`，支持任意 `.exe / .bat / .cmd / .lnk`；支持一键扫描导入 Windows 真实桌面快捷方式、自动提取原生图标、管理员权限提权启动，以及自定义壁纸、封面与中心 Logo（内置 4 款舞萌风格 SVG Logo）。

<div align="center">
<table>
  <tr>
    <td align="center" width="33%">
      <img src="docs/images/home_ring3.png" alt="满载16款软件三圈对称排布" width="100%" /><br/>
      <b>三圈渐进展开（最多 16 个软件）</b>
    </td>
    <td align="center" width="33%">
      <img src="docs/images/onboarding.png" alt="首次启动手台交互引导" width="100%" /><br/>
      <b>首次启动 4 步全手台引导向导</b>
    </td>
    <td align="center" width="33%">
      <img src="docs/images/panel_v2.png" alt="触屏友好的系统设置菜单面板（含紧凑翻页箭头）" width="100%" /><br/>
      <b>触屏适配菜单（紧凑翻页箭头/滑动切页）</b>
    </td>
  </tr>
</table>
</div>

### 3. 自动窗口缩放完整展示 + 防遮挡守护 + 上屏 12:5 现代任务栏
- **自动把任意窗口缩放到完整可见的合适大小**：后台守护实时监测打开的普通软件窗口（如资源管理器、终端、记事本、调试工具等），一旦检测到窗口尺寸过大或任意一角伸出圆形可视区域被机台框挡住，**会自动把窗口等比缩小并平移归位到圆屏内接安全矩形内完整展示**，再也不会出现标题栏关闭按钮或内容被圆框切掉的尴尬（支持进程白名单与一键手动归位）。
- **系统工作区锁定（最大化也严丝合缝）**：同步将 Windows 系统工作区（`SPI_SETWORKAREA`）锁定在圆屏内接安全矩形内，任何软件点击最大化也会严丝合缝贴合可视圆屏，并支持在 **4:3 / 方屏 / 16:9 宽屏 / 上屏 12:5** 之间一键切换。
- **上屏顶部常驻任务栏**：自动接管被机台挡住的 Windows 底部任务栏，集中提供「系统菜单」「显示桌面」「实时窗口切换（单键移上屏/移圆屏/关闭）」「圆屏比例快切」「一键归位」「音量调节」「游戏/调试模式切换」。
- **异常退出无损恢复**：所有工作区与原生任务栏改动均落盘原子恢复日志，程序正常退出、进入游玩模式、按下紧急恢复快捷键（`Ctrl + Alt + K`）或异常重启后均可自动还原原版桌面。

<div align="center">
  <img src="docs/images/top_taskbar.png" alt="上屏顶部12:5现代扁平任务栏" width="100%" /><br/>
  <sub>上屏顶部常驻任务栏：窗口管理、比例切换、一键归位、音量与游戏模式一目了然</sub>
</div>

### 4. 开机即用：管理员任务计划自启 & 零干扰游玩联动
- **可靠提权开机自启**：单文件管理员版通过 Windows 任务计划程序创建当前用户专属登录任务（`HighestAvailable` + 不限时运行），避开传统 `HKCU\Run` 注册表在 UAC 提权程序上失效的坑。
- **游玩模式自动隐身**：检测到目标游戏进程运行后，自动隐藏启动器外壳与上屏任务栏、归还完整全屏工作区与触摸串口；游戏关闭后自动平滑切回圆屏桌面。

---

## 触屏与外键操作一览

> 外圈 **1～8 号键**按顺时针从右上（约 12:45）起排布，与内圈 **`A1~A8`** 触摸分区动作一一对应：

| 物理外键 | 对应内圈触屏 | 主页功能 | 选游戏页功能 | 系统菜单面板功能 |
| :---: | :---: | --- | --- | --- |
| **1 号键** | `A1` | 打开当前选中的软件 | — | — |
| **8 号键** | `A8` | 关闭当前软件 / 前台窗口 | — | 关闭菜单 |
| **6 号键 / 3 号键** | `A6` / `A3` | 主页翻页（桌面软件 ↔ 快捷指令环） | 左 / 右切换游戏卡片 | 上一个 / 下一个设置页签 |
| **7 号键 / 2 号键** | `A7` / `A2` | 左 / 右切换选中软件或指令槽位 | — | 面板上滑 / 下滑 |
| **5 号键** | `A5` | 打开系统设置菜单 | 返回主页 | 关闭菜单 |
| **4 号键** | `A4` | 进入选游戏页面 | 确认并启动当前游戏 | — |
| **中心触控** | `C1` / `C2` | 轻触直达游戏库 | 左右滑动切换游戏 | — |
| **菜单快捷触控** | `D2` / `E2` | — | — | 右上角轻触关闭菜单 |
| **软件盘触控** | `B1~B8` / `E1~E8` | 轻触选中对应槽位软件 | `E7/B6` 左切、`E3/B3` 右切 | 顶部 `E8/B8/B1/B2` 直切四页签 |

---

## 快速开始

### 方式一：单文件免 Python 版（推荐机台直接使用）
1. 从本仓库 Releases 或自行打包获取 `Maimai-Win-Launcher.exe`（单文件绿色免安装，内置 Python 与 WebView2 桥接运行库）。
2. 将其放入机台本地目录（如 `C:\Apps\Maimai-Win-Launcher\`）直接双击运行（首次运行会请求管理员权限，以便管理置顶窗口、提权启动软件及配置任务计划自启）。
3. 跟随首次启动的 **4 步引导向导**，用 4/5 号键即可完成桌面快捷方式导入与开机自启设置。

### 方式二：从源码运行 / 自行打包

**环境要求**：Windows 10 / 11、Python 3.12+、已安装 Microsoft Edge WebView2 Runtime（Win11 默认自带）。

```powershell
# 1. 克隆仓库
git clone https://github.com/dhc316/Maimai-Win-Launcher.git
cd Maimai-Win-Launcher

# 2. 安装依赖
pip install -r requirements.txt

# 3. 启动运行（建议以管理员终端运行）
python app.py
# 或双击 start_silent.vbs 无黑框启动 / start_debug.bat 查看控制台日志

# 4. 运行自动化单元测试（全隔离 Mock，不会干扰当前桌面）
$env:MAIMAI_MOCK_WIN32_ICONS = "1"
python -m unittest discover -s tests
node --test tests/test_frontend_logic.mjs

# 5. 打包为单文件免 Python EXE
pip install pyinstaller
python -m PyInstaller --clean --noconfirm --distpath dist/Maimai-Win-Launcher Maimai-Win-Launcher.spec
```

---

## 默认全局应急快捷键

| 快捷键 | 功能 |
| --- | --- |
| `Ctrl + Alt + K` | **紧急恢复**：还原 Windows 原生任务栏、恢复完整桌面工作区并释放灯光和输入设备 |
| `Ctrl + Alt + D` | 手动切换「圆屏桌面模式 / 游玩全屏模式」 |
| `Ctrl + Alt + G` | 一键将所有打开窗口归位到当前圆屏安全区 |
| `Ctrl + Alt + T` | 将当前活动窗口移动到上屏 12:5 区域 |
| `Ctrl + Alt + C` | 将当前活动窗口适配到下屏正圆安全区 |
| `Ctrl + Alt + H` | 显示 / 隐藏上屏任务栏 |

---

## 项目结构

```text
Maimai-Win-Launcher/
├── app.py                  # 主入口：单实例锁、本地回环服务、多窗口 WebView2 调度与标定层
├── backend/
│   ├── window_guard.py     # 核心守护：工作区锁定、窗口防遮挡、游玩模式联动、串口交接编排
│   ├── touch_serial.py     # 标准舞萌 34 区串口触屏协议解析、抗噪与安全释放
│   ├── hid_input.py        # 原生 Win32 USB HID 输入（SEGA IO4 / Maimoller mmlio / ADX / NPro）与安全释放
│   ├── winusb_input.py     # 原生 WinUSB 独占输入（NPro WinUSB / PDX / FLTouch）与安全释放
│   ├── led_output.py       # 8 键 RGB 灯效、协议编码与灯板交接
│   ├── updater.py          # 版本比较、GitHub Releases 检查、下载校验与替换重启
│   ├── touch_mapper.py     # 1440×1440 电容坐标 34 区多边形映射与多指追踪器
│   ├── cabinet_keys.py     # WH_KEYBOARD_LL 低级键盘钩子吞键、防误打字避让与配对状态机
│   ├── cabinet_io.py       # 机台摇杆 / IO 按键轮询支持
│   ├── win32_ops.py        # Win32 窗口控制、任务栏显隐、桌面快捷方式扫描与安全启动
│   ├── autostart.py        # 管理员任务计划程序（打包版）/ 注册表（源码版）开机自启
│   ├── geometry.py     # 1080P/2K/4K 单屏与 2P 双竖屏拼接预设、圆屏内接安全区与上屏 12:5 几何计算
│   ├── sys_monitor.py  # 纯原生 Win32 实时系统监控（CPU、内存、网络状态、运行时长）
│   ├── icon_extract.py     # 原生 Windows .exe / .lnk / .ico 图标提取
│   ├── config.py           # 原子配置读写与字段校验
│   └── server.py           # Loopback FastAPI + 有界 WebSocket 事件总线与图片安全校验
├── frontend/
│   ├── desktop.html / .js  # 圆屏 + 上屏主桌面、2P 副屏监控伴随屏、PRiSM 动态背景、选游戏 3D 轮播与新手引导
│   ├── panel.html / .js    # 触屏/外键友好型系统菜单、软件游戏管理、外观与硬件设置面板
│   ├── taskbar.html / .js  # 上屏 12:5 顶部任务栏
│   └── assets/logos/       # 内置舞萌风格矢量 Logo
├── .github/
│   ├── workflows/          # GitHub Actions 自动 CI 测试（Python + Node）与 Tag 自动打包发布
│   └── ISSUE_TEMPLATE/     # Bug 反馈与社区手台实机兼容打卡模板
├── tests/                  # 360 项后端隔离测试 + Node 前端状态机回归测试（test_frontend_logic.mjs）
├── docs/images/            # README 展示截图
└── Maimai-Win-Launcher.spec # PyInstaller 单文件管理员版打包配置
```

---

## 反馈与支持

- **手台兼容说明**：本启动器基于标准舞萌 34 区串口触控协议与 8 外键键盘映射，理论上大概率兼容大多数主流舞萌手台，但**目前仅在 HDX 手台完成实机验证**。
- 如果你在其他手台或系统环境下遇到 Bug、按键/触屏兼容问题，或者有想要的新功能，**非常欢迎提交 [Issue](https://github.com/dhc316/Maimai-Win-Launcher/issues) 或 PR**！
- 如果这个项目让你的舞萌手台体验更顺手，**欢迎顺手点一个 Star ⭐ 支持一下！**

---

## 致谢（Acknowledgements）

- 本项目的 **maimai DX PRiSM PLUS 动态星空/云朵/流星/彩虹背景**（`frontend/prism_bg.css` 与 `frontend/assets/maiDecorationBg/`）来自开源项目：
  **[Mari-2233/maimaiDX-Prism-Plus-Background](https://github.com/Mari-2233/maimaiDX-Prism-Plus-Background)**（MIT License，`Copyright (c) 2025 Mari2233`，原始协议文件完整保留于 [`frontend/assets/maiDecorationBg/LICENSE`](frontend/assets/maiDecorationBg/LICENSE)），感谢原作者的精彩实现与开源分享！
- 本项目的 **SEGA IO4 / Maimoller (`mmlio`) / ADX / NPro / PDX / FLTouch 硬件协议与 34 区多边形坐标映射** 参考了 **[MuNET-OSS/AquaMai](https://github.com/MuNET-OSS/AquaMai)**（Apache License 2.0）、**[AdemJensen/ALLS-Bootstrapper](https://github.com/AdemJensen/ALLS-Bootstrapper)**、**segatools** 与 **Mai2-WebTest** 的公开协议与几何规范，完整声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，特此致谢！

---

## 开源协议（License）

本项目采用国际标准 **[CC BY-NC-SA 4.0（署名-非商业性使用-相同方式共享 4.0 国际许可协议）](LICENSE)**：

- **必须署名（BY）**：任何个人或项目在使用、借鉴、修改或分发本项目代码与资源时，**必须显著注明原作者（`dhc316`）与原仓库出处链接（`https://github.com/dhc316/Maimai-Win-Launcher`）**；
- **禁止商业用途（NC）**：**严禁未经书面授权用于任何商业用途**（包括但不限于倒卖、捆绑商业手台/整机或付费软件销售、商业机厅营利性部署等）；
- **相同方式共享（SA）**：基于本项目进行修改或二次创作并对外发布时，必须继续遵循相同的 **CC BY-NC-SA 4.0** 协议开源。
- 第三方背景组件遵循其原有 MIT 许可，完整版权声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

> 本项目为爱好者自制的开源桌面启动器工具，与 SEGA 及 maimai 官方无任何从属关系，也不包含、不提供任何受版权保护的游戏本体或资源文件。
