"""Offline enhancement. Never modify either source or overwrite existing results."""
import json
from time import perf_counter

import numpy as np
import tifffile

from .cli_files import TIFF, InvalidInput, UsageError, check_destination, staging, star_input
from .linear_preparation import fingerprint
from .sky_detail import enhance
from .stack_quality import file_sha256
from .star_processing import encode16


def run_detail(args, report, progress):
    if not 0 <= args.strength <= 1:
        raise UsageError('云气强度 --strength 需要在 0 到 1 之间。')
    check_destination(args.output)
    paths = [args.input, args.source]
    if any(p.suffix.lower() not in TIFF or not p.is_file() for p in paths):
        raise InvalidInput('底图和参考图均需为 16 位 RGB 无星 TIFF。')
    versions = [fingerprint(p) for p in paths]
    with star_input(args.input, allow_untagged=args.allow_untagged) as (base, icc, meta), \
            star_input(args.source, allow_untagged=True) as (reference, _, other):
        if not icc:
            report['warnings'].append('底图无嵌入 ICC，输出保留无配置状态。')
        if not other['icc'] or meta['icc'] != other['icc']:
            report['warnings'].append('参考图无 ICC 或与底图配置不同，仅使用相对明暗细节。')
        if args.aligned_only and base.shape != reference.shape:
            raise InvalidInput('无星图尺寸不符。请对齐或启用自动配准。')
        report.update(input=meta, reference=other, strength=args.strength, autoAlign=not args.aligned_only,
                      plannedOutputs=['enhanced.tif', 'report.json'])
        if args.dry_run:
            report['warnings'].append('仅检查输入格式，尚未核对像素配准。')
            return
        report['inputHashes'] = [file_sha256(p) for p in paths]
        start = perf_counter()
        data = base.astype('f4')
        data /= 65535
        result, stats = enhance(data, reference, args.strength, auto_align=not args.aligned_only,
                                progress=lambda f: progress(int(90*f), 100))
        del data
        stats['sourceICC'] = (other['icc'] or {}).get('name')
        report['alignment'] = stats
        report['timings']['computeMs'] = round((perf_counter()-start)*1000, 3)
        with staging(args.output) as folder:
            dest = folder/'enhanced.tif'
            output = tifffile.memmap(dest, shape=result.shape, dtype=np.uint16, photometric='rgb',
                                     metadata=None, iccprofile=icc)
            try:
                for y in range(0, len(output), 128):
                    output[y:y+128] = encode16(result[y:y+128])
                output.flush()
            finally:
                output._mmap.close()
            report['hashes'] = {'enhanced.tif': file_sha256(dest)}
            if versions != [fingerprint(p) for p in paths]:
                raise InvalidInput('底图或参考图已变动，请重新运行。')
            record = dict(report, ok=True, outputs=report['plannedOutputs'])
            (folder/'report.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf8')
    report['outputs'] = report['plannedOutputs']
    progress(100, 100)
