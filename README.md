# Star Studio

<img src="plugin/icon@2x.png" width="72" alt="Star Studio 图标">

在 Photoshop 原生画布上处理星野照片。从多帧 RAW 堆栈到星点加工，再到银河、发射星云和气辉增强，每一步都可以单独使用。照片在本机处理，也可以通过命令行和 Agent 批量生成候选结果。

**[下载 Windows x64 版 0.31.38](https://github.com/zjy6789/StarStudio/releases/download/v0.31.38-beta.1/StarStudio-0.31.38-RC52-Windows-x64.zip)** · [可选的 Agent 技能](https://github.com/zjy6789/StarStudio/releases/download/v0.31.38-beta.1/StarStudio-Agent-Skill-dd2f11c.zip) · [发布说明与 SHA-256](https://github.com/zjy6789/StarStudio/releases/tag/v0.31.38-beta.1) · [报告问题](https://github.com/zjy6789/StarStudio/issues)

**[下载 macOS 源码预览版](https://github.com/zjy6789/StarStudio/releases/download/v0.31.38-macos-preview.1/StarStudio-0.31.38-macOS-source-preview.1.zip)** · [Mac 准备步骤](docs/MACOS.md) · [Mac 发布说明与 SHA-256](https://github.com/zjy6789/StarStudio/releases/tag/v0.31.38-macos-preview.1)

Mac 需 Python 3.12。在解压目录中运行 `/bin/sh setup-macos.sh`。Apple 芯片和 Intel 均已在 [macOS 15 验证](https://github.com/zjy6789/StarStudio/actions/runs/50620548438) 离线处理、本机后台、启动器和 CCX 生成。**Mac 版 Photoshop 安装与画布交互仍待实机验证**，请用副本试验。当前没有经过 Apple 签名和公证的独立安装程序。

## 在 Windows 版 Photoshop 中开始

本次 Beta 保留 RC52 的独立面板和后台。适用于 Windows 10 / 11 x64、Photoshop 2024（25.0）或更高版本。安装面板需要 Adobe Creative Cloud 桌面应用，请先启动过一次 Photoshop。无需自行安装 Python。大批量 RAW 建议 32 GB 内存并预留 SSD 缓存空间。

1. 升级试用版时，先完成工作，关闭旧试用面板，等约两分钟让后台退出。试用版共用本机端口 18765，可与旧日用版分开使用。
2. 下载上方 **Windows x64 ZIP**，整个解压到固定、可写的新文件夹。请一直保留这个目录，面板从这里启动后台。GitHub 自动附带的 Source code 不含运行环境。
3. 双击 `安装试用面板.cmd`，核对版本与路径后输入 `Y` 确认。只生成本机 CCX 可用 `准备面板.cmd`。连接信息在本机生成，请勿分享生成的 CCX 或 `bridge.json`。
4. 在 **增效工具 → Star Studio 试用版** 打开面板。首次启动按 Adobe 提示确认本机启动器。顶栏应显示 **面板与后台 0.31.38**。如果还是旧版，先保存工作再正常重启 Photoshop。

后台随面板按需启动，空闲后退出。请先在照片副本上试用，确认结果后自行保存工程。详见 [试用、排障与命令行说明](docs/CANDIDATE.md)。

## 一张星野照片的处理顺序

| 想做什么 | 建议操作 |
| --- | --- |
| 对齐天空、降低噪声 | 选择文件或文件夹，以中间帧为基准。可选暗场、平场、偏置场和地景单独堆栈。保留线性 DNG、TIFF 或 FITS 母版，在副本上用 Camera Raw 显影。 |
| 分开处理星点与背景 | 先配置下方 StarNet，选择已显影图层并点「执行星点分离」。保留源图层，得到 `_starless` 和 `_starmask`。 |
| 缩星与亮星辉光 | 确认星点层与可选背景，点击「开始预览」。从缩星 0.35、亮星筛选 0.78、原星色 1 起步。勾选原合成进行比较，等全分辨率结果就绪后再应用。 |
| 加强银河和红云 | 在「云气增强」先选内容。可用当前底图，也可加 Siril 无星 TIFF 作为细节参考。检查配准、作用范围和地景保护，输出可调不透明度的分层组。 |
| 保留弱气辉 | 优先选没有去绿或强力提取背景的中性显影。检查低空两侧信号和地景边缘。先用较低强度试调，避免放大光污染。 |

[堆栈格式与进阶工具](docs/ADVANCED.md) · [校准场](docs/CALIBRATION.md) · [分离彩色残留](docs/STAR_REMOVAL_ARTIFACTS.md) · [验证边界](VALIDATION.md)

## 安装 StarNet++ 星点分离引擎

仅星点分离需要另装 StarNet。请从 [StarNet 官方 CLI 页面](https://starnetastro.com/cli-tools/) 下载完整的 Windows 版本，保留模型、许可和 DLL 的相对路径。建议放在英文路径，例如 `D:\AstroTools\StarNet2`。

在「星点分离 → 星点提取模型」选择 `starnet2.exe`，阅读并接受对应许可后再执行。已适配 StarNet2 2.6.2 及 [旧版 CPU CLI](https://starnetastro.com/cli-tools/legacy/) 的 `starnet++.exe`。模型和引擎均未随包分发。可选的彗差修整依赖 [Siril](https://siril.org/download/)，导入已有的 Siril TIFF 不需要启动 Siril。参见 [引擎配置](engines/README.md)。

## 用命令行或 Agent 处理

只做文件处理可以跳过面板安装。打开解压目录中的 PowerShell，先查询能力，再对自己的输入运行预检。

```powershell
.\starstudio.cmd info --parameters --json
.\starstudio.cmd doctor --json
.\starstudio.cmd enhance '.\无星.tif' --mode nebula --strength 0.35 --layers --output '.\红云候选' --dry-run --json
```

确认路径和预期输出，再去掉 `--dry-run`。输出使用新目录。已有星点和无星背景时，可从 [工作流示例](examples/workflows/sky-stars.json) 开始，灰底线性光星点请明确选择 `gray` 编码。

使用 Codex 时，可将技能 ZIP 中的 `starstudio-sky` 整个文件夹解压到 `%USERPROFILE%\.codex\skills\`，新开会话并提供素材、解压目录和期望风格。技能包含实拍处理配方、PSD 检查与 Photoshop 副本操作工具。部分辅助脚本需要单独的 Python 环境，Windows 版 CLI 可独立使用。

[Agent 指南](docs/AGENT_GUIDE.md) · [命令参考](docs/CLI_REFERENCE.md) · [工作流格式](docs/WORKFLOW_SCHEMA.md) · [技能源码与配方](skills/starstudio-sky/SKILL.md)

## 从源码运行

在 Windows x64 使用 Python 3.12、Node 22 和独立虚拟环境。构建优化版 Windows 包还需要 MSVC C++ 工具和 .NET Framework 编译器。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-test.txt -r skills/starstudio-sky/requirements.txt
.\.venv\Scripts\python.exe tools/starstudio.py info --json
.\.venv\Scripts\python.exe -m pytest -q
$tests = Get-ChildItem tests -Filter 'test_*.js' -File | ForEach-Object { $_.FullName }
node --test $tests
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt "Cython>=3,<4" setuptools
.\.venv\Scripts\python.exe -m tools.build_candidate --number 52 --optimized-sep
```

构建输出到 `dist/`，不会自动安装到 Photoshop。面板、后台与独立 CLI 共享算法。版本变更见 [更新记录](CHANGELOG.md)。

## 开源与第三方组件

项目自有代码按 [GPL-3.0-or-later](LICENSE) 发布。随包提供 [Astroalign](https://github.com/quatrope/astroalign)、[SEP](https://github.com/sep-developers/sep)、[OpenCV](https://github.com/opencv/opencv) 和 [rawpy](https://github.com/letmaik/rawpy) 等组件，许可及相关源码见 [第三方声明](THIRD_PARTY.md)、包内 `licenses/` 和 `vendor/`。StarNet 适用其独立许可。
