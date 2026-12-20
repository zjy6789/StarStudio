# Star Studio · macOS 源码预览版

**适合想在 Mac 上先用命令行处理照片，或协助验证 Photoshop 面板的用户。** 已发布的 Mac 源码预览版基于 0.31.38。Windows 1.0.0 使用相同的图像算法。直接从主分支构建时，面板版本跟随源码清单，Mac 仍按预览版验证。下载内容为源码，首次准备需联网下载 Python 依赖。未包含已公证的 Mac 安装器、StarNet 模型或 Photoshop。

## 准备

1. 使用 macOS 15、Apple 芯片或 Intel x86_64，以及 [Python 3.12](https://www.python.org/downloads/macos/)。建议 Apple 芯片使用原生终端。可先用 `uname -m` 和 `python3.12 --version` 核对。已知 Intel 版使用 rawpy 0.25.1，Apple 芯片使用 0.27.1，RAW 相机兼容范围可能不同。
2. 将整包解压到个人账户下固定、可写的本机目录。只使用从 [项目发布页](https://github.com/zjy6789/StarStudio/releases) 获取并核对过的源码。若目录内已有其他版本，请改用新目录。
3. 在终端输入 `cd ` 后将解压文件夹拖入终端并回车，再执行以下命令。不要使用 sudo。

```sh
/bin/sh setup-macos.sh
./dist/macos/starstudio doctor --json
./dist/macos/starstudio info --parameters --json
```

脚本创建本目录专用的 `.venv`，安装依赖、检查环境，在 `dist/macos/` 生成命令行入口、启动器和本机 CCX。不会启动或安装 Photoshop、写入登录项或更改系统 Python。生成后请保留整个目录，移动目录时请从原 ZIP 重新准备。不要分享本机 CCX、`bridge.json` 或整个已配置的目录。

## 处理已有 TIFF

离线 CLI 无需启动 Photoshop。输入为已显影的正向、未压缩、带 ICC 的 RGB 16 位 TIFF。下面的 `stars.tif` 是黑底星点图。灰底线性光请将 `--encoding black` 改为 `--encoding gray`。将示例路径替换为自己的文件。目标目录必须是新名称，且上级目录已存在。

```sh
./dist/macos/starstudio inspect "./stars.tif" --json
./dist/macos/starstudio process "./stars.tif" --encoding black --strength 0.35 --glow 1 --selection 0.78 --glow-color 1 --split-glow --output "./星点结果" --json
./dist/macos/starstudio enhance "./starless.tif" --mode nebula --layers --output "./红云结果" --dry-run --json
```

通过预检后去掉 `--dry-run` 即可执行。银河、红云与气辉均可加 `--source "./Siril无星.tif"`。气辉优先从保留原色、尚未去绿的底图提取。更多命令见压缩包中的 `docs/CLI_REFERENCE.md` 和 `docs/WORKFLOW_SCHEMA.md`。文中 Windows 入口 `.\starstudio.cmd` 换成 `./dist/macos/starstudio`。Windows 专用的 UPIA 检查、PowerShell / COM 工程适配器不在验证范围内。

## Photoshop 面板试验

Photoshop 25.0 或以上与 Creative Cloud 桌面版需自行准备。**未完成 Mac 版 Photoshop 的安装、外部启动授权、画布预览、写回、颜色管理和撤销测试。** 正式工程请保留原件，仅使用测试副本。

1. 双击 `dist/macos/StarStudio-Mac.ccx`，按 Adobe 提示决定是否安装。若 Photoshop 或系统阻止，请停在该步骤，保留错误信息，可继续用 CLI。请勿关闭系统防护。
2. 打开「增效工具 → Star Studio Mac Preview」。正常情况下，Adobe 会在需要启动本机 `StarStudioBridge.app` 时请求确认。它只监听 `127.0.0.1:18767`，需要本机令牌，约 90 秒无活动后自动退出。
3. 若启动器未自动运行，可在已配置目录执行 `open -g "./dist/macos/StarStudioBridge.app"` 后重新打开面板。排查可查看 `dist/macos/bridge.log`。核对顶栏显示「面板与后台 0.31.38」。面板身份、配置与 Windows 版分开。
4. 在照片副本中确认星点层和背景，点击「开始预览」，在 Photoshop 预览文档调节。等全分辨率结果完成后应用，核对原层、色彩和撤销后再保存。

星点分离需自行安装 [StarNet 官方 Mac CLI](https://starnetastro.com/cli-tools/)，保留模型、lib 目录和许可文件。支持尝试查找 `/usr/local/bin/starnet2` 和完整 ZIP 中的 `starnet2`。首次按提示确认对应许可。未实测 Mac 上的第三方引擎推理、Core ML 或 Siril 进程调用。已有星点和背景图层可以跳过此步骤。

## 清除试用环境

如安装过面板，先从 Creative Cloud 卸载 Star Studio Mac Preview。等任务完成，关闭面板并等后台退出。先将自己的输出移到安全位置，再删除本次解压目录。项目不会自动删除原照片。
