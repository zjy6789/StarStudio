"""Offline enhancement. Never modify either source or overwrite existing results."""
from contextlib import nullcontext
import json
from time import perf_counter

import numpy as np
import tifffile

from .cli_files import TIFF, InvalidInput, UsageError, check_destination, staging, star_input
from .linear_preparation import fingerprint
from .sky_detail import linear_light_bands
from .sky_signal import local_enhance, reference_enhance
from .stack_quality import file_sha256
from .star_processing import encode16


def read_protection(path, shape):
    with tifffile.TiffFile(path) as file:
        if len(file.pages) != 1:
            raise InvalidInput('保护蒙版必须是单页灰度 TIFF。')
        page = file.pages[0]
        if (page.shape != shape or page.photometric != tifffile.PHOTOMETRIC.MINISBLACK
                or page.tags.valueof(274,1) != 1 or 330 in page.tags or 37724 in page.tags
                or page.dtype not in (np.uint8, np.uint16, np.float32)):
            raise InvalidInput('保护蒙版需要和底图同尺寸、正向、黑为 0 的单层 8/16 位或浮点 32 位灰度 TIFF。')
        try:
            data = page.asarray().astype('f4',copy=False)
        except (ValueError, KeyError) as exc:
            raise InvalidInput('无法解码保护蒙版。请另存为未压缩的灰度 TIFF。') from exc
        if page.dtype != np.float32:
            data /= np.iinfo(page.dtype).max
        if not 0 <= data.min() <= data.max() <= 1:
            raise InvalidInput('保护蒙版的浮点数值需要在 0 到 1 之间。')
        return data[...,None], dict(whiteMeans='protect', dtype=page.dtype.name,
                                    coverage=round(float(data.mean(dtype='f8')),6))


def run_detail(args, report, progress):
    if not 0 <= args.strength <= 1:
        raise UsageError('云气强度 --strength 需要在 0 到 1 之间。')
    external = args.source is not None
    luminance = args.mode in ('milkyway','siril')
    if not external and (args.mode == 'siril' or args.aligned_only):
        raise UsageError('旧 siril 模式和 --aligned-only 均需要 --source。')
    check_destination(args.output)
    paths = [args.input, args.source] if external else [args.input]
    if any(p.suffix.lower() not in TIFF or not p.is_file() for p in paths):
        raise InvalidInput('底图和参考图均需为 16 位 RGB 无星 TIFF。')
    if args.protect_mask:
        if args.protect_mask.suffix.lower() not in TIFF or not args.protect_mask.is_file():
            raise InvalidInput('请指定可读取的灰度 TIFF 保护蒙版。')
        paths.append(args.protect_mask)
    versions = [fingerprint(p) for p in paths]
    extra = star_input(args.source, allow_untagged=True) if external else nullcontext((None, None, None))
    with star_input(args.input, allow_untagged=args.allow_untagged) as (base, icc, meta), extra as (reference, _, other):
        if not icc:
            report['warnings'].append('底图无嵌入 ICC，输出保留无配置状态。')
        if external and (not other['icc'] or meta['icc'] != other['icc']):
            report['warnings'].append('参考图无 ICC 或与底图配置不同，'+
                                      ('仅使用相对明暗细节。' if luminance else '仅参考局部色差，请检查作用范围。'))
        if external and min(*base.shape[:2], *reference.shape[:2]) < 192:
            raise InvalidInput('图像太小，无法可靠配准。短边至少需要 192 像素。')
        if args.aligned_only and base.shape != reference.shape:
            raise InvalidInput('无星图尺寸不符。请对齐或启用自动配准。')
        protection = None
        if args.protect_mask:
            protection, report['protection'] = read_protection(args.protect_mask, base.shape[:2])
        report.update(input=meta, mode=args.mode, reference=other, strength=args.strength, autoAlign=external and not args.aligned_only,
                      plannedOutputs=['enhanced.tif', 'report.json'])
        layers = {} if args.layers else None
        if args.layers:
            roles = ['structure','texture'] if luminance else [args.mode]
            report['layers'] = dict(blend='linearLight', opacity=args.strength, bottomToTop=roles)
            report['plannedOutputs'].extend(role+'.tif' for role in roles)
        if not external or not luminance:
            if min(base.shape[:2]) < 128:
                raise InvalidInput('直接增强需要短边至少 128 像素。')
            report['plannedOutputs'].append('weights.tif')
            report['warnings'].append('请检查 weights.tif，局部对比可能来自地景或灯光。可用 --protect-mask 排除地景。')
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
        options = dict(progress=update, layers=layers, protection=protection)
        if external:
            result, weights, details = reference_enhance(data, reference, args.mode, args.strength,
                                                         auto_align=not args.aligned_only, **options)
            details['alignment']['sourceICC'] = (other['icc'] or {}).get('name')
            report.update(details)
        else:
            result, weights, report['signal'] = local_enhance(data, args.mode, args.strength, **options)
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
            if weights is not None:
                path = folder/'weights.tif'
                tifffile.imwrite(path, encode16(weights), photometric='minisblack', metadata=None)
                report['hashes'][path.name] = file_sha256(path)
            if versions != [fingerprint(p) for p in paths]:
                raise InvalidInput('底图、参考图或保护蒙版已变动，请重新运行。')
            record = dict(report, ok=True, outputs=report['plannedOutputs'])
            (folder/'report.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf8')
    report['outputs'] = report['plannedOutputs']
    progress(100, 100)
