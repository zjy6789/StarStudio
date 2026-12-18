"""Offline, original-pixel reduction scans. No Photoshop or local service."""
import json
from contextlib import ExitStack
import shutil
from time import perf_counter
from weakref import ref

import numpy as np
import tifffile

from .cli_files import check_destination, InvalidInput, staging, star_input, UsageError
from .linear_preparation import fingerprint
from .stack_quality import file_sha256
from .star_parameters import normalize_settings
from .star_processing import process_stars, processing_source, region_bounds


def center_box(shape, crop):
    h, w = shape[:2]
    if crop:
        left, top, width, height = crop
    else:
        width, height = min(512, w), min(512, h)
        left, top = (w-width)//2, (h-height)//2
    box = left, top, left+width, top+height
    region_bounds(shape, box, {})
    return box


def scan_settings(args):
    reduction = dict(enabled=True)
    for key in ('radius', 'threshold', 'protect'):
        if getattr(args, key) is not None:
            reduction[key] = getattr(args, key)
    effects = dict(reduction=reduction)
    if args.glow is not None:
        effects['glow'] = dict(enabled=True, strength=args.glow)
        if args.glow_radius is not None:
            effects['glow']['radius'] = args.glow_radius
    elif args.glow_radius is not None:
        raise ValueError('--glow-radius 需要同时启用 --glow。')
    if args.command == 'compare':
        if not 1 <= len(args.strengths) <= 12:
            raise ValueError('每次对照可生成 1–12 个候选。')
        runs = []
        for i, strength in enumerate(args.strengths, 1):
            reduction['strength'] = strength
            runs.append((f'v{i:02}', normalize_settings(effects), 0))
        return runs
    base = normalize_settings(effects)
    changed = normalize_settings(effects)
    changed['reduction']['strength'] = .7
    radius = normalize_settings(changed)
    radius['reduction']['radius'] = 1.5 if radius['reduction']['radius'] != 1.5 else 1.
    return [('cold', base, 0), ('repeat', base, 0), ('strength', changed, 0),
            ('radius', radius, 0), ('newSource', radius, 1)]


def encode16(image):
    """Use the same rounding as the UXP RGB16 writer."""
    values = image.astype(np.float64)
    values *= 65535
    values += .5
    return values.astype(np.uint16)


def _outputs(rows):
    return ['original-crop.tif', 'comparison.tif', 'report.json'] + [
        row['id']+suffix for row in rows for suffix in ('.tif', '-crop.tif')]


def _render(images, runs, rows, box, full, folder, icc, progress):
    """Visit each band once for the scan, sharing its bounded, disposable cache."""
    left, top, right, bottom = box
    h, w = images[0].shape[:2]
    x0, y0, x1, y1 = (0, 0, w, h) if full else box
    # Include the same padding for the entire scan. A change of radius
    # must invalidate the target even when the outer region is unchanged.
    step = max(1, min(256, 1_500_000//(x1-x0))) if full else y1-y0
    targets = []
    try:
        if folder:
            for row in rows:
                targets.append(tifffile.memmap(folder/(row['id']+'.tif'), shape=(h, w, 3), dtype=np.uint16,
                                              photometric='rgb', iccprofile=icc, metadata=None))
        for y in range(y0, y1, step):
            last = min(y1, y+step)
            bounds = [region_bounds((h, w), (x0, y, x1, last), params) for _, params, _ in runs]
            sx, sy = min(a[0] for a in bounds), min(a[1] for a in bounds)
            ex, ey = max(a[2] for a in bounds), max(a[3] for a in bounds)
            source = None
            cache = {}
            for i, ((name, settings, index), row) in enumerate(zip(runs, rows)):
                if index != source:
                    source = index
                    processing_source(cache, (index, sx, sy, ex, ey))
                    start = perf_counter()
                    pixels = images[index][sy:ey, sx:ex].astype(np.float32)/65535
                    row['decodeMs'] += (perf_counter()-start)*1000
                stages = {'reduction': 'eroded', 'glow': 'halo'}
                old = {k: ref(cache[k][v]) for k, v in stages.items() if k in cache}
                start = perf_counter()
                result, _ = process_stars(pixels, settings, folder, cache=cache)
                row['computeMs'] += (perf_counter()-start)*1000
                row['bands'] += 1
                for key in old:
                    if key in cache and cache[key][stages[key]] is old[key]():
                        row['hits'][key] += 1
                start = perf_counter()
                area = result[y-sy:last-sy, x0-sx:x1-sx]
                if folder:
                    targets[i][y:last] = encode16(area)
                else:
                    row['channelSum'] += float(np.sum(area, dtype=np.float64))
                row['outputMs'] += (perf_counter()-start)*1000
                del area, result
            progress(last-y0, y1-y0)
        if folder:
            crop = np.s_[top:bottom, left:right]
            views = [images[0][crop]]
            tifffile.imwrite(folder/'original-crop.tif', views[0], photometric='rgb', iccprofile=icc, metadata=None)
            for target, row in zip(targets, rows):
                target.flush()
                views.append(target[crop])
                tifffile.imwrite(folder/(row['id']+'-crop.tif'), views[-1], photometric='rgb',
                                 iccprofile=icc, metadata=None)
            tifffile.imwrite(folder/'comparison.tif', np.concatenate(views, axis=1),
                             photometric='rgb', iccprofile=icc, metadata=None)
    finally:
        for target in targets:
            target._mmap.close()


def run_scan(args, report, progress):
    try:
        runs = scan_settings(args)
    except ValueError as e:
        raise UsageError(str(e)) from e
    compare = args.command == 'compare'
    if not compare and args.full and args.crop:
        raise UsageError('请只选择 --full 或 --crop。')
    full = compare or args.full
    paths = [args.input] + ([] if compare else [args.second or args.input])
    if any(path.suffix.lower() not in ('.tif', '.tiff') or not path.is_file() for path in paths):
        raise InvalidInput('需要已显影的黑底星点 TIFF 文件。')
    if compare:
        check_destination(args.output)
    rows = [dict(id=name, settings=params, input=index, bands=0, computeMs=0., decodeMs=0.,
                 outputMs=0., hits={'reduction': 0, 'glow': 0}, channelSum=0.) for name, params, index in runs]
    with ExitStack() as stack:
        versions = [fingerprint(p) for p in paths]
        try:
            opened = [stack.enter_context(star_input(p)) for p in paths]
        except (tifffile.TiffFileError, IndexError, KeyError) as exc:
            raise InvalidInput('无法读取 TIFF，文件格式无效。') from exc
        images = [v[0] for v in opened]
        pixels, icc, meta = opened[0]
        if any(im.shape != pixels.shape or profile != icc for im, profile, _ in opened):
            raise InvalidInput('基准输入的尺寸和颜色配置必须一致。')
        try:
            box = center_box(pixels.shape, args.crop)
        except ValueError as e:
            raise UsageError(str(e)) from e
        left, top, right, bottom = box
        crop_pixels = (right-left)*(bottom-top)
        if crop_pixels*(len(runs)+1 if compare else 1) > 16_000_000:
            raise UsageError('请缩小裁切范围或减少对照数量。')
        report.update(input=meta, encoding='black', box=list(box) if compare or not full else None,
                      runs=rows, scope='full' if full else 'crop',
                      timingScope='offline-banded' if full else 'offline-region')
        if args.glow is not None and rows[0]['settings']['glow']['radius']*3 >= 32:
            report['warnings'].append('大半径辉光采用分块 FFT，舍入到 RGB16 时可能与整图相差末位。')
        if compare:
            report.update(plannedOutputs=_outputs(rows), pixelBytes=6*(len(rows)*pixels.shape[0]*pixels.shape[1]
                                                                      +2*(len(rows)+1)*crop_pixels))
            if shutil.disk_usage(args.output.parent).free < report['pixelBytes']:
                raise OSError('输出空间不足。')
        elif args.second is None:
            report['warnings'].append('newSource 使用同文件的新映射和独立版本键。')
        if args.dry_run:
            return
        hashes = {p: file_sha256(p) for p in dict.fromkeys(paths)}
        report['inputHashes'] = [hashes[p] for p in paths]
        folder = stack.enter_context(staging(args.output)) if compare else None
        start = perf_counter()
        _render(images, runs, rows, box, full, folder, icc, progress)
        report['timings']['scanMs'] = round((perf_counter()-start)*1000, 3)
        if [fingerprint(p) for p in paths] != versions:
            raise OSError('输入文件在运行时发生变化。')
        for row in rows:
            for name in ('decodeMs', 'computeMs', 'outputMs'):
                row[name] = round(row[name], 3)
            if compare:
                row.pop('channelSum')
        report['cache'] = {r['id']: r['hits'] for r in rows}
        if folder:
            report['hashes'] = {name: file_sha256(folder/name) for name in _outputs(rows) if name != 'report.json'}
            record = dict(report, ok=True, outputs=_outputs(rows))
            (folder/'report.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf8')
    if compare:
        report['outputs'] = _outputs(rows)
