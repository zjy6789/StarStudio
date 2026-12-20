# 从素材到可编辑工程

命令用于 Windows PowerShell。路径作为独立参数传入。示例使用 Windows 1.0.0 的文件接口。不同版本先读本机同包的 `AGENT_GUIDE.md`、`CLI_REFERENCE.md` 和 `WORKFLOW_SCHEMA.md`。每步检查退出码、`ok`、`warnings`、实际输出和画面，失败时停在该步骤。不要把示例路径直接当成当前照片。

## 选择入口

~~~powershell
# 定位到本技能实际目录。项目内副本可用项目下的 skills\starstudio-sky。
$codex = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
$skill = Join-Path $codex 'skills\starstudio-sky'
$local = Join-Path $skill 'local.json'
$cli = Join-Path $env:LOCALAPPDATA 'StarStudio\1.0.0\starstudio.cmd'
$py = $null
if (Test-Path -LiteralPath $local -PathType Leaf) {
    $cfg = Get-Content -LiteralPath $local -Raw -Encoding utf8 | ConvertFrom-Json
    if ($cfg.cli) { $cli = $cfg.cli }
    $py = $cfg.python
}
if (-not (Test-Path -LiteralPath $cli -PathType Leaf)) { throw '请先核对正式版或便携包的 CLI 目录。' }
$tool = Join-Path $skill 'scripts\layers.py'
$hostTool = Join-Path $skill 'scripts\photoshop.ps1'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
& $cli info --parameters --json
& $cli doctor --json
~~~

若使用便携包，请将 `$cli` 指向已核实包的 `starstudio.cmd`。若输入路径含命令解释器元字符，可直接以该包 `runtime\StarStudioBridge.exe` 为 `$cli` 调用同样的子命令，不要拼脚本字符串。运行打包 CLI 无需安装面板或启动 PS。`$py` 只用于可选的 PSD 和校样工具，优先使用项目自己的 Python 3.12 x64 虚拟环境。缺失时在独立目录运行 `py -3.12 -m venv .venv`，再用 `.\.venv\Scripts\python.exe -m pip install -r "$skill\requirements.txt"`，避免改变日用环境。可选本机配置只需要 `{"cli":".../starstudio.cmd","python":".../.venv/Scripts/python.exe"}`，不要记录令牌。

## 先读后选

- 普通文件或一层目录用 `& $cli inspect $source --json`。混合目录按方向、时间、曝光、构图分开。不要把现成的线性堆栈 DNG 当作亮场再堆一次。多帧操作先用 `stack --help` 或 `ground --help` 核对选项，并对选中的组使用 `--dry-run --json`。
- 已保存 PSD/PSB 用 `& $py -B $tool list $psd`。按返回的 `path` 找完整组路径，再用 `--name` 加 `--key` 选取，重复名称必须给 key。检查可见性、父组、混合模式、剪贴链、蒙版。这个列表不体现上方不透明图层遮挡。原始像素导出不烘焙调整层或父组效果，不代表 PS 当前合成。
- 已打开、有未保存编辑或依赖调整层、智能对象、矢量蒙版的工程优先走下文的 Photoshop 路径。读盘无法反映未保存状态。超大 PSB/多层文件先看可用内存，离线库会加载图层数据。

~~~powershell
# 每轮新的临时目录，$scratch 设在有余量的工作盘。输出文件必须不存在。
$work = Join-Path $scratch ('sky-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
$base = Join-Path $work '无星.tif'
$stars = Join-Path $work '灰星.tif'
& $py -B $tool extract $psd --key $bgKey --name $bgName --output $base
& $py -B $tool extract $psd --key $starKey --name $starName --output $stars
& $py -B $tool proof $base --output "$work\全图.png"
& $py -B $tool proof $stars --crop $x $y 640 480 --output "$work\原像素.png"
~~~

提取仅接受整幅、RGB16、无透明、无蒙版或图层效果、普通像素。校样使用未压缩单页 RGB16 TIFF，输入有 ICC 时换算 sRGB 显示，PNG 仅供判断，不送回高精度流程。裁切单位为原图左上角起算的像素。

## 使用已显影照片或分离图对

1. 如果尚未分离，先对已显影、单页未压缩、无透明 RGB16 TIFF 运行 `& $cli separate $developed --engine $exe --output "$work\分离" --dry-run --json`。可选的 `$cfg.modelSettings` 只指向本机 Star Studio 面板保存的模型设置。只读其中的 `executable` 和 `acceptedLicenses`，核对引擎路径和版本。仅当当前用户已同意该版本、路径一致、干运行的 `engine.licenseSha256` 与所选引擎旁 LICENSE.txt 的 SHA-256 相同且存在于该确认记录时，用该值传入 `--license-sha256` 并去掉 `--dry-run`。以前的确认不能沿用到新许可。无许可就用已有分离层，或停在许可处。按生成的工作流读取星层编码和实际路径，勿假定所有星点图都是黑底。
2. 要快速选风格，用同包 `examples/workflows/sky-stars.json` 填入已对齐的 sky、stars 和编码，`& $cli run $recipe --output "$work\第一轮" --dry-run --json` 后执行正式版。按报告看 `comparison.tif`、候选和原像素区域。改参数后换新输出目录并加 `--reuse "$work\第一轮"`。`compare` 与 `benchmark` 只适用黑底星点。
3. 要独立分层时，按实际需要选择下列命令。优先复用已存在且散列一致的结果目录。`$ref` 指向 Siril 无星 TIFF。没有则去掉 `--source $ref`。示例使用灰底星点。不要把同一信号重复叠加。

~~~powershell
& $cli enhance $base --mode milkyway --source $ref --strength .35 --layers --output "$work\银河" --json
& $cli enhance $base --mode nebula --source $ref --strength .35 --layers --output "$work\红云" --json
& $cli process $stars --encoding gray --strength .35 --glow 1 --selection .78 --glow-radius 12 --glow-color 1 --split-glow --output "$work\星点" --json
& $py -B $tool assemble $base --sky "$work\银河" --sky "$work\红云" --stars "$work\星点" --star-input $stars --encoding gray --output $newPsd
~~~

可省略整个星点参数组或省略全部 `--sky`。每个增强目录要有本次完成的 `report.json` 和分层 TIFF。工具检查来源散列、效果散列、ICC、尺寸和分层复读，不会把先前工程中的其他图层带入新工程。一个 `--sky` 时可加 `--reveal $whiteShows`，同尺寸、正向、单页 8/16 位灰阶 TIFF，给每个效果像素层附加可编辑蒙版。多层蒙版与整组不透明度的视觉结果须检查。CLI 的 `--protect-mask` 白色保护，`--reveal` 白色显示，不要重复衰减。尺寸相同也不能证明已经配准。

若气辉来自中性显影、最终背景来自调色显影，分别留出路径。`& $cli enhance $neutral --mode airglow-green --strength .20 --layers --output "$work\气辉" --json`。不要用篡改散列的方法跨底图组装。可先把同一中性底图组装好，再在 Photoshop 副本调整底色，或核实画布与颜色一致后只转移效果组。大文件或预计接近 2 GB 时直接在 Photoshop 用 PSB。不要用离线库重存复杂原工程。

## Photoshop 当前工程

限 Windows PowerShell 5.1、已打开且可交互的 Photoshop、已授权的宿主操作。辅助脚本只接入现有实例，使用固定的 [Photoshop 脚本](https://helpx.adobe.com/photoshop/desktop/automate-tasks/automation-settings-and-presets/automate-photoshop-with-scripts.html)。不调菜单、不改永久首选项、不启动新服务。遇到权限窗口由用户处理。COM 不可用时继续文件路径，不做盲点。

~~~powershell
& powershell.exe -NoProfile -NonInteractive -File $hostTool -Mode inspect
& powershell.exe -NoProfile -NonInteractive -File $hostTool -Mode inspect -Document $docId
& powershell.exe -NoProfile -NonInteractive -File $hostTool -Mode copy -Document $docId -DocumentName $docName
~~~

`inspect` 返回当前打开文档及指定图层树。**PS 的 key 与离线 list 的 key 不通用**。`copy` 要求目标仍为当前文档，只产生一个未保存副本。`transfer` 自带复制，请勿先执行 copy。先核实两个打开文档里选中的天空来自同一构图，核对 100% 局部和剖面，激活目标，用刚读出的两套 ID、原名与 key 调用。

~~~powershell
$argsPS = @{
    Mode='transfer'
    Document=$docId
    DocumentName=$docName
    AnchorKey=$baseLayer.key
    AnchorID=$baseLayer.id
    AnchorName=$baseLayer.name
    Source=$fxDocId
    SourceName=$fxDocName
    GroupKey=$fxGroup.key
    GroupID=$fxGroup.id
    GroupName=$fxGroup.name
}
& $hostTool @argsPS
~~~

以上参数表在 Windows PowerShell 5.1 会话内使用。若从 PowerShell 7 调用，则与 inspect 一样用 `powershell.exe -File` 逐项传参。辅助工具限定同尺寸、同 ICC、RGB16，目标为可见普通底图，效果为可见的“云气增强 · …”穿透组，内含 1 或 2 个线性光层。它只在目标文档的**新副本**中把整组放到底图上方。若检测到剪贴链、重复组或目标改变立即停止。失败时先查现场，可能有未保存副本。转移后确认原眼睛、蒙版方向、插入顺序、组不透明度和 100% 画面，再另存到全新路径。不要将插件预览文档直接保存覆盖原工程。

标明验证边界。脚本语法及模拟调用、[psd-tools 离线读写](https://psd-tools.readthedocs.io/en/latest/usage/editing.html) 的复读均不能代替真实宿主验收。
