# Star Studio 试用版 · Windows x64

## 在 Photoshop 中试用

1. 将整个 ZIP 解压到固定、可写的新文件夹。请保留文件夹，面板需要从这里启动配套后台。
2. 双击 `准备面板.cmd`，生成此目录专用的 `StarStudio-Candidate.ccx`。此步不会安装、更新或移除任何 Photoshop 插件。
3. 如需试用，自己双击生成的 CCX，在 Adobe 安装界面确认名称为 **Star Studio 试用版**。进入 Photoshop 25 或更高版本的「增效工具 → Star Studio 试用版」。首次打开可能需要允许启动此目录中的 StarStudioLauncher.exe。
4. 在照片副本中进入「星点加工」，选择分离出的星点图层，可选无星背景。外来黑底滤色星点可在高级混合与分离关系中确认。勾选「自然缩星」「亮星辉光」即可联合调整。两个快捷预设会分别重置其他效果。
5. 右移筛选滑块让更少的亮星发光。勾选「查看筛选结果」可单看这些星，取消勾选恢复合成并允许应用。辉光色彩从 0 纯白，经 1 原星色，到 2 浓郁星色。高级参数可切回手动亮度筛选。若画面在计算中，等状态显示全分辨率更新后再判断。
6. 结果显示在独立的 Photoshop 预览标签。用「查看原星点」或「查看原合成」比较，执行后在原工程生成加工结果。输入图层仍保留，避免重复叠星。可在原工程中一次撤销。不会自动保存工程。

若要单独调节光晕，勾选「亮星辉光 → 高级参数 → 辉光单独成层」。仅支持常规 RGB 混合设置下完全不透明的 16 位黑底滤色星点。应用后可调节组内 `_glow` 图层的不透明度，关闭它即可保留加工后的星点。默认输出合成星点层，避免两次 16 位取整带来的微小误差。

如需星点分离，请在「星点提取模型」中选择自己安装的 [StarNet CLI](https://www.starnetastro.com/download/)。拉长星点修整依赖本机 Siril。仅缩星与辉光无需这两个引擎。

本版使用独立 ID、配置、后台互斥锁和本机端口 18765，不改日用版，不设开机自启。若换目录，重新准备并安装试用面板。勿分享生成的 CCX 和 bridge.json。删除时只卸载「Star Studio 试用版」，等待后台退出后再移除试用文件夹。

## 不打开 Photoshop

在解压目录打开 PowerShell。使用带 RGB ICC、未压缩、无透明度的 16 位黑底星点 TIFF。只需星点层，不能直接输入含天空的照片。输出目录必须还不存在。

```powershell
.\starstudio.cmd info --parameters --json
.\starstudio.cmd doctor --json
.\starstudio.cmd process ".\星点.tif" --encoding black --strength 0.35 --glow 1 --selection 0.78 --glow-radius 12 --glow-color 1.2 --output ".\加工结果" --json
```

结果为 `stars.tif` 和 `report.json`。可加 `--dry-run` 只检查。仅缩星时省略所有辉光参数，仅辉光时指定 `--strength 0`。新图沿用原尺寸、RGB16 和 ICC，不会写回原文件。

## 验证边界

试用包未经 Adobe 签名。后台、离线 TIFF 与模拟面板的测试不代表真实 Photoshop 的安装、手势、颜色显示、撤销均已通过。请使用副本试用，保留原件。
