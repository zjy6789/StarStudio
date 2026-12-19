"""File entry for the same bounded-memory stacker used by the panel."""
import json
from pathlib import Path

from .cli_files import InvalidInput, UsageError, check_destination, staging, TIFF

MODES = ('mean', 'median', 'sigma', 'maximum', 'minimum')
FORMATS = ('dng', 'tiff32', 'tiff16', 'fits32', 'fits16')


def arguments(p, cmd):
    p.add_argument('input', type=Path, nargs='+', help='一组 RAW 或 TIFF 文件，或非递归文件夹')
    p.add_argument('--output', type=Path, required=True, help='全新结果目录')
    p.add_argument('--mode', choices=MODES, default='mean', help='默认均值。sigma 可排除偶发亮线')
    p.add_argument('--format', choices=FORMATS, help='RAW 默认 DNG，TIFF 默认浮点 TIFF')
    p.add_argument('--reference', type=Path, help='选定组内的基准文件，默认中间帧')
    p.add_argument('--align-ground', action='store_true', help='按地景特征校正三脚架轻微位移')
    p.add_argument('--ground-start', type=int, help='地景取样起点，自顶部量起 10 至 95，默认 70%%')
    if cmd == 'stack':
        p.add_argument('--siril', action='store_true', help='同时保存同向 32 位 Siril FITS。主格式为 fits32 时只写一份')
        p.add_argument('--landscape', action='store_true', help='天空对齐时排除固定地景特征')
        p.add_argument('--ground', type=Path, nargs='*', help='同时输出地景，省略路径则共用天空素材')
        p.add_argument('--ground-mode', choices=MODES[:3], help='双层地景均值、中位数或异常值剔除，默认均值')
    for kind, label in [('dark','暗场'),('flat','平场'),('bias','偏置场'),('darkflat','平暗场')]:
        p.add_argument('--'+kind, type=Path, nargs='+', help=label+'文件或文件夹')
    p.add_argument('--linear-tiff', action='store_true', help='校准用 TIFF 已线性显影并去除黑电平')


def _inputs(paths, lights=True):
    from .stack_io import RAW_EXTENSIONS, ordered_paths
    types = RAW_EXTENSIONS | TIFF
    files = []
    for path in paths:
        if path.is_dir():
            selected = [p for p in path.iterdir() if p.is_file() and p.suffix.lower() in types]
            if not selected:
                raise InvalidInput('所选目录没有 RAW 或 TIFF，仅读取当前层。')
            files.extend(selected)
        elif path.is_file() and path.suffix.lower() in types:
            files.append(path)
        else:
            raise InvalidInput('请选择现有 RAW 或 TIFF 文件或非空文件夹。')
    if not lights:
        return sorted({str(p.resolve()) for p in files})
    try:
        return ordered_paths(files)
    except ValueError as exc:
        raise InvalidInput('请至少选择两张不同的照片，不要混合 RAW 和 TIFF。') from exc


def run_stack(args, report, progress):
    from .calibration import selected_paths
    from .stacking import stack, selected_reference, FrameAlignmentError
    from .stack_io import RAW_EXTENSIONS
    from .stack_quality import file_sha256
    check_destination(args.output)
    sky = args.command == 'stack'
    paired = sky and args.ground is not None
    if sky and not paired and (args.align_ground or args.ground_start is not None or args.ground_mode):
        raise UsageError('需要同时输出地景时请添加 --ground。')
    if args.ground_start is not None and (not args.align_ground or not 10 <= args.ground_start <= 95):
        raise UsageError('地景起点需要 --align-ground 和 10 到 95 的整数百分比。')
    if args.darkflat and not args.flat:
        raise UsageError('平暗场需要同时提供平场。')
    paths = _inputs(args.input)
    try:
        reference = selected_reference(paths, str(args.reference) if args.reference else None)
    except ValueError as exc:
        raise InvalidInput('基准帧必须为所选照片之一。') from exc
    raw = Path(paths[0]).suffix.lower() in RAW_EXTENSIONS
    fmt = args.format or ('dng' if raw else 'tiff32')
    if sky and args.siril and fmt == 'fits16':
        raise UsageError('Siril 不能完整保留缩放的 16 位 FITS。请改用 fits32、DNG 或 TIFF。')
    suffix = 'dng' if fmt=='dng' else 'fit' if fmt.startswith('fits') else 'tif'
    main = ('sky.' if sky else 'ground.')+suffix
    names = [main, main+'.json', 'report.json']
    calibration = {k:_inputs(getattr(args,k),False) for k in ('dark','flat','bias','darkflat') if getattr(args,k)}
    req = dict(paths=paths, mode=args.mode, format=fmt, reference=paths[reference],
               target='both' if paired else 'sky' if sky else 'ground', qualityReport=True,
               landscape=sky and args.landscape, calibration=dict(calibration,linearTiff=args.linear_tiff))
    if sky and args.siril:
        req['siril'] = True
        if fmt != 'fits32':
            names.append('sky_Siril.fit')
        report['siril'] = dict(file=main if fmt == 'fits32' else 'sky_Siril.fit',format='fits32',rowOrder='BOTTOM-UP')
    terrain = []
    align = dict(alignGround=args.align_ground, groundStart=(args.ground_start or 70)/100)
    if paired:
        terrain = _inputs(args.ground) if args.ground else paths
        req['ground'] = dict(align, paths=terrain, mode=args.ground_mode or 'mean')
        if fmt != 'tiff32':
            names.append('StarStudio_sky_PS.tif')
        names.append('StarStudio_ground_PS.tif')
        report.update(groundFrames=len(terrain),groundMode=req['ground']['mode'])
    elif not sky:
        req.update(align)
    if calibration:
        try:
            selected_paths(calibration, paths+terrain)
        except ValueError as exc:
            raise InvalidInput(str(exc)) from exc
        if not args.linear_tiff and not raw:
            raise InvalidInput('请核实校准用 TIFF 已线性显影并去除黑电平后再指定 --linear-tiff。')
    report.update(target=req['target'], frames=len(paths), mode=args.mode, format=fmt,
                  referenceIndex=reference, plannedOutputs=names, calibration={k:len(v) for k,v in calibration.items()})
    if args.dry_run:
        report['warnings'].append('仅检查文件选择与参数，未解码像素、校验相机或验证配准。')
        return
    last = -1
    def update(f):
        nonlocal last
        percent = round(99*f)
        if percent > last:
            last = percent
            progress(percent, 100)
    with staging(args.output) as folder:
        req['output'] = str(folder/main)
        try:
            result = stack(req,folder,update,lambda _: None,photoshop=False)
        except FrameAlignmentError as exc:
            report['failedIndex'] = paths.index(exc.failed_file)
            raise InvalidInput('素材对齐失败。请检查 failedIndex 对应的照片、基准和取样范围。') from exc
        except ValueError as exc:
            # Calibration and alignment errors sometimes include local file names.
            for marker, reason in [('堆栈期间','处理时输入发生变化，请重新检查。'),('灰度 TIFF','请使用 RGB 或黑色为零的灰度 TIFF。'),
                                   ('地景','请核对地景尺寸、纹理和取样范围。'),
                                   ('尺寸','请核对素材尺寸和颜色空间。'),('磁盘空间','可用空间不足，请使用均值或更换输出位置。'),
                                   ('曝光','请核对亮场与暗场、平场与平暗场的曝光。'),('校准','请核对校准场格式及相机。'),
                                   ('星点','可靠星点不足，请更换基准或检查照片。')]:
                if marker in str(exc):
                    raise InvalidInput(reason) from exc
            raise
        for key in ['output','photoshopOutput']:
            result[key] = str(args.output.resolve()/Path(result[key]).name)
        if sky and args.siril:
            report['siril'] = result['siril']
        if paired:
            for key in ('sky','reference'):
                result['layers'][key] = str(args.output.resolve()/Path(result['layers'][key]).name)
            report['groundResampled'] = result['ground']['resampledFrames']
        elif not sky:
            report['groundResampled'] = result['resampledFrames']
        for r in (result, result.get('ground',{})):
            for warning in (r.get('calibration') or {}).get('warnings',[]):
                if warning not in report['warnings']:
                    report['warnings'].append(warning)
        for key in ('shape','coverageMin','coverageMax','encoding'):
            report[key] = result[key]
        report['timings']['computeAndSaveMs'] = round(result['seconds']*1000)
        result.pop('recordSHA256')
        result.pop('compositionPreview')
        (folder/(main+'.json')).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
        report['hashes'] = {n:file_sha256(folder/n) for n in names if n != 'report.json'}
        record = dict(report,ok=True,outputs=names)
        (folder/'report.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8')
    report['outputs'] = names
    progress(100,100)
