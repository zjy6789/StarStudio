"""Offline, original-pixel reduction scans. No Photoshop or local service."""
import json
from contextlib import ExitStack
import re
import shutil
from time import perf_counter
from weakref import ref

import numpy as np
import tifffile

from .cli_files import check_destination, InvalidInput, staging, star_input, UsageError
from .linear_preparation import fingerprint
from .stack_quality import file_sha256
from .star_parameters import SPEC, normalize_settings
from .star_processing import encode16, process_stars, processing_source, region_bounds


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
    def initial(tool):
        params = SPEC['tools'][tool]['parameters']
        return {k: v['initial'] for k, v in params.items() if 'initial' in v and args.command == 'process'}
    reduction = dict(enabled=True, **initial('reduction'))
    for key in ('radius', 'threshold', 'protect', 'dim', 'bright'):
        if getattr(args, key) is not None:
            reduction[key] = getattr(args, key)
    effects = dict(reduction=reduction)
    if args.glow is not None:
        effects['glow'] = dict(enabled=True, strength=args.glow, **initial('glow'))
        if args.glow_radius is not None:
            effects['glow']['radius'] = args.glow_radius
        for name, value in [('selection', args.selection), ('color', args.glow_color)]:
            if value is not None:
                effects['glow'].update(adaptive=1, **{name: value})
    elif any(v is not None for v in (args.glow_radius, args.selection, args.glow_color)):
        raise ValueError('辉光参数需要同时启用 --glow。')
    if args.command == 'process':
        if args.split_glow and args.glow is None:
            raise ValueError('单独输出辉光需要 --glow。')
        if args.strength is not None:
            reduction['strength'] = args.strength
        return [('stars', normalize_settings(effects), 0)]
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


def _outputs(rows):
    return ['original-crop.tif', 'comparison.tif', 'report.json'] + [
        row['id']+suffix for row in rows for suffix in ('.tif', '-crop.tif')]


def _baseline(folder, report, source):
    """Trust only the expected candidate names. Never follow paths in a report."""
    manifest = folder/'report.json'
    if (not manifest.is_file() or manifest.is_symlink() or manifest.stat().st_size > 2**20):
        raise InvalidInput('基准目录需要完整的 compare 报告。')
    try:
        prior = json.loads(manifest.read_text(encoding='utf8'))
        if (prior['schemaVersion'] != 1 or prior['command'] != 'compare' or prior['ok'] is not True
                or prior['encoding'] != report['encoding'] or prior['parameterVersion'] != report['parameterVersion']
                or prior['scope'] != 'full' or prior['inputHashes'] != [file_sha256(source)]
                or not re.fullmatch('[a-f0-9]{64}', prior['starCoreSha256'])
                or [(r['id'], r['settings']) for r in prior['runs']] != [(r['id'], r['settings']) for r in report['runs']]):
            raise InvalidInput('基准版本的输入文件、参数或候选顺序不一致。')
        files = {}
        for row in report['runs']:
            name = row['id']+'.tif'
            item = folder/name
            if not item.is_file() or item.is_symlink() or file_sha256(item) != prior['hashes'][name]:
                raise InvalidInput('基准全图缺失或校验失败。')
            with star_input(item) as (_, _, info):
                if any(info[k] != report['input'][k] for k in ('width', 'height', 'icc')):
                    raise InvalidInput('基准全图尺寸或颜色配置不一致。')
            files[name] = fingerprint(item)
        report['baseline'] = dict(starCoreSha256=prior['starCoreSha256'], layout=['baseline', 'current'],
                                  reportSha256=file_sha256(manifest))
        report['inputHashes'] = prior['inputHashes']
        return files
    except (KeyError, TypeError, json.JSONDecodeError, UnicodeDecodeError, tifffile.TiffFileError) as exc:
        raise InvalidInput('基准报告或全图不完整。') from exc


def _compare_versions(prior, files, folder, report, icc):
    left, top, right, bottom = report['box']
    w, h = right-left, bottom-top
    sheet = tifffile.memmap(folder/'version-comparison.tif', shape=(2*h, w*len(files), 3),
                            dtype=np.uint16, photometric='rgb', iccprofile=icc, metadata=None)
    try:
        for i, (name, revision) in enumerate(files.items()):
            with star_input(prior/name) as (old, _, _), star_input(folder/name) as (new, _, _):
                if old.shape != new.shape:
                    raise InvalidInput('基准全图尺寸已改变。')
                peak = total = changed = 0
                step = max(1, 1_000_000//old.shape[1])
                for y in range(0, old.shape[0], step):
                    delta = np.subtract(old[y:y+step], new[y:y+step], dtype=np.int32)
                    np.abs(delta, out=delta)
                    peak = max(peak, int(delta.max()))
                    total += int(delta.sum(dtype=np.int64))
                    changed += int(np.count_nonzero(delta))
                report['runs'][i]['difference16'] = dict(max=peak, mean=total/old.size, changedChannels=changed,
                                                         channels=int(old.size))
                for j, image in enumerate((old, new)):
                    sheet[j*h:(j+1)*h, i*w:(i+1)*w] = image[top:bottom, left:right]
            if fingerprint(prior/name) != revision:
                raise InvalidInput('对照期间基准图像已变化。')
        sheet.flush()
    finally:
        sheet._mmap.close()


def _render(images, runs, rows, box, scope, folder, icc, progress, *, encoding='black', split=False):
    """Visit each band once for the scan, sharing its bounded, disposable cache."""
    left, top, right, bottom = box
    h, w = images[0].shape[:2]
    x0, y0, x1, y1 = box if scope == 'offline-region' else (0, 0, w, h)
    # Include the same padding for the entire scan. A change of radius
    # must invalidate the target even when the outer region is unchanged.
    step = min(256, 1_500_000//w) if scope == 'offline-banded' else y1-y0
    targets = []
    try:
        if folder:
            for row in rows:
                targets.append(tifffile.memmap(folder/(row['id']+'.tif'), shape=(h, w, 3), dtype=np.uint16,
                                              photometric='rgb', iccprofile=icc, metadata=None))
            if split:
                targets.append(tifffile.memmap(folder/'glow.tif', shape=(h, w, 3), dtype=np.uint16,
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
                    processing_source(cache, (index, sx, sy, ex, ey), encoding=encoding)
                    start = perf_counter()
                    pixels = images[index][sy:ey, sx:ex].astype(np.float32)
                    pixels /= 65535
                    row['decodeMs'] += (perf_counter()-start)*1000
                stages = {'reduction': 'eroded', 'glow': 'halo'}
                old = {k: ref(cache[k][v]) for k, v in stages.items() if k in cache}
                start = perf_counter()
                light = np.empty_like(pixels) if split else None
                result, info = process_stars(pixels, settings, folder, cache=cache, encoding=encoding, glow_output=light)
                if 'selectedStars' in info:
                    row.update(selectedStars=info['selectedStars'], detectedStars=info['detectedStars'])
                row['computeMs'] += (perf_counter()-start)*1000
                row['bands'] += 1
                for key in old:
                    if key in cache and cache[key][stages[key]] is old[key]():
                        row['hits'][key] += 1
                start = perf_counter()
                area = result[y-sy:last-sy, x0-sx:x1-sx]
                if folder:
                    targets[i][y:last] = encode16(area)
                    if split:
                        targets[-1][y:last] = encode16(light[y-sy:last-sy, x0-sx:x1-sx])
                        del light
                else:
                    row['channelSum'] += float(np.sum(area, dtype=np.float64))
                row['outputMs'] += (perf_counter()-start)*1000
                del area, result
                if scope == 'offline-frame':
                    progress((i+1)*h, len(runs)*h)
            if scope != 'offline-frame':
                progress(last-y0, y1-y0)
        if folder and rows[0]['id'] == 'stars':
            for target in targets:
                target.flush()
        elif folder:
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
    split = args.command == 'process' and args.split_glow
    writing = args.command in ('process', 'compare')
    if not writing and args.full and args.crop:
        raise UsageError('请只选择 --full 或 --crop。')
    full = writing or args.full
    paths = [args.input] + ([] if writing else [args.second or args.input])
    if any(path.suffix.lower() not in ('.tif', '.tiff') or not path.is_file() for path in paths):
        raise InvalidInput('需要已显影的星点 TIFF 文件。')
    if writing:
        check_destination(args.output)
    rows = [dict(id=name, settings=params, input=index, bands=0, computeMs=0., decodeMs=0.,
                 outputMs=0., hits={'reduction': 0, 'glow': 0}, channelSum=0.) for name, params, index in runs]
    with ExitStack() as stack:
        versions = [fingerprint(p) for p in paths]
        try:
            allow = args.command == 'process' and args.allow_untagged
            opened = [stack.enter_context(star_input(p, allow_untagged=allow)) for p in paths]
        except (tifffile.TiffFileError, IndexError, KeyError) as exc:
            raise InvalidInput('无法读取 TIFF，文件格式无效。') from exc
        images = [v[0] for v in opened]
        pixels, icc, meta = opened[0]
        if not icc:
            report['warnings'].append('输入未嵌入 ICC，输出仍不指定色彩配置。')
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
        scope = 'offline-banded' if full else 'offline-region'
        if rows[0]['settings'].get('glow', {}).get('adaptive'):
            if not full:
                raise UsageError('自适应辉光需分析完整星场，请加 --full。')
            scope = 'offline-frame'
        elif args.glow is not None and rows[0]['settings']['glow']['radius']*3 >= 32:
            # Different FFT lengths can straddle a 16-bit rounding boundary.
            # Use the bridge's complete axes within the P0 memory budget.
            if full and pixels.shape[0]*pixels.shape[1] <= 25_000_000:
                scope = 'offline-frame'
            else:
                report['warnings'].append('大半径辉光采用分块 FFT，舍入到 RGB16 时可能与整图相差末位。')
        report.update(input=meta, encoding=args.encoding, box=list(box) if compare or not full else None,
                      runs=rows, scope='full' if full else 'crop', timingScope=scope)
        if writing:
            planned = _outputs(rows) if compare else ['stars.tif', 'report.json']
            if split:
                planned.insert(1, 'glow.tif')
                report['glowBlend'] = 'linearDodge' if args.encoding == 'gray' else 'screen'
            extra = 2*(len(rows)+1)*crop_pixels if compare else 0
            report.update(plannedOutputs=planned, pixelBytes=6*((len(rows)+int(split))*pixels.shape[0]*pixels.shape[1]+extra))
            if args.baseline:
                files = _baseline(args.baseline, report, args.input)
                report['pixelBytes'] += 12*len(rows)*crop_pixels
                report['plannedOutputs'].append('version-comparison.tif')
            if shutil.disk_usage(args.output.parent).free < report['pixelBytes']:
                raise OSError('输出空间不足。')
        elif args.second is None:
            report['warnings'].append('newSource 使用同文件的新映射和独立版本键。')
        if args.dry_run:
            return
        if 'inputHashes' not in report:
            hashes = {p: file_sha256(p) for p in dict.fromkeys(paths)}
            report['inputHashes'] = [hashes[p] for p in paths]
        folder = stack.enter_context(staging(args.output)) if writing else None
        start = perf_counter()
        _render(images, runs, rows, box, scope, folder, icc, progress, encoding=args.encoding, split=split)
        report['timings']['scanMs'] = round((perf_counter()-start)*1000, 3)
        if compare and args.baseline:
            start = perf_counter()
            _compare_versions(args.baseline, files, folder, report, icc)
            report['timings']['diffMs'] = round((perf_counter()-start)*1000, 3)
        if [fingerprint(p) for p in paths] != versions:
            raise OSError('输入文件在运行时发生变化。')
        for row in rows:
            for name in ('decodeMs', 'computeMs', 'outputMs'):
                row[name] = round(row[name], 3)
            if writing:
                row.pop('channelSum')
        report['cache'] = {r['id']: r['hits'] for r in rows}
        if folder:
            report['hashes'] = {name: file_sha256(folder/name) for name in report['plannedOutputs'] if name != 'report.json'}
            record = dict(report, ok=True, outputs=report['plannedOutputs'])
            (folder/'report.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf8')
    if writing:
        report['outputs'] = report['plannedOutputs']
