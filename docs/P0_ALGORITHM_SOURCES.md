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
