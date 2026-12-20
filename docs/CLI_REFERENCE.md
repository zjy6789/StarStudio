# Star Studio CLI 参考 v1

开发源码入口为 starstudio.cmd 或项目独立环境执行 tools/starstudio.py。默认结构化文本，--json 让 stdout 成为单行 UTF-8 JSON。--help 为人类可读帮助。--dry-run 检查输入、范围和输出位置，跳过像素计算和写出。--progress 在处理时向 stderr 发送进度行。检查命令本身只读，仍会访问输入或本机环境。

| 命令 | 选项与内容 |
| --- | --- |
| info | --parameters 列出面板和后台共用的星点参数定义，含默认值、最小最大值、建议步长和单位 |
| doctor [--photoshop] | 报告环境、依赖和可选引擎。加 --photoshop 时只读调用 Windows Adobe UPIA 的 /list all，返回 photoshop.hostCheck、listedVersions 和 panelMatch。仅 meetsMinimum 且 same 表示发现满足最低版本的宿主且本目录面板与安装副本一致。无法核实会附警告，不影响离线检查退出码。不安装或启动 PS |
| separate TIFF --engine EXE --output NEW_DIR | 调用用户指定的 StarNet CLI。已显影 RGB16 照片分离出背景和星点，附带可直接运行的工作流 |
| stack INPUT... --output NEW_DIR | 天空对齐堆栈。--landscape 排除固定对齐特征。--ground 可同时输出地景 |
| ground INPUT... --output NEW_DIR | 地景独立多帧堆栈，默认不配准、不重采样 |
| process TIFF --encoding black 或 gray --output NEW_DIR | RGB16 星点加工，--strength 0..1 默认 0.35，--split-glow 可拆分辉光 |
| enhance TIFF --mode MODE --output NEW_DIR | 选择 milkyway 银河（默认）、nebula 发射星云、airglow-green 绿气辉或 airglow-red 红气辉。--strength 为 0..1，默认 0.35。默认分析当前底图 |
| enhance TIFF --mode MODE --source REF.tif --output NEW_DIR | 四种内容都可加 Siril 无星参考图。默认自动配准，--aligned-only 只核对原位置。旧 --mode siril 仍要求 --source，等同于 milkyway 加参考。除使用参考图的银河外，均输出作用范围 weights.tif |
| enhance … --layers | 另存全强度 RGB16 线性光层。按 report.json 中 layers.bottomToTop 的顺序放进穿透组，组不透明度设为 layers.opacity × 100%。银河输出 structure.tif、texture.tif，其余模式输出与模式同名的 TIFF。只在原底图上叠加，enhanced.tif 已含增强效果 |
| enhance … --protect-mask MASK.tif | 保护地景、灯光等。与底图同尺寸、正向、单页单通道灰度 TIFF，建议未压缩。8/16 位整数或 0 到 1 的 32 位浮点。白色完全保护，黑色允许处理，灰色按比例保护。protection.coverage 为全图平均保护权重，0 到 1。如有 weights.tif 请检查，亮色是候选效果，和保护蒙版的含义不同 |
| run JSON --output NEW_DIR | [离线工作流 v1](WORKFLOW_SCHEMA.md)。--reuse OLD_DIR 复用已有星点或背景计算结果 |
| inspect PATH | 单个 RAW、TIFF 或一层目录，自然排序。返回文件名、几何、位深、曝光、拍摄时间、ICC 信息和不兼容项。线性 DNG 的 format 保持 RAW，另标 linearDng=true。bits 和 dtype 表示主图实际存储精度，whiteLevel 按文件标签返回，通道不同时为数组。缺失元数据为 null。目录只列支持的扩展名 |
| benchmark TIFF --encoding black | 默认中央原像素裁切。--crop X Y W H 和 --full 二选一。--second TIFF 可指定不同内容、相同几何及 ICC 的第二图 |
| compare TIFF --encoding black --output NEW_DIR | 全图依次计算 1–12 档，--strengths 数值列表默认为 0.15 0.35 0.55。--crop 只选对照区域。可加 --baseline OLD_DIR 做全图版本回归 |

参数可放在对应子命令后。单独调用 --help 或命令 --help 发现实际支持项。每个输入和路径独立传参。入口脚本不切换工作目录。

## 天空与地景堆栈

```powershell
.\starstudio.cmd stack ".\亮场" --landscape --siril --dark ".\暗场" --bias ".\偏置" --output ".\双母版" --json
.\starstudio.cmd stack ".\亮场" --landscape --ground --dark ".\暗场" --bias ".\偏置" --output ".\天空与地景" --progress --json
.\starstudio.cmd stack ".\天空组" --landscape --ground ".\地景组" --ground-mode median --format tiff32 --output ".\双层" --json
.\starstudio.cmd ground ".\地景组" --mode sigma --align-ground --ground-start 70 --output ".\地景结果" --json
```

- 传文件或目录（仅读取当前层的 RAW 和 TIFF）。每组至少两张，不要混合 RAW 和 TIFF。--reference 可指定组内基准路径，默认自然排序中间帧。--ground 不传路径时共用天空组，独立选择时按地景组中间帧。双层要求尺寸相同。
- --mode 可选 mean、median、sigma、maximum、minimum。默认 mean。--ground-mode 只控制双层的地景，支持前三项。--align-ground 只适合三脚架轻微偏移，--ground-start 为从上到下的百分比（10 到 95，默认 70）。取样区必须有足够固定地景。
- --format 可选 dng、tiff16、tiff32、fits16、fits32。RAW 默认 dng，TIFF 默认 tiff32。--dark、--flat、--bias、--darkflat 均接受文件或单层目录，平暗场需配平场。只有明确已线性显影且去除黑电平的 TIFF 才可用 --linear-tiff 声明并校准。
- `stack --siril` 为 DNG 或 TIFF 添加同一次天空堆栈的 `sky_Siril.fit`。配合 `--format fits32` 时只保存一个 `sky.fit`。输出按 Siril 的 BOTTOM-UP 方向写入，直接从 Siril 导出 TIFF 与主图同向。使用数组读取时取 `data[:, ::-1, :]` 恢复从上到下的行序。未指定时保留原有 TOP-DOWN 顺序。RAW 输出为相机线性 RGB，矩阵、白平衡与校准信息在 STARMETA 中。
- --dry-run 仅检查文件选择和参数。正式输出主文件 sky 或 ground、同名 .json 及 report.json。完整记录含本机路径，请勿原样分享。双层还保存 StarStudio_ground_PS.tif 和 32 位天空副本（主文件为 32 位 TIFF 时直接复用）。两层均为线性 ProPhoto RGB。只在几何上对齐各自的对象，需手动蒙版融合。failedIndex 和 referenceIndex 均从零计。

## 从已显影照片开始

准备自己的 [StarNet CLI](https://starnetastro.com/cli-tools/)，保留模型和运行库。只使用自己信任的本地程序。不要将 RAW 或未经拉伸的线性文件直接当作已显影照片。

~~~powershell
.\starstudio.cmd separate ".\显影.tif" --engine ".\StarNet\starnet2.exe" --output ".\分离" --dry-run --json
.\starstudio.cmd separate ".\显影.tif" --engine ".\StarNet\starnet2.exe" --output ".\分离" --license-sha256 "用户已经确认的许可文件指纹" --json
.\starstudio.cmd run ".\分离\workflow.json" --output ".\加工对照" --json
~~~

- 第一步不会启动引擎。新版先自行阅读 LICENSE.txt，确认接受的版本与 engine.licenseSha256 对应。干运行的 ok 只表示格式与路径检查通过，仍须检查 engine.licenseConfirmed 和 warnings。程序不读取 Photoshop 中的同意记录，许可发生变化后需要重新确认。旧版 CPU 引擎 starnet++.exe 可省略 --license-sha256。
- --stride 可选 64、128、256（默认），新版也可用 384。--encoding black 使用黑底滤色。彩色残留严重时可试 --encoding gray，保留模型背景和灰底修正星点，合成用线性光。
- 输出 starless.tif、stars.tif、report.json 与一份使用相对路径的 workflow.json，默认比较自然缩星和缩星加独立辉光。run 不会重新去星。对照图从左向右为原始合成、缩星、缩星加辉光。分离完成前可按 Ctrl+C 取消。

## 星点和无星底图参数

读取 `info --parameters` 时，面板与 `process` 优先使用参数的 `initial`，没有该字段时取 `default`。旧版请求缺省值继续保留在 `default` 中。未传 `--glow` 时命令行关闭辉光。只有 `process`、`compare`、`benchmark` 各自帮助列出的选项可通过相应命令传入。

separate、process 和 enhance 使用单页未压缩、无透明度的 RGB16 TIFF。默认要求底图嵌入 RGB ICC，缺失时须显式传 --allow-untagged，无效 ICC 仍拒绝。参考图可无 ICC。银河只用相对明暗，发射星云与气辉参考局部色差，彩色信号的 signal.source 为 reference。配准不可靠时返回 INPUT。dry-run 不验证像素配准。输出 enhanced.tif 沿用底图配置。

process 使用面板初值。--dim 默认 0.6，--bright 默认 0.75，控制暗星保留和亮星保护，均为 0..1。提供 --glow 后使用自适应筛选，--selection 0..1 默认 0.78，越大选中越少。--glow-color 0..2 默认 1，分别对应白光、原星色和增强星色。--split-glow 需要 --glow，输出 stars.tif 与 glow.tif，报告给出组内辉光混合模式 glowBlend。只做辉光用 --strength 0。compare 和 benchmark 保留旧版对照默认值，如需同样参数应显式传入上述选项并启用 --full 或使用 compare。

benchmark 和 compare 只处理单页、已显影、方向为 1、无额外通道、无透明、可直接映射的连续无压缩、像素交错 RGB16 星点 TIFF。要求有效的嵌入 RGB ICC、不含 Photoshop 图层数据或子图，最大边长 65536，总像素不超过 2.5 亿。必须主动声明黑底编码。程序不会据亮度替你判断文件语义。RAW、原始含星图、无星图、浮点与灰底修正层不走此输入。

| 选项 | 共用参数 | 范围 | 默认与含义 |
| --- | --- | --- | --- |
| --strengths | reduction.strength | 0–1 | 对照候选强度列表。基准从 0.35 开始 |
| --radius | reduction.radius | 0.1–8 px | 1，原图收缩半径 |
| --threshold | reduction.threshold | 0–1 | 0.01，暗星保护阈值 |
| --protect | reduction.protect | 0.01–1 | 0.8，高光保护起点 |
| --glow | glow.strength | 0–5 | 不提供时关闭。开启时可从 1 开始 |
| --glow-radius | glow.radius | 0.5–120 px | 12，需要同时传 --glow |

辉光使用其余共用默认值。缩星先于辉光。参数步长供交互参考，校验不把有效输入吸附到刻度上。裁切以原图左上为零点，宽高为正整数，默认中央最多 512×512。报告中 box 为 [左, 上, 右, 下]，不含右边和下边。对照的裁切总像素含原图不得超过 1600 万。选框不跨边界。全图与局部都按所需邻域扩边，不下采样。

## 输出和复核

所有正常返回包含 schemaVersion、cliVersion、coreVersion、starCoreSha256、parameterVersion、requestId、ok、outputs、warnings、timings、cache、error 和 nextActions。coreVersion 沿用源码面板清单。starCoreSha256 只标识星点算法及参数文件，完整版本以 Git 提交号或包内 BUILD.txt 为准。--progress 每行包含 requestId、unit、done、total，云气增强单位为百分比，星点加工单位为处理行数。

- benchmark 的 cold、repeat、strength、radius、newSource 分别为首次计算、相同参数、改强度至 0.7、再换半径、再换输入。未指定 --second 时换用同文件的独立来源键。hits 是实际复用中间数组的分带数。每带开始时重新建立缓存。benchmark 不写照片。
- compare 输出目录必须全新。先在同级临时目录生成，完成并核对输入未变后发布。outputs 中的名称相对 --output。v01.tif 等为独立全图，v01-crop.tif 等为等比例原像素裁切。original-crop.tif 是原星点局部，comparison.tif 从左到右排列原图和候选。
- --baseline 只读取旧目录内预期的 report.json 与同名候选。检查输入 SHA-256、完整参数、顺序、候选哈希和 ICC。可另选裁切。同列上旧下新生成 version-comparison.tif。每个 difference16 返回 max、mean、changedChannels、channels，按全图 RGB 分量统计。不要把末位差异当成不同星点数。
- report.json 含输入哈希、归一化参数、区域、阶段耗时、缓存命中及图像文件哈希。timings.scanMs 覆盖分带扫描与常规图像输出。终端返回另含 totalMs，包含命令内校验和发布，未含解释器启动。decodeMs 为本轮承担的源数据转换，后续候选共享它。outputMs 为每轮写入像素或摘要的耗时。均不含 Photoshop。
- 正式计算使用共用 float32 核心，输出写成嵌入同一 ICC 的 RGB16，按 Photoshop 写回规则舍入。对照和基准均不使用近似预览层。

通过 timingScope 区分测量方式。compare 和 benchmark --full 在使用大半径辉光（3 倍半径 ≥32 px）且全图不超过 2500 万像素时采用 offline-frame。此方式沿用后台完整行列，避免 [SciPy 分段卷积](https://docs.scipy.org/doc/scipy/reference/generated/scipy.signal.oaconvolve.html) 使用不同变换长度带来的末位差。每个候选完成时更新进度，total 为图高乘候选数，bands 为 1。24 MP 单次实测进程峰值约 2 GiB，多候选另计输出映射。

其他全图任务采用 offline-banded，计时和进度按分带统计。benchmark 默认及 --crop 为 offline-region。大于 2500 万像素的全图及局部基准使用 FFT 时，warnings 提示可能出现 RGB16 末位差。保持完整采样与浮点精度，未对超出该范围的结果承诺逐码相同。

## 错误恢复

| 退出码 | error.code | 调用者处理 |
| ---: | --- | --- |
| 0 | error 为 null | 核对 ok 和 outputs。dryRun 的 plannedOutputs 尚未生成 |
| 2 | ARGUMENT | 查帮助和参数，改正选项 |
| 3 | INPUT | 查 inspect、尺寸、ICC、编码或基准来源 |
| 4 | DEPENDENCY | 核对独立环境与 requirements，修复后再运行 |
| 5 | OUTPUT_CONFLICT / IO | 改用新目录或检查空间、权限与占用 |
| 6 | PROCESSING | 保留请求编号与版本，定位后再试 |
| 130 | CANCELED | 中断已被处理。核对路径后使用新请求重试 |

错误对象提供 message、retryable。nextActions 仅提示下一步，不能拼接成命令自动执行。未能启动 Python、强制结束进程、损坏的源码环境不保证返回 JSON。即使无返回也应检查输出目录，避免重复发布。示例见 [Agent 指南](AGENT_GUIDE.md)。
