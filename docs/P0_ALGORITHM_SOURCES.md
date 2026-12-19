# Star Studio 预览算法调研与复现

2026-12-18。以下结论来自本机开发分支。公开代码先核对作者实现、输入假设、授权和误差，再用同一照片做对照。没有引入新的运行依赖，也没有把其他插件或其着色器打包到 Star Studio。

## 可复用的做法

| 来源 | 有用的做法 | 在 Star Studio 的取舍 |
| --- | --- | --- |
| [darktable 的 pixelpipe](https://github.com/darktable-org/darktable/blob/master/dev-doc/pixelpipe_architecture.md#L52-L92) 和 [GEGL](https://www.gegl.org/features.html) | 由所需输出区域反推各步骤要读的输入，缓存按来源、区域、尺度等区分 | 沿用自己的缓存，按每步支持范围扩边。原像素区域计算与全图共用正式函数。找不到可靠视口时自动精算全图，不假设用户在看中央 |
| [Adobe Imaging](https://developer.adobe.com/photoshop/uxp/2022/ps-reference/media/imaging) 和 [Document](https://developer.adobe.com/photoshop/uxp/2022/ps-reference/classes/document) | 可指定读取、写入位置。缩放值从 25.1 起公开 | 读回核实实际范围和金字塔层级。replace 会影响已有像素，局部显示需要独立图层或合成。单靠缩放值不能推算平移位置 |
| [Adobe 重绘](https://developer.adobe.com/photoshop/uxp/2022/ps-reference/media/photoshopcore) 和 [开发者拖动讨论](https://forums.creativeclouddeveloper.com/t/is-it-possible-to-force-photoshop-to-redrawdocument-during-mousedrag/11592) | 可显式触发刷新并节流 | 同时只有一次在途刷新，只保留最新待显示值。脚本返回和桌面像素变化分开计时。200 ms 尾沿更新一类做法适合停手精算，见 [Dither-FX-1](https://github.com/danielmevit/Dither-FX-1/blob/main/src/panels/DitherEffect.jsx#L167-L175) |
| [Photoshop 视图讨论](https://forums.creativeclouddeveloper.com/t/getting-scrollx-y-of-canvas/5377) 与 [模态历史](https://developer.adobe.com/photoshop/uxp/2022/ps-reference/media/executeasmodal) | 活动视图有更多可观测信息，历史挂起受模态生命周期约束 | viewInfo 作为实验线索。多窗口、旋转、缩放或 DPI 未核实前，不用它把块写进正式工程。现阶段用独立 PS 标签，避免临时层被用户保存 |
| [KinoBloom](https://github.com/keijiro/KinoBloom/blob/master/Assets/Kino/Bloom/Shader/Bloom.cginc#L185-L229) | 柔和阈值筛选后分层扩散 | 现有筛选早已借鉴它，见 [MIT 许可](../vendor/KINOBLOOM-LICENSE.txt)。抽出同一筛选函数供正式处理和实验使用，先选光源再考虑缩小光晕。现阶段保留文档数值语义 |
| [多尺度缩星](https://thecoldestnights.com/2020/08/pixinsight-multiscale-star-reduction/) 与 [StarUtils](https://github.com/artix75/StarUtils) | 区分星核和外缘，在蒙版内进行形态学收缩 | 2026-12-20。根据原亮度相对于邻域峰值的比例，平滑减小星核的收缩幅度。只修改缓存的形态学目标，亮度和色彩沿用相同增益。无需另装 PixInsight，不引入脚本或新的参数 |
| [ImageJ GaussianBlur](https://github.com/imagej/ImageJ/blob/main/ij/plugin/filter/GaussianBlur.java#L225-L270)、[OpenCV 图像金字塔](https://docs.opencv.org/4.13.0/d4/d1f/tutorial_pyramids.html) | 大半径时先缩小中间光场，扣除缩放产生的方差 | 实测候选使用 OpenCV，按自己的采样核计算补偿。ImageJ 的样条与边缘规则不同，没有直接移植其常数或代码 |
| [IPOL 高斯卷积综述](https://www.ipol.im/pub/art/2013/87/)、[libvips](https://github.com/libvips/libvips/blob/master/libvips/convolution/gaussblur.c)、[darktable bloom](https://github.com/darktable-org/darktable/blob/master/src/iop/bloom.c#L122-L161) | 可分离卷积、截断、递归近似和反复盒式滤波各有取舍 | 现有正式处理重视有限支撑、可重现和可裁切。亮度通道上的发光、不同截断规则和近似核会改变色彩或边缘，暂不引入新运行库 |
| [OpenCV OpenCL 说明](https://github.com/opencv/opencv/wiki/OpenCL-optimizations) | UMat 可透明选择执行设备，部分操作会回退，结果未承诺逐位一致 | 显式同步后计时，含上传和取回。只挑出 GPU 设备仍不能证明每个内核都在 GPU 执行，保留 CPU 路径 |

涉及第三方的链接供核对原始思路。若后续需要分发实现，另核对固定版本对应的授权文件及再分发条件。

## 复现实验

在项目根目录先按 [原生实验说明](P0_NATIVE_PREVIEW.md) 准备有嵌入颜色配置的黑底 RGB16 星点 TIFF。每条命令使用全新文件名。显卡不可用时第一组只执行正式算法和 OpenCV CPU。

~~~powershell
$py = '.\.venv\Scripts\python.exe'
$src = '.\artifacts\p0-check\stars.tif'
& $py -B -m tools.p0_filters $src .\artifacts\filter-full.json --sigma 4 12 --rounds 3
& $py -B -m tools.p0_filters $src .\artifacts\filter-1024.json --size 1024 --sigma 4 12 36 --rounds 3
& $py -B -m tools.p0_filters $src .\artifacts\pyr-full.json --pyramid --sigma 12 36 --rounds 3
~~~

同一台 i7-12700H、RTX 3060 Laptop、约 16 GiB 内存的 Windows 电脑，OpenCV 5.0.0，6064×4040 Display P3 实拍衍生星点。测的是浮点 RGB 滤波一步，未包含图层写回、显示或最初读取。每项正式路径各一次，候选取重复的中位数，不能当成稳定帧率。文件在本机忽略目录 artifacts/p0-20261218 下。

**第一组**直接模糊星点数据，比较相同核半径和反射边界。正式路径使用 [SciPy 直接卷积](https://docs.scipy.org/doc/scipy/reference/generated/scipy.ndimage.gaussian_filter1d.html)，σ ≥ 32 时使用 [重叠相加卷积](https://docs.scipy.org/doc/scipy/reference/generated/scipy.signal.oaconvolve.html)。单位 ms。UMat 各分段各自取中位数，不能直接相加推导总数。

| 全图 σ | 正式 | OpenCV CPU | UMat 总耗时 | 上传 / 核心 / 取回 | CPU / UMat 与正式 RGB16 不同的分量数 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 4 | 599 | 47 | 188 | 39 / 97 / 58 | 1837 / 1869 |
| 12 | 1417 | 149 | 207 | 38 / 121 / 55 | 2936 / 2926 |

OpenCL 环境初始化另约 103 ms。σ=12 的 OpenCV CPU 用进程 CPU 时间约 2.69 秒，依赖多核并行。UMat 同项 CPU 时间约 0.23 秒。只把单次模糊搬到 GPU 在这台机器上没有胜出。1024² 单独试验中，σ=36 的 OpenCL 内核出现共享内存超限的编译错误，返回值与 CPU 路线相同，不能视作 GPU 实测。未测持续显存、GPU 利用率或同 Photoshop 争用的代价。

**第二组**使用正式默认的柔和阈值先筛星，再只对待扩散的光场做近似。样本与第一组的输入不同。OpenCV 的五点二项核单轴方差为 1，每对下采样、上采样在该层共贡献 2。比例 d 为 2 的幂，累计原图方差 2(d²−1)/3。把剩余方差除以 d² 后开根号，确保缩小后卷积 σ 至少 4。原图边缘先做对称扩展，保持采样相位。黑底星点本身、颜色筛选和缩星总在原像素上计算。

| 全图 σ | 正式 ms | 分级 ms | 浮点最大绝对差 | 归一化绝对误差之和 | 16 位变化分量 / 共 73495680 | 最大色阶差 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 12 | 1139 | 186 | 0.00000649 | 0.00504% | 200277 | 1 |
| 36 | 923 | 217 | 0.00000202 | 0.00755% | 313241 | 1 |

此处误差之和为绝对差之和除以正式光场绝对值之和。单独的亮星、小星、空场、反射边界和奇数尺寸另见 [数值用例](../tests/test_p0_filters.py)。这是单层扩散的数字，不包含强度放大、叠加、ICC 转换或其他素材的误差。分级候选只在实验工具中启用。强度拖动优先复用 Photoshop 中已经准备好的两层，无须每帧重新模糊。半径变化还需考察整条流程能否在精算之前产生有价值的可见反馈。

## 下一阶段的现成实现线索

- [Siril 缩星脚本](https://siril.org/tutorials/star-reduction/) 可作为分离后调整的视觉基线。比较时固定分离来源，避免把分离质量误算到缩星头上。
- [Siril Dynamic PSF](https://siril.readthedocs.io/en/stable/Dynamic-PSF.html) 提供高斯与 Moffat 拟合、饱和与候选筛选思路。[StarUtils](https://github.com/artix75/StarUtils) 可参考通量、形状和方向联合统计。下一轮先在未缩星的图层固定星表，分别考察饱和、散焦、彗差和密集区。PixInsight 脚本不直接成为用户依赖。
- 目前不替换缩星审美算法，不新增云气和地景功能。P0 须先解决放大视图、首次准备和精算写回的问题。

## 固定星表的预览对照

复用项目现有的 [SEP](https://github.com/sep-developers/sep) 与[孔径测光接口](https://sep.readthedocs.io/en/stable/apertures.html)。在未加工的黑底星点层做一次检测，后续均沿用原坐标。原峰值低于 0.04 的候选归为弱星，0.4 及以上归为亮星。这些界限只服务本次回归。半光径、扣背景通量、RGB 占比仅统计距邻星超过 16 px 且两侧测量均有效的候选。没有用处理后的检测结果筛掉消失的星点。

```powershell
.\.venv\Scripts\python.exe -B -m tools.p0_quality artifacts/p0-20261218/real artifacts/候选对照 --crop 2410 1250 768 768 --crop 4300 1250 768 768
```

每个输出目录包含两张原尺寸四联 RGB16 TIFF 和 quality.json。按从左至右的顺序，依次为原合成、上次精算、拖动模型、目标精算。两列精算都调用同一个正式算法。第三列模拟 PS16 端点、1/255 不透明度和滤色，故意也计算界面拒绝显示的极端例子。该列没有经过 Photoshop 的颜色管理和显示变换。

| 缩星变化与辉光 | 密集区最大 / P99.9 | 较稀区最大 / P99.9 | 超过 257 的通道值数，密集 / 较稀 |
| --- | ---: | ---: | ---: |
| 35% → 70%，关闭辉光，追加 --glow 0 | 68 / 28 | 73 / 15 | 0 / 0 |
| 35% → 70%，辉光 1，半径 12 | 178 / 114 | 180 / 122 | 0 / 0 |
| 0% → 100%，追加 --start 0 --end 1 --glow 5 --radius 4 | 8899 / 5559 | 8449 / 5089 | 348777 / 84350 |

单位为 0–65535 的通道值，比较第三、四列。两块共有 2061 和 618 个通过形状与边界筛选的候选，仅 19 和 271 个满足隔离条件。关闭辉光的正式缩星在密集区 527 个弱星中有 18 个原峰位置减至不足一半，较稀区 304 个中为零。未见弱星原峰位置降到零，不能据此断言星形、星色和主观自然度合格。两块来自同一幅实际照片，不代表所有星野图像。P1 应比较同一星表、曝光与拉伸下的弱星保护，还需摄影师在原尺寸盲选。

### 约束拖动时的旧辉光

以**最近一次匹配的精算强度**为中心，从原图和缩星目标估计改变缩星时亮星筛选与光晕变化的上界。稀疏变化图用有限高斯支撑、分块积分及每块最大核权重估计，辅以阈值非线性的斜率。只控制工作 RGB 下因光晕复用引入的偏差（容限 0.015），量化、配置文件、显示器响应另计。第一次计算后缓存，改强度时不重做整张估计。正式输出一直完整重算或读取匹配的精算结果。

整张 6064×4040 的实测允许缩星变化分别约为 37.6 个百分点（辉光 1、半径 12）、2.3 个百分点（5、4）、2.5 个百分点（1、0.5）和 100 个百分点（1、36）。首次准备约 185–213 ms，重复调用含不透明检查约 30–36 ms。超过范围保留上一画面，等原像素精算。quality.json 的 allowedOnCrop 使用各自扩边裁片的局部估计，面板按全图约束。两处极端试验均会被拒绝。小范围样本的结果不能保证任意画面的视觉误差。

### 有限支撑的原像素局部预览

[OpenCV GaussianBlur](https://docs.opencv.org/4.x/d4/d86/group__imgproc__filter.html) 和 [SciPy gaussian_filter1d](https://docs.scipy.org/doc/scipy/reference/generated/scipy.ndimage.gaussian_filter1d.html) 可以计算相同尺度的核。显式设轴向半径 floor(4σ + 0.5) 与 BORDER_REFLECT，保持半采样对称和真实图像边缘，不能换成默认的 REFLECT_101。只在 RGB16 有界显示块、全图缓存未命中、σ ≤ 36 的通道使用现有 OpenCV CPU 实现，浮点累加顺序会影响末位。大核继续用原实现。正式路径和 CLI 精确裁切的缓存键与显示用光晕隔离。

本机一次对照见 filter-roi-trial.json，真实 6064×4040 星点图，左上 (2000,1210)，缩星 0.6，含读取扩边后局部计算与 16 位编码，不含 PS 和 HTTP。2119×1359 视野、辉光半径 12 且强度 1，原实现 831 ms，直接调用 OpenCV 两次 539 和 545 ms，金字塔 559 ms。原像素方案与对照相差最多 1 级，平均绝对差 0.000004 级。半径 4 强度 5 也最多相差 1 级。上述数值是样本观测。在高密度测试中另检查贴边亮星和半径 .5、3.125、12 的舍入。HTTP 测试要求局部 RGB 差异最多 1 级、透明度一致，最终 float32 仍逐值相同。暂不启用金字塔。

### 跳过零权重，不跳过暗星

复用 [NumPy flatnonzero](https://numpy.org/doc/stable/reference/generated/numpy.flatnonzero.html) 和缩星已有的分块执行。当一块中发光条件成立的像素不到 20% 时，只为可能非零的位置求 KinoBloom 权重，其余置零。判据按原 float32 顺序计算峰值减阈值再加柔和宽度，大于 0 才有贡献。高密度区、非连续视图仍做完整矢量运算，按块检查取消。在参考图的原始星点层，默认参数只有 268498 / 24498560 个像素符合条件。不能据此删除暗星，筛选只决定光晕能量，星点层保留。

本机同进程、旧新新旧轮换，selection-1.json 中默认筛选旧 747/773 ms、新 115/119 ms，三组阈值数据散列各自一致。matched-src.json 用 21d06d6 对照 6064×4040 RGBA 全图，缩星 35% 加默认辉光，不使用缓存，旧 4063/4491 ms、新 3918/3907 ms，四份 float32 结果 SHA-256 相同。stages-source-fast.json 六组正式计算与基线的 float32 和 PS16 也均相同。单步提速不能按比例外推到完整流程。[SciPy 轴向实现](https://github.com/scipy/scipy/blob/main/scipy/ndimage/src/ni_filters.c#L34-L143) 对称核沿整条线计算。该图默认筛选后 99.88% 的列仍有信号，外晕半径 36 的两轴支撑几乎覆盖全图，不能把空白点比例当作可跳过的整行数。

### 只传缩星改变的位置

参照 [SciPy COO 坐标存储](https://docs.scipy.org/doc/scipy/reference/generated/scipy.sparse.coo_matrix.html)，用 [NumPy flatnonzero](https://numpy.org/doc/stable/reference/generated/numpy.flatnonzero.html) 取条带内按顺序排列的像素偏移。这里的底值是刚收到的同一全图精算结果。缩星不改变的地方，两个端点都使用这份底值，光晕也相同。剩余位置以原始 float32 计算两个 RGB16 三元组。没有对星点亮度或色差设置额外的舍弃阈值，也不把快览用于正式输出。实拍 6064×4040、默认缩星与辉光，2151592 / 24498560 个位置需要发送，先导检查见 sparse-trial-v2.json。

仅在两端协商支持、RGB16 不透明黑底、滤色、调缩星且带辉光时使用。数据为小端 uint32 计数，再依次存储 uint32 索引和两个 RGB16。超过 20% 活跃位置的条带可返回标记 0xffffffff，客户端丢弃本次临时解码并按原方法读全端点。过期、乱序、越界、缺失都不能安装快速层。每块最多 2²¹ 像素，逐块释放参考条带，精算显示给 [Photoshop Imaging](https://developer.adobe.com/photoshop/uxp/2022/ps-reference/media/imaging) 的全范围 16 位缓冲单独复制，避免宿主转换影响基准。此处只改变传输，宿主内仍是同一对完整分辨率图层。

### 正式辉光计算的分块

核查 [SciPy 1.18.1 轴向滤波源码](https://github.com/scipy/scipy/blob/v1.18.1/scipy/ndimage/src/ni_filters.c#L75-L110)、[分段 FFT 卷积](https://github.com/scipy/scipy/blob/v1.18.1/scipy/signal/_signaltools.py#L980-L1072) 和[线程安全说明](https://docs.scipy.org/doc/scipy/tutorial/thread_safety.html)。保留原有对称核、反射边界和 float32 中间值。只沿与计算轴垂直的方向调整批次，各线程不写同一行或列。24 MP 上重排数据到连续末轴无明显收益。4×128 与 8×64 仍每批最多 512 行或列。一次同进程试验，σ=12 从 1205 到 840 ms，σ=36 从 977 到 815 ms，摘要相同。12 线程对 σ=36 反而变慢。暂限总像素至少 800 万且逻辑处理器至少 12 的机器用 8 线程，其余保持原上限。这是本机调度取舍，未假设每种处理器都受益。

gauss-core-batch-{12,36}.json 记录单步。flow-workers-{0-base,1-trial,2-trial,3-base}.json 交替在隔离联动中使用 f44e887 的 gaussian_halo 和新分块。松手到全图写入测试替身旧 4358/4598 ms、新 4158/3900 ms，Python 进程峰值 2439–2449 MiB。stages-8-worker.json 六组 24 MP 与 stages-before.json 的 float32 和 PS16 摘要一致。超宽、灰度、非连续、取消和大半径在算法测试中分别覆盖。主机显示和负载较重时的前台响应仍须单测。

### 加宽辉光强度的有效区间

[W3C 滤色合成定义](https://www.w3.org/TR/compositing-1/#blendingscreen) 与 [Adobe 混合模式说明](https://helpx.adobe.com/uk/photoshop/desktop/repair-retouch/adjust-light-tone/blending-mode-descriptions.html) 给出了按通道计算的依据。当前正式辉光恰好可以写成原星点与 1−exp(−tH) 滤色。这里 H 是同一份光场、t 为强度。先保持两张完整精算端点，不额外驻留纹理。下述系数是本项目的预览选择，不来自 Adobe。

在长度为 w 的强度区间内，记 u 为归一化强度，d=wH，D=w max(H)。每通道归一化增量为 f(u)=1−exp(−du)，前面还有不超过 1 的衰减因子。旧路径在 D≤0.08 时用 u 插值。新路径在双方都支持时限制 D≤0.14，用 p=u+0.42D u(1−u) 驱动透明度。p 单调、端点不变，最多增加 1.47 个百分点。区间最多可延长 75%，仍受强度 0–5 限制。只改显示，不改变参数、基础光场、CLI 计算及应用结果。

按[线性插值余项](https://pages.cs.wisc.edu/~amos/412/lecture-notes/lecture09.pdf)，对 0<u<1，有 (f(u)−p f(1))/(u(1−u)) = d² exp(−dξ)/2 − 0.42D f(1)，0<ξ<1。对 0≤d≤D≤0.14，利用 1−d≤exp(−d)≤1、d−d²/2≤f(1)≤d，右端下界为 0.43d²−0.42Dd ≥ −0.103D²，上界为 0.5d²−0.42D(d−d²/2) ≤ 0.11D²。乘回最多 1/4 后，连同不透明度取最近的 1/255 步长，总差不超过 0.11D²/4+(1−exp(−D))/510 < 0.00080。此界限只针对归一化光场近似，不含 Photoshop 色彩管理、图层读写及取整。负舍入噪声低于 −0.00001 不启用。很暗的光晕相对差可能高于全幅绝对差，停手以正式结果为准。

模拟记录 halo-shape.json。按 10001 个位置 × 401 个光场级别比较，旧上限的线性路径最大约 60 个 16 位码值。D=0.15 直接加宽约 189，曲线约 45。实际用更保守的 D=0.14，测试另以 4097×257 网格和正式光场的多半径、亮暗边界验证。实拍全图 35% 缩星、辉光 1 时，半径 12 的旧区间约 0.474–1.526，新区间约 0.079–1.921。半径 4 分别约 0.898–1.102 和 0.822–1.178。依据 halo-interaction.json 的全图峰值计算，不能按某张裁片的峰值替代全图。

Photoshop 脚本 tools.p0_host --size 1024 --vary-glow，host39/host-1797603136658.json。原生 Display P3 裁片、只开辉光、范围 0–4.9568，相同裁片原区间 0–2.8324。按新区间的 35% 与 70% 两个位置核对，最大合成差均为 30，平均约 3.86 和 3.67 码值。两轮位置对应的实际辉光强度不同，不能拿旧版平均值直接计算改善比例。正式应用及撤销差 0。

### 卸下 Photoshop 快速预览组

2026-12-18，在 RGB16 实拍图切换端点时，隐藏组被删除，两个可见的 Normal 子层却出现在文档顶层。中心 768² 有 1,769,341 个通道值改变，最大误差 56,479。与 [Adobe 开发者社区的复现](https://forums.creativeclouddeveloper.com/t/deleting-a-group-doesnt-delete-group-contents/2875) 及 [2025 年的后续报告](https://forums.creativeclouddeveloper.com/t/whats-the-most-reliable-way-to-remove-a-layer-and-all-its-contents/11320) 一致。[Layer 接口](https://developer.adobe.com/photoshop/uxp/ps_reference/classes/layer/) 暴露组的子层列表。这里的组只有本插件临时建立的一层深度，因此直接取子层快照、逐个删除、最后移除空组，不依赖选择状态或未公开的删除选项。只作用于通过所有权检查的预览文档，整个操作仍在一次可回滚事务内。

测试替身同步模拟组被解散时子层上浮。修改前切换背景和重建快速组两个断言失败。修改后实机连续更换缩星、辉光、缩星和联动端点，四次准备期间中心与全精度画面逐像素相同，正式应用后一次撤销恢复源合成。记录位于本地 `host43/host-1797605601529.json` 和 `host43/host-1797605653511.json`。

## 可直接对读的缩星和辉光实现

在 2026-12-18 复核 [StarBeautifier 源码](https://github.com/adrianranfft/StarBeautifier/blob/c6c4adce174994e687688c5dec7aab2da1665036/StarBeautifier.py) 和同一提交的 [GPLv3 许可](https://github.com/adrianranfft/StarBeautifier/blob/c6c4adce174994e687688c5dec7aab2da1665036/LICENSE)。这是一份依赖 Siril、星表和天球坐标的脚本，项目根目录也有 GPLv3 许可证。这里仅引用方案和试验入口，未把脚本、数据表、Siril 或新依赖加入插件。若以后取用源文件，须保留上游版权许可、标明改动、检查依赖的许可与发布条件。

| 可复用的上游实现 | 建议在真实星野图中怎么比较 |
| --- | --- |
| [定位和测量](https://github.com/adrianranfft/StarBeautifier/blob/c6c4adce174994e687688c5dec7aab2da1665036/StarBeautifier.py#L517-L558)、[星表配准](https://github.com/adrianranfft/StarBeautifier/blob/c6c4adce174994e687688c5dec7aab2da1665036/StarBeautifier.py#L620-L697) | 亮度径向剖面用局部背景和同心环中位数，能减小邻星污染。常规 PS 图层不保证含 WCS，默认从缩星前的本地图层用 [SEP 分离邻星](https://sep.readthedocs.io/en/stable/api/sep.extract.html) 建立坐标与编号。无需发送拍摄位置或访问在线星表。对密集双星和边缘彗差另分组 |
| [亮星保护与等比例缩放](https://github.com/adrianranfft/StarBeautifier/blob/c6c4adce174994e687688c5dec7aab2da1665036/StarBeautifier.py#L741-L787) | 借鉴只保护径向轮廓能解释的亮度，不把整片星区圈进蒙版。亮度幂律会同时压暗弱星，不能直接替换控制半径的缩星。与现有形态学方法及 [Siril 的缩星流程](https://siril.org/tutorials/star-reduction/) 在相近总通量或相近半光径下分别比较，避免把变暗当成变小 |
| [按星等平滑筛选与缓存](https://github.com/adrianranfft/StarBeautifier/blob/c6c4adce174994e687688c5dec7aab2da1665036/StarBeautifier.py#L698-L735) | 未标定的照片用本图通量、峰值、形状和 [半光径](https://sep.readthedocs.io/en/stable/api/sep.flux_radius.html) 排序。不能把已拉伸 RGB 排名解释为物理星等。星点编号保持固定，记录缩星前后是否换了入选对象 |
| [颜色、三尺度扩散和边缘处理](https://github.com/adrianranfft/StarBeautifier/blob/c6c4adce174994e687688c5dec7aab2da1665036/StarBeautifier.py#L805-L881) | 测量半径决定光晕尺寸，有限范围内平滑归零。上游的核心窗口均色在饱和、彩边及拥挤星区有风险。先用 [SEP 环形测光与分割掩码](https://sep.readthedocs.io/en/stable/api/sep.sum_circann.html) 排除邻星，借鉴 [Photutils 的局部背景估计](https://photutils.readthedocs.io/en/3.1.1/api/photutils.background.LocalBackground.html)，在未饱和环带检验不同方向的颜色一致性。没有可靠样本就使用中性光，不能以星名补色 |

进入 P1 前先保存 P0 的同图精算、固定候选表、邻星与饱和标记、弱星峰值、通量、半光径、RGB 比例和耗时。以同一批输入比较上游原方法、现有方法和改进候选，分别给出密集和稀疏区的实拍原像素对照。没有目标星的图像作为误检对照。未经实测，不把这些候选的速度与画质写成产品承诺。

## 辉光范围改变时的局部计算

- [Getreuer 对离散余弦变换卷积的推导](https://www.ipol.im/pub/art/2013/87/article.pdf#page=9) 和 [公开实现说明](https://dev.ipol.im/~getreuer/code/doc/gaussian_20131215_doc/group__dct__gaussian.html) 解释了半像素对称边界和偶对称核可共用频率坐标。采用 [SciPy DCT-II](https://docs.scipy.org/doc/scipy/reference/generated/scipy.fft.dct.html)，用 [实数 FFT](https://docs.scipy.org/doc/scipy/reference/generated/scipy.fft.rfft.html) 取长为 2N 的折叠卷积核实部。没有复制上游 C 代码，也没有引入 FFTW 依赖。
- 本项目仍取原来两个各自截断到 4σ 的离散高斯核，按内外晕权重在频域相加。不能先把两个一维核加权再做外积，那会多出横纵交叉项。图像只做一次正变换和一次逆变换。核宽超过短边时累加折回的全部抽头。P0 仅用于可见区域。P1 自适应辉光在半径 ≥ 4 像素、单个双精度通道 ≤ 256 MiB 且最长边 ≤ 16384 时同样使用 DCT，正式输出逐通道双精度计算后保存 float32。保持原始宽高，不能简单补齐到快速变换尺寸，否则边界反射位置会改变。
- [PBRT 的相邻纹理层插值](https://www.pbr-book.org/3ed-2018/Texture/Image_Texture) 提供快速近似思路。星点峰值对核宽过于敏感，实拍强辉光从半径 8 和 16 推 12，即使按对数半径插值，亮星块偏差仍达 1387 / 65535。另一种先采样后扩散在实拍误差较小，纯色硬边压力样本在强度 5 时差到 19 码。均不用于此处。调整强度和调整范围必须区别对待。

## 合并手势与及时返回

[RawTherapee 的参数交换与预览循环](https://github.com/RawTherapee/RawTherapee/blob/dev/rtengine/improccoordinator.cc#L3236-L3308) 在取走一份参数后放锁处理，回来再检查新变化。[Adobe redrawDocument](https://developer.adobe.com/photoshop/uxp/2022/ps-reference/media/photoshopcore) 亦指出重绘可能低于控件输入频率。保留一帧在途和一个可替换末值，不排队计算每一个事件。即使软件层面无需等待，原生重绘依旧耗时。

后台的局部与完整数据借鉴 [HTTP 长轮询](https://www.rfc-editor.org/rfc/rfc6202#section-2) 和 Python [Condition.wait_for](https://docs.python.org/3/library/threading.html#threading.Condition.wait_for)。在原有鉴权状态请求里最多等 150 ms，局部、完成、失败、取消可提前返回。等待期间只持有独立条件变量，阻塞时条件锁也会释放。状态读取与文档操作分开，没有增加常驻连接、外部端口或常驻进程。

## GPU 连续计算与回传

依照 [NVIDIA 的传输建议](https://docs.nvidia.com/cuda/cuda-c-best-practices-guide/index.html#data-transfer-between-host-and-device) 一次上传选星结果，前后两次 [GaussianBlur](https://github.com/opencv/opencv/blob/5.0.0/modules/imgproc/src/smooth.dispatch.cpp) 与 addWeighted 都传 UMat。驻留批次仅在末尾下载一次。另测每轮回传。每轮以 [OpenCL finish](https://docs.opencv.org/4.13.0/dc/d83/group__core__opencl.html) 同步，分别记上传、计算、回传。每次换半径或形态学核可能重新编译。这里只测定常工作，首轮单列。

- 上述实拍星点，左上 (2420,1250)，1472×945，RGB float32。选星采用 glow_source(.2, 1, .1)，半径 r 和 3r 两次模糊按 65% 与 35% 合成。OpenCV 限 4 线程，现有分条 DCT 最多 6 工作线程。实际预览还要合成星点、传回、写入 PS。没有为此修改用户驱动、安装新依赖或占用 PS 接口。
- 在默认 r=12 上，OpenCV 三通道编译外晕失败，日志为共享内存 0x13110 超出 0xc000 字节。参照 [横向内核](https://github.com/opencv/opencv/blob/5.0.0/modules/imgproc/src/opencl/filterSepRow.cl) 和 [纵向内核](https://github.com/opencv/opencv/blob/5.0.0/modules/imgproc/src/opencl/filterSepCol.cl#L78)，改为 split 后各通道单独在 UMat 处理，再 merge。没有再次报错。UMat 仍允许内部回退，不能断言每个指令都在显卡运行。
- 本机 gpu19-chain-a/b/c.json。两次主体试验交换半径顺序，间隔重测当前算法。表格为每轮先去掉第一次后取中位数，单位 ms。形态学 129 / 54 次，r=4 两层光晕每轮 16 次，r=12 每轮 8 次。三通道 r=12 失败后测到的 172.5 ms 混合路径作废。驻留栏不含一次性上传、最终取回或 PS 传输。

| 任务 | 现有 CPU | UMat 每轮上传和取回 | UMat 已驻留 |
| --- | ---: | ---: | ---: |
| 亮度腐蚀半径 1 | 1.35 | 8.58 | 5.11 |
| 亮度腐蚀半径 5 | 2.26 | 9.44 | 6.25 |
| 光晕半径 4 三通道 | 40.4–41.6 | 24.4 / 25.3 | 12.7（先导轮） |
| 光晕半径 4 分通道 | 同上 | 30.1 / 30.1 | 22.1 / 22.2 |
| 光晕半径 12 分通道 | 25.2–27.1 | 38.5 / 37.1 | 27.1 / 26.1 |

初始化约 110–126 ms，r=12 分通道首轮含编译 805 ms，另一次已有缓存约 59 ms。后一次的热态上传、计算、回传分别为 3.2 / 28.9 / 5.2 ms。每个样本与正式算法比较，腐蚀逐值相同，光晕转 16 位至多差 1 码。默认半径下暂未抵消处理成本。小半径在 4 线程 OpenCV 基线下有优势，但同次 CPU DCT 约 25.4 ms，且不需要跨设备。先保留 CPU。

Windows 只监控当前测试进程。通过 [PDH](https://learn.microsoft.com/en-us/windows/win32/api/pdh/nf-pdh-pdhgetformattedcounterarrayw) 每约 70–100 ms 读取 GPU Engine 和 GPU Process Memory，按 [微软的最繁忙引擎口径](https://devblogs.microsoft.com/directx/gpus-in-the-task-manager/) 取同一 PID 的最高值。c 轮默认半径分通道回传块采到 4 点，峰值 63.6%，驻留块 3 点为 81.9%。三轮测试进程采样专用显存最高约 197 MiB，初始化后已有约 97 MiB。共享内存采样最高 74 MiB，进程累计工作集峰值约 383 MiB。采样会跨越相邻阶段，可能漏掉短峰值。不是整卡占用率或单个内核耗时。原始实验与简化复现脚本 gpu19-chain.py 保留在本机忽略目录。

## 快速图层生成的成本

同一张 6064×4040 实拍 RGB16，缩星 0.35、辉光 1/12，复用已有的浮点光场和形态学结果。参考 [NumPy 的输出数组约定](https://numpy.org/doc/stable/reference/ufuncs.html)、[线程安全说明](https://numpy.org/doc/stable/reference/thread_safety.html) 及 [OpenCV 通道转换](https://docs.opencv.org/4.x/d8/d01/group__imgproc__color__conversions.html)。每个 HTTP 条带内继续分为不超过约 13 万像素的独立工作区。在临时块上原位计算光晕，星点用已采用的 RGBA 转 RGB 操作，直接编码到各自的行。源、发光场与腐蚀缓存全程只读。

- joint-band-cpu19.json，四轮交错，生成整幅 16 位辉光层中位数 575→184 ms，最大缩星层 404→212 ms。仅采用原位运算和通道转换分别为 378 / 251 ms。各轮像素 SHA-256 一致。另有只读缓存、大条带、不整除行宽、稀疏和稠密共存等自动化用例。
- pair-joint-full19 / stripe-joint-full19，真实控制器和 HTTP，模拟 Photoshop，均使用 tools.p0_flow --glow --switch-tools --verify。第一次写完到两层都准备好 1940→1316 ms，第二次只更新辉光 892→583 ms，后台累计峰值工作集均约 2429 MiB。7 次改强度、切换卡片、查看原图及复制精算层没有额外像素传输。三张快速层和两次测试的末次结果摘要逐一相同。单组观测，不含实际画布。

### 传输与无损压缩对照

参考 [OpenEXR ZIP 预处理](https://github.com/AcademySoftwareFoundation/openexr/blob/main/src/lib/OpenEXRCore/internal_zip.c)、[Apache Parquet 的字节拆分](https://github.com/apache/parquet-format/blob/master/Encodings.md) 的高低字节分流思路。取同一张实拍的两个 RGB16 端点，每层 146,991,360 字节，每次切 329 行。逐带使用 zlib 1.3.1 级别 1，改变测试顺序共两遍，每块反向恢复逐值核对。只比较原始流和按字节平面拆开的流，未使用 EXR 预测器或引入文件格式。

- compression19.json。原始压缩后缩星 47.3 MB、光场 55.6 MB，单层编码耗时 1276–1408 ms。先拆分后分别 39.7、38.4 MB，编码 1056–1087 ms、解码和还原 500–523 ms。仅编码已慢于本机不压缩传完整层，未加入产品。没有测 UXP 解压，不能外推至所有编解码器。
- 保留现有精度、条带上限和顺序。复用正式结果的双请求读法，一块传送时打包下一块。服务端让短读在同一把锁内依次打包，处理作业占用时立即放弃快速图层。客户端核对长度、按行归位，出错或过期时收齐已发出的请求后再释放。稀疏增量涉及原始缓存的复用和退回整图，保留串行。
- basis-transfer19.json。真实后端、同一份预热结果、Node 24.14 各执行四次 366c0c6 与新读取函数，轮换先后次序，计到读入数组为止，计时后逐层核对 SHA-256。两层 1032→614 ms、单独辉光 477→283 ms，均取中位数。这里包含按块打包，不含 PS 操作。
- overlap-joint-full19.json，与 stripe-joint-full19.json 比较，控制器到真实 HTTP、模拟 PS 写回且含校验。首次精算写完到双层就绪 1316→922 ms，随后辉光刷新 583→411 ms。末次改动至局部写入 254 ms、全图 3144 ms。与最初的 pair-joint-full19 相比，输入、参数、3 张快速层、末次精算和传输字节数全部相同。无面板、无画布，不能当作可见延迟。

### 正式辉光的临时内存

`945a195` 沿用 [SciPy 轴向相关的整行缓冲](https://github.com/scipy/scipy/blob/v1.18.1/scipy/ndimage/src/ni_filters.c#L76-L122)、[输出数组](https://docs.scipy.org/doc/scipy/reference/generated/scipy.ndimage.gaussian_filter1d.html)、[重叠相加](https://docs.scipy.org/doc/scipy/reference/generated/scipy.signal.oaconvolve.html) 和[独立数组的并行约束](https://docs.scipy.org/doc/scipy/tutorial/thread_safety.html)。小核每个工作线程读写一组完整且互不相交的行或列，大核先做有独立存储的对称扩边。末次扩散的输出可直接落在本次选择后生成的临时像素上。不能把相机原片、输入图层或可复用的稀疏颜色表交给覆盖路径。两轴之间仍有同步，结束或中止后再释放内存。外晕比例 100% 时直接计算外层，0% 时只保留内层。

- sparse-glow22-fractions.json。在 6064×4040 RGB16 实拍星点上按默认值缩星 35%，用峰值大于 0.1 估算软阈值支撑。覆盖 0.84% 像素，却触及 6045 列、4037 行。按 σ=12 和 36 的矩形有限支撑向两轴扩张后，分别可影响 91.03% 和 99.99% 的位置。跳过整行或全空图块不太适合这个样本。此统计只看可能影响的范围，不估计人眼可见亮度。
- glow22-trial-stock / revised。原图中央 4000×2010 RGB，先用默认筛选取得浮点光源，单独进程各三轮正式扩散。r=12、外晕 35%，旧 `3444c83` 和新进程的峰值工作集约 566 / 474 MiB，浮点 SHA-256 相同，耗时中位 528 / 539 ms。按数组尺寸每少一份 RGB float32 就省 92 MiB，24 MP 同样的数组约 280 MiB，后者是容量换算。默认参数不宣称提速。
- glow22-trial-edge-only。相同预选光源，只看外晕 100%，新旧旧新、旧新新旧交替，中位 561→290 ms。glow22-trial-short 和 bothfft 另测半径 4 与 36，所有对照浮点摘要相同。耗时只包含扩散，不包括缩星、选择、颜色混合、HTTP 或画布。取消与重试由独立测试核对。

### 局部预览分条合成

`cb2b352`、`3bc5f14`。沿用快速图层的分块办法，仅限后台已验证为全不透明、只读且来源完全一致的上传。等收缩目标和光晕等邻域运算完整就绪，才将缩星、辉光混合和 16 位写出按行合在一起。每条约 13 万像素，50 万像素起至多四个线程。32 像素透明过渡永远以整个视口的外边界计算。中断不发布部分像素。没有增加长期缓存图，正式输出不走此路。

- radius25-profile-ab-final.json。3100×2020 实拍星点，缩星与辉光同时开，取原像素区 (985,625)–(2115,1395)，更换半径 14、10、13、14、15、16、17、18 px。旧用 `cb2b352`，旧新新旧、新旧旧新，每种 32 次。去掉准备光晕的时间后，合成和打包中位 24.36→17.37 ms，整个后台局部调用 58.01→51.72 ms。相同半径的全部 RGBA16 摘要逐一相同。计入了函数计时开销，没有计入传输、宿主或画布刷新。
- 另测缓存缩星图和扩大频域运算区域。前者在单轮观察中与分条相近，会多保留一张图。后者 24 次里 21 次预览摘要不同。两者都没有合入。另有独立测试覆盖非整除行、交叠的透明过渡、稠密与稀疏混合、取消后重试和无效来源。
