# Star Studio 离线调用指南

面向 Windows 项目源码和独立 Windows 包。可用能力以当前版本的 info 为准。离线处理不需要打开 Photoshop、登录、令牌或启动后台。

**只给素材位置和风格要求时**，可用源码目录 `skills/starstudio-sky/SKILL.md` 或另发的 Star Studio Agent 技能包。它复用此处的 CLI，并提供 PSD 图层检查、分层候选和 Photoshop 副本操作示例。独立 Windows 包里的命令不依赖技能。先保留一份未调冷、未去绿的中性显影给气辉，检查 `signal.coverage` 和左右天空的实际差分。没有信号时先排查底图和保护蒙版。

## 首次使用

**独立 Windows 包**直接在安装目录或解压根目录使用 `.\starstudio.cmd`，无需 Python。**仅源码开发**使用项目独立的 Python 3.12 x64 环境。已有 .venv 时先运行 doctor，缺少环境才按源码根目录 README.md 创建。

~~~powershell
.\starstudio.cmd info --parameters --json
.\starstudio.cmd doctor --json
.\starstudio.cmd inspect 'D:\素材\星空' --json
~~~

- 先判断退出码和 ok，读取 commands 与 parameterVersion。info 暴露的面板参数多于本阶段命令行支持的选项。某个参数出现不代表已有独立命令。
- doctor 的 isolated 应为 true。可选的 Siril、StarNet 状态只表示发现了文件。没有验证引擎许可或 GPU，也不会运行引擎。程序报错时保留 requestId、错误码与有用的选项，勿上传私人照片和目录清单。
- 查看 files[].starInputIssues、compatibilityIssues 和 captureRange。尺寸、方向、颜色配置、曝光、时段不同，先按拍摄意图分组。格式检查无法判断照片内容。RAW 只能检查，不能直接作为已分离星点层。

## 最小工作流

**已有无星底图和星点图，需要看合成效果**，直接用 [工作流 v1](WORKFLOW_SCHEMA.md) 的 run 命令。两张图须已对齐，尺寸和色彩配置一致。把 examples/workflows/sky-stars.json 复制到照片副本目录，填入 sky 和 stars 文件名。灰底线性光星点请改成 `"encoding": "gray"`，黑底滤色星点保留 `"encoding": "black"`。compare 和 benchmark 只接受黑底星点。

~~~powershell
.\starstudio.cmd run "D:\照片副本\sky-stars.json" --output "D:\照片副本\第一轮" --dry-run --json
.\starstudio.cmd run "D:\照片副本\sky-stars.json" --output "D:\照片副本\第一轮" --json
~~~

先检查 dry-run，成功后再执行第二条。comparison.tif 从左至右为原合成和各候选的同一区域。按 report.json 中的 variants 找到全幅和独立图层，交由摄影师选择。换参数后换新输出目录，可加 `--reuse "D:\照片副本\第一轮"` 复用未改动的分支。

如从成组 RAW 起步，先 inspect，核对画幅、镜头、曝光和时间。使用 stack 或 ground 的 --dry-run 检查所选组，正式执行后检查 coverageMin、coverageMax、groundResampled 及同名记录中的逐帧配准。默认整组参与，失败不会自动删帧。需要在 Camera Raw 和 Siril 分别继续处理时，使用 `stack --siril`，读取报告的 `siril.file`，避免重复堆栈。固定机位的双层示例见 [命令参考](CLI_REFERENCE.md)。请先显影并分离星点，再进入下方流程。

**仅需单独处理星点或无星背景**，可从以下两条命令中按需选用。用新的输出目录，正式运行前可加 --dry-run。无 ICC 时仅在确认输入的情况下显式使用 --allow-untagged。

~~~powershell
.\starstudio.cmd process ".\星点.tif" --encoding black --strength .35 --glow 1 --glow-radius 12 --selection .78 --glow-color 1.2 --output ".\星点结果" --json
.\starstudio.cmd enhance ".\无星底图.tif" --mode nebula --source ".\starless_result.tif" --strength .35 --layers --output ".\云气结果" --json
~~~

灰底线性光星点要用 --encoding gray。--split-glow 会将辉光单独输出。按报告 glowBlend 在星点上方合成，再按编码把整组叠回无星底图。增强报告中的 alignment 记录可靠区域数和像素残差，不能只看进程是否成功。请核对原像素局部，遇到不确定的配准不要继续混合。

用 --mode 选择 milkyway、nebula、airglow-green 或 airglow-red。四种都能加 --source 借用同一片天空的 Siril 无星 TIFF。银河使用参考明暗，星云和气辉使用局部色差。省略 --source 时使用底图。气辉若已在 Siril 被背景提取压掉，先试不带参考图的版本。

含地景的照片请检查候选范围，避免把灯光当成星云或低空气辉。有 weights.tif 时查看亮区。可在 Photoshop 选中地景作为保护选区，或给 enhance 增加 `--protect-mask ".\地景保护.tif" --layers`。白色保护，黑色允许处理。蒙版应与无星底图像素对齐。用 protection.coverage 核对覆盖率，并在 100% 下检查边缘。不要将 weights.tif 当作地景保护图。

为避免沿地平线产生假轮廓，带地景保护时会复核无蒙版下的信号，限制各层及其合成的增量。羽化只应用一次，地景附近的增强可能减弱。需要精确控制单层时，可在 Photoshop 中调整组内的独立图层。

以下示例假设已取得一张真正的黑底星点 RGB16 TIFF，完整嵌入 RGB 配置文件，无透明或压缩。星点应由上游正常的分离流程产生。不要把无星底图、灰底差值、负星点、含星原图或尚未显影的素材声明成 black。禁止为了命令成功擅自裁切高光、去除透明或猜测色彩空间。

~~~powershell
$stars = 'D:\素材\猎户座 星点.tif'
$out = 'D:\结果\缩星第一组'
.\starstudio.cmd inspect $stars --json
.\starstudio.cmd benchmark $stars --encoding black --json
.\starstudio.cmd compare $stars --encoding black --output $out --strengths 0.15 0.35 0.55 --dry-run --json
.\starstudio.cmd compare $stars --encoding black --output $out --strengths 0.15 0.35 0.55 --progress --json
~~~

使用现有父目录下的新输出目录。先读 dry-run 的 pixelBytes、plannedOutputs、box 和 settings。pixelBytes 只包括未压缩像素，另留文件头、报告和工作空间。通过后再运行正式对照。路径按调用方的工作目录解释。程序不会替你删除同名目录。

查看 comparison.tif，左起为原图同一位置、候选一、二、三。候选是独立的完整星点 TIFF，可按原工程含义叠回相同无星底图检查。输出保留输入的嵌入 ICC 与 16 位精度。选择亮星、密集星区和稀疏星区，比较星核、暗星、颜色、光晕与背景噪声。把重要审美取舍和候选呈现给摄影师。

若要以同一素材比较两个检出版本，先保存前者的 compare 目录，在后者执行下例。需相同输入内容、参数和候选顺序。示例坐标要求原图不小于 1600×1300。

~~~powershell
.\starstudio.cmd compare $stars --encoding black --strengths 0.15 0.35 0.55 --crop 800 500 800 800 --baseline $out --output 'D:\结果\缩星复核' --json
~~~

version-comparison.tif 上排是基准、下排是新结果，每列同一强度和坐标。runs[].difference16 统计完整图像。保留两份 report.json 以及对应的 Git 提交号、环境和输入文件。双方都需支持本阶段的报告格式。旧版日用 0.5.1 没有此命令。

## 自动化边界

- stdout 只解析 --json 的单个对象。进度在 stderr。PowerShell 的 $LASTEXITCODE 非零或 ok 为 false 时停止下游操作。详见 [命令、参数与错误](CLI_REFERENCE.md)。
- Windows 包使用 starstudio.cmd。仅在源码目录可用 .venv\Scripts\python.exe 和 tools\starstudio.py。将路径作为独立参数传递，避免把用户文件名拼入可执行的命令文本。
- 不请求外部服务，不覆盖输入，不开启 Photoshop，不发送按键。执行中可用 Ctrl+C。中断、参数错误或空间不足后先检查报告和输出目录，再决定是否重试。强行结束进程后可能残留临时目录，先确认来源和没有运行中的任务。
- 只有已显影的 RGB16 照片时，先用 separate 和用户指定的 [StarNet CLI](https://starnetastro.com/cli-tools/) 做 --dry-run。核对版本与许可后再运行。新版需要用户已确认的许可文件指纹，不可替用户同意。用输出目录中的 workflow.json 接续 run，保留原始分离文件。
- 当前没有 ps 指令、工程写回、常驻任务、远程取消或中途断点续跑。需要 Photoshop 验证的画布性能、混合与撤销独立记录在源码的 docs/P0_NATIVE_PREVIEW.md。
