"""Offline enhancement. Never modify either source or overwrite existing results."""
from contextlib import nullcontext
import json
from time import perf_counter

import numpy as np
import tifffile

from .cli_files import TIFF, InvalidInput, UsageError, check_destination, staging, star_input
from .linear_preparation import fingerprint
from .sky_detail import enhance, linear_light_bands
from .sky_signal import local_enhance
from .stack_quality import file_sha256
from .star_processing import encode16


def run_detail(args, report, progress):
    if not 0 <= args.strength <= 1:
        raise UsageError('云气强度 --strength 需要在 0 到 1 之间。')
    external = args.mode == 'siril'
    if external != bool(args.source) or not external and args.aligned_only:
        raise UsageError('仅 siril 模式需要 --source，可加 --aligned-only。直接增强请省略这两个参数。')
    check_destination(args.output)
    paths = [args.input, args.source] if external else [args.input]
    if any(p.suffix.lower() not in TIFF or not p.is_file() for p in paths):
        raise InvalidInput('底图和参考图均需为 16 位 RGB 无星 TIFF。')
    versions = [fingerprint(p) for p in paths]
    extra = star_input(args.source, allow_untagged=True) if external else nullcontext((None, None, None))
    with star_input(args.input, allow_untagged=args.allow_untagged) as (base, icc, meta), extra as (reference, _, other):
        if not icc:
            report['warnings'].append('底图无嵌入 ICC，输出保留无配置状态。')
        if external and (not other['icc'] or meta['icc'] != other['icc']):
            report['warnings'].append('参考图无 ICC 或与底图配置不同，仅使用相对明暗细节。')
        if args.aligned_only and base.shape != reference.shape:
            raise InvalidInput('无星图尺寸不符。请对齐或启用自动配准。')
        report.update(input=meta, mode=args.mode, reference=other, strength=args.strength, autoAlign=external and not args.aligned_only,
                      plannedOutputs=['enhanced.tif', 'report.json'])
        layers = {} if args.layers else None
        if args.layers:
            roles = ['structure','texture'] if args.mode in ('siril','milkyway') else [args.mode]
            report['layers'] = dict(blend='linearLight', opacity=args.strength, bottomToTop=roles)
            report['plannedOutputs'].extend(role+'.tif' for role in roles)
        if not external:
            if min(base.shape[:2]) < 128:
                raise InvalidInput('直接增强需要短边至少 128 像素。')
            report['plannedOutputs'].append('weights.tif')
            report['warnings'].append('作用范围只代表局部对比，不能据此判定星云或气辉。请检查地景、灯光和背景噪声。')
        if args.dry_run:
            if external:
                report['warnings'].append('仅检查输入格式，尚未核对像素配准。')
            return
        report['inputHashes'] = [file_sha256(p) for p in paths]
        start = perf_counter()
        data = base.astype('f4')
        data /= 65535
        def update(f):
            progress(int(90*f), 100)
        if external:
            result, stats = enhance(data, reference, args.strength, auto_align=not args.aligned_only, progress=update, layers=layers)
            stats['sourceICC'] = (other['icc'] or {}).get('name')
            report['alignment'] = stats
        else:
            result, weights, report['signal'] = local_enhance(data, args.mode, args.strength, progress=update, layers=layers)
        report['timings']['computeMs'] = round((perf_counter()-start)*1000, 3)
        with staging(args.output) as folder:
            report['hashes'] = {}
            def save(name, bands):
                dest = folder/name
                output = tifffile.memmap(dest, shape=data.shape, dtype=np.uint16, photometric='rgb',
                                         metadata=None, iccprofile=icc)
                try:
                    for y, band in bands:
                        output[y:y+len(band)] = band
                    output.flush()
                finally:
                    output._mmap.close()
                report['hashes'][name] = file_sha256(dest)
            save('enhanced.tif', ((y, encode16(result[y:y+128])) for y in range(0, len(result), 128)))
            del result
            for role, field in (layers or {}).items():
                save(role+'.tif', linear_light_bands(data, role, field))
            if not external:
                path = folder/'weights.tif'
                tifffile.imwrite(path, encode16(weights), photometric='minisblack', metadata=None)
                report['hashes'][path.name] = file_sha256(path)
            if versions != [fingerprint(p) for p in paths]:
                raise InvalidInput('底图或参考图已变动，请重新运行。')
            record = dict(report, ok=True, outputs=report['plannedOutputs'])
            (folder/'report.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf8')
    report['outputs'] = report['plannedOutputs']
    progress(100, 100)
