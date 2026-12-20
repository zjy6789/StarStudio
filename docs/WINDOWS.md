# Star Studio 1.0.0 · Windows x64

## 安装与升级

在 Windows 10 或 11 x64 上安装 Adobe Creative Cloud 桌面端，至少启动一次 Photoshop 25.0 或更高版本。Star Studio 随包提供处理组件，无需另装 Python。安装包未签名，请在 [发布页](https://github.com/zjy6789/StarStudio/releases/tag/v1.0.0) 核对 SHA-256。

1. 保存工作并退出 Photoshop。若已使用旧版，等待后台空闲退出，约两分钟。正式版会升级原「Star Studio」入口，保留独立的「Star Studio 试用版」。
2. 双击 `StarStudio-1.0.0-Windows-x64-Setup.exe`。安装到 `%LOCALAPPDATA%\StarStudio\1.0.0`。如使用 ZIP，只需完整解压到固定、可写的新目录，运行 `安装面板.cmd` 并核对后输入 Y。两种安装方式选一种。仅使用命令行可跳过面板安装。
3. 在 Photoshop 的「增效工具 → Star Studio」中打开面板。如果 Adobe 提示启动 `StarStudioLauncher.exe`，请确认它来自刚才的安装目录。等顶栏显示 **面板与后台 1.0.0**。后台按需启动，使用本机端口 8765，空闲后退出。

请保留安装目录。生成的 `StarStudio.ccx` 和 `plugin\bridge.json` 包含本机连接信息，请勿分享。使用试用版时设置的外部引擎可能需要在正式版重新选择。卸载时在 Creative Cloud 管理插件中找到「Star Studio」。确认不再需要命令行、配置或其他文件后，再处理对应版本目录。

## 第一次修图

- **堆栈**。选文件或文件夹，可选暗场、平场和偏置场。默认取中间一帧作参考。需要交给 Siril 时可同时输出线性 FITS。地景可单独堆栈。
- **星点分离**。自行下载 [StarNet CLI](https://www.starnetastro.com/download/)，按官方说明解压和确认许可，在「星点提取模型」选可执行文件。经 Camera Raw 打开的照片通常选「已显影照片」。保留原图，得到 `_starless` 和 `_starmask`。
- **星点加工**。选星点和可选背景，确认灰底线性光或黑底滤色，点「开始预览」。可从缩星 0.35、亮星筛选 0.78、原星色 1 开始。在 Photoshop 画布勾选「查看原合成」作比较。密集星区第一次识别需要时间，请等全分辨率就绪再判断。可在高级参数中让辉光单独成层。
- **云气增强**。选合成组内可见的无星像素层，按内容选择银河、发射星云或气辉。Siril 的未压缩 RGB 16 位无星 TIFF 可作参考，配准不可靠时请检查裁切和方向。绿色气辉优先用保留原色的中性底图，先检查左右低空和山脊。在源文档中选中地景并勾选「保护源照片的选区」，应用后可在增强组调整不透明度或添加蒙版。

切换工程时先确认来源。预览文档只用于比较，手动修改应另行保留。结果写回源图后可撤销，工程请自行保存。建议先在副本上操作。

## 面板安装排查

在安装或解压目录打开 PowerShell，运行 `.\starstudio.cmd doctor --photoshop --json`。`hostCheck` 为 `meetsMinimum` 表示 Adobe 识别了符合版本要求的 Photoshop，`panelMatch` 为 `same` 表示已安装面板文件与本目录一致。命令行无法确认 Photoshop 内已加载的版本，仍需核对面板顶栏。

- 如果 Adobe 报没有兼容应用，请先核对 Creative Cloud 和 Photoshop 版本，正常退出 Photoshop 后再运行安装器。ZIP 用户可用 `安装面板.cmd` 调用 Adobe UPIA。`准备面板.cmd` 只生成本机 CCX。
- 如果仍显示旧版本，保存工作，退出 Photoshop，待旧后台退出后重新打开。不要让同版面板指向不同目录。遇到安装错误，可检查安装目录下的 `artifacts\install.log`。
- 命令行先运行 `.\starstudio.cmd info --parameters --json`。具体用法见同目录 `AGENT_GUIDE.md`、`CLI_REFERENCE.md` 和 `WORKFLOW_SCHEMA.md`。
