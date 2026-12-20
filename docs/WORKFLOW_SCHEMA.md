# Star Studio 离线工作流 v1

用于比较同一张照片分离后的无星底图、星点与不同处理强度。全程本地运行。需要先分离并导出一对已对齐 TIFF。这个版本不含 PSD 自动操作。

将随包附带的 `examples/workflows/sky-stars.json` 复制到素材文件夹，改为实际的文件名。在解压根目录运行以下命令。每次输出到新目录。

```powershell
.\starstudio.cmd run "D:\照片\sky-stars.json" --output "D:\照片\第一轮" --json --dry-run
.\starstudio.cmd run "D:\照片\sky-stars.json" --output "D:\照片\第一轮" --json --progress
.\starstudio.cmd run "D:\照片\sky-stars.json" --output "D:\照片\第二轮" --reuse "D:\照片\第一轮" --json
```

## 输入约定

- UTF-8 JSON。version 固定为 1。sky 和 stars 分别是同尺寸、同 ICC、正向单页未压缩的 RGB16 无星底图和星点图。路径以 JSON 所在目录为基准。无配置文件时，确认两图使用相同颜色空间后方可加 `"allowUntagged": true`。不会自动检查两张图的构图与像素对齐。
- encoding 必须指定。black 对应黑底滤色，gray 对应以中灰储存正负差值的线性光层。选错会导致严重明暗偏差。
- 可选 crop 为 [左, 上, 宽, 高]，单位为原图像素，零起点。只影响对照图。默认取中央最多 512×512。
- variants 由 1 至 12 个对象组成。每组可含 stars 和 sky 两个独立分支，至少指定其一。省略的分支直接用原始输入。各组均从原始输入开始，互不叠加。拒绝未知字段和重复键。
- stars 沿用 process 的数值与单位，见 [命令参考](CLI_REFERENCE.md)。可用 strength、dim、bright、radius、threshold、protect。提供 glow 才开启辉光，此时可用 selection、glowRadius、glowColor 和布尔值 splitGlow。只做辉光需明确设置 strength 为 0。
- sky 用 mode 选 milkyway（默认）、nebula、airglow-green、airglow-red，用 strength 设置强度（0 到 1）。每种都可以加 source 指定 Siril 无星参考图，例如 `{"mode":"nebula","source":"starless_result.tif","alignedOnly":false,"strength":0.35,"layers":true}`。省略 source 时直接处理原无星底图。旧 siril 模式等同于带参考图的银河，仍须指定 source。实际执行时检查配准，失败会停止整个任务。
- sky 可再加 `"protectMask":"地景保护.tif"` 和 `"layers":true`。保护蒙版以原底图坐标为准，白色保护，黑色允许增强。支持同尺寸的 8/16 位或 0 到 1 的 32 位浮点灰度 TIFF。改动蒙版后，只重算依赖它的分支。layers 会另存全强度的线性光灰底层，合成图仍按 strength 计算。

## 输出和恢复

1. 先检查退出码和 ok，失败时查看 step、error。dry-run 会读取输入、计算文件摘要和估算空间，不创建结果。estimatedPixelBytes 只计主要像素，需另留临时文件余量。
2. comparison.tif 从左至右为原始两层的合成及每个候选的同一原像素区域。v01.tif 等为全幅 RGB16。灰底合成超出显示范围的通道数见 clippedChannels，同时以 v01-range.tif 等保留裁切前的浮点数值。数值沿用输入 RGB 工作空间，不代表线性 RAW 辐射数据。不同软件的 32 位显示可能不同。
3. report.json 中 variants 提供每组的相对路径。sky、stars、glow 为 null 时没有另存该层。每个计算分支有自己的报告，除带参考图的银河外，云气分支还会输出 weights.tif。亮色代表算法作用区域，须人工检查地景、灯光及背景噪声。
4. workflow.json 可在原位置重复运行。重复分支只计算一次。--reuse 只应指定自己生成的可信结果目录。版本、输入内容、参数和对应算法摘要匹配，且文件摘要通过检查时才复制。修改某一分支后，其他匹配分支仍可复用。用 cache 的 computed 和 reused 核对。原始输入仍须可读。
5. 选定方案后使用分支中的独立文件继续编辑。不要把已合成的 v01.tif 再与原星点叠加。换参数时改 JSON 并换输出目录。Ctrl+C 可取消，进度只报告分支与合成完成数。
