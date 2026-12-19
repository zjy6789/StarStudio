"""Version 1. Two TIFF inputs, named outputs, no programs or paths supplied by steps."""
from contextlib import ExitStack
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import shutil
from time import perf_counter

import numpy as np
import tifffile

from .algorithms import combine
from .cli_detail import run_detail
from .cli_files import InvalidInput, UsageError, check_destination, staging, star_input
from .cli_stars import center_box, run_scan
from .linear_preparation import fingerprint
from .paths import ROOT
from .stack_quality import file_sha256
from .star_processing import encode16


def _keys(obj, allowed):
    if not isinstance(obj, dict) or obj.keys()-set(allowed.split()):
        raise UsageError('工作流字段错误。允许的字段为 '+allowed+'。')


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise UsageError('工作流中同名字段重复。')
    return dict(pairs)


def _path(root, name):
    if not isinstance(name, str) or not name or '\x00' in name:
        raise UsageError('工作流需要指定文件名。')
    path = (root/name).resolve()
    if path.suffix.lower() not in ('.tif', '.tiff') or not path.is_file():
        raise InvalidInput('找不到工作流指定的 TIFF 素材。')
    return path


def _relative(path, folder):
    try:
        return Path(os.path.relpath(path, folder.resolve())).as_posix()
    except ValueError:  # Windows cannot express a relative path between volumes.
        return path.as_posix()


def _branch(root, options, kind, encoding, allow, source, output):
    from .cli import parser
    stars = kind == 'stars'
    _keys(options, 'strength dim bright radius threshold protect glow glowRadius glowColor selection splitGlow'
          if stars else 'mode strength source alignedOnly protectMask layers')
    argv = ['process' if stars else 'enhance', str(source), '--output', str(output)]
    if allow:
        argv.append('--allow-untagged')
    if stars:
        argv.extend(['--encoding', encoding])
    inputs = [source]
    for name, value in options.items():
        flag = '--'+''.join('-'+c.lower() if c.isupper() else c for c in name)
        if name in ('splitGlow', 'alignedOnly', 'layers'):
            if not isinstance(value, bool):
                raise UsageError(name+' 必须为布尔值。')
            if value:
                argv.append(flag)
        elif name in ('source','protectMask'):
            continue
        elif name == 'mode' and isinstance(value, str):
            argv.append('--mode='+value)
        elif name != 'mode' and type(value) in (int, float) and math.isfinite(value):
            argv.append(flag+'='+str(value))
        else:
            raise UsageError(name+' 参数类型或数值无效。')
    for name,flag in (('source','--source'),('protectMask','--protect-mask')):
        if name in options:
            inputs.append(_path(root, options[name]))
            argv.extend([flag, str(inputs[-1])])
            options[name] = _relative(inputs[-1], output)
    return parser().parse_args(argv), inputs


def _compose(sky, stars, glow, encoding, crop, dest=None):
    with ExitStack() as opened:
        def read(path):
            return opened.enter_context(star_input(path, allow_untagged=True))[:2]
        base, profile = read(sky)
        st, other = read(stars)
        if st.shape != base.shape or profile != other:
            raise InvalidInput('合成图层的尺寸、位深和嵌入颜色配置必须相同。')
        light = None
        if glow:
            light, icc = read(glow)
            if light.shape != st.shape or icc != profile:
                raise InvalidInput('辉光层与星点层不匹配。')
        x0, y0, x1, y1 = crop
        view = np.empty((y1-y0, x1-x0, 3), 'u2')
        clipped = 0
        gray = encoding == 'gray'
        if dest:
            output = tifffile.memmap(dest, shape=st.shape, dtype=np.uint16, photometric='rgb',
                                     iccprofile=profile, metadata=None)
            opened.callback(output._mmap.close)
            if gray:
                full = tifffile.memmap(dest.with_name(dest.stem+'-range.tif'), shape=st.shape,
                                       dtype=np.float32, photometric='rgb', iccprofile=profile, metadata=None)
                opened.callback(full._mmap.close)
        start, end = (0, len(st)) if dest else (y0, y1)
        for y in range(start, end, 128):
            stop = min(y+128, end)
            b = base[y:stop].astype('f4')
            s = st[y:stop].astype('f4')
            if gray:
                # Sum exact integer samples first. Preserve negative corrections and over-range values.
                if light is not None:
                    s += light[y:stop]
                merged = (b+2*s-65535)/65535
                if dest:
                    full[y:stop] = merged
                clipped += int(np.count_nonzero((merged < 0) | (merged > 1)))
                np.clip(merged, 0., 1., out=merged)
            else:
                s /= 65535
                if light is not None:
                    s = combine(s, light[y:stop].astype('f4')/65535)
                merged = combine(b/65535, s)
            result = encode16(merged)
            if dest:
                output[y:stop] = result
            top, bottom = max(y0, y), min(y1, stop)
            if bottom > top:
                view[top-y0:bottom-y0] = result[top-y:bottom-y, x0:x1]
        if dest:
            output.flush()
            if gray:
                full.flush()
        return view, clipped


def _reuse(previous, branch, expected, folder):
    # Derive every path from the current plan. Only copy verified regular files.
    if not previous:
        return None
    old = previous/branch
    try:
        if not old.is_dir() or old.resolve() != previous/branch:
            return None
        report = old/'report.json'
        if report.is_symlink() or report.stat().st_size > 1_000_000:
            return None
        record = json.loads(report.read_text(encoding='utf8'))
        if (not isinstance(record, dict) or record.get('workflowKey') != branch or record.get('ok') is not True
                or not isinstance(record.get('warnings'), list) or not all(isinstance(s, str) for s in record['warnings'])):
            return None
        hashes = record.get('hashes')
        if not isinstance(hashes, dict) or set(hashes) != set(expected)-{'report.json'}:
            return None
        for name in hashes:
            path = old/name
            if not path.is_file() or path.is_symlink() or file_sha256(path) != hashes[name]:
                return None
    except (OSError, ValueError, RecursionError):
        return None
    folder.mkdir()
    for name in hashes:
        shutil.copyfile(old/name, folder/name)
        if file_sha256(folder/name) != hashes[name]:
            raise InvalidInput('复用文件已变化，请取消 --reuse 后重试。')
    return record


def run_workflow(args, report, progress):
    check_destination(args.output)
    if args.input.suffix.lower() != '.json' or not args.input.is_file() or args.input.stat().st_size > 1_000_000:
        raise UsageError('请指定小于 1 MB 的工作流 JSON 文件。')
    try:
        spec = json.loads(args.input.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
    except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise UsageError('工作流必须为有效 UTF-8 JSON。') from exc
    _keys(spec, 'version sky stars encoding allowUntagged variants crop')
    rows, encoding, allow = spec.get('variants'), spec.get('encoding'), spec.get('allowUntagged', False)
    if (type(spec.get('version')) is not int or spec['version'] != 1 or not isinstance(allow, bool)
            or encoding not in ('black', 'gray') or not isinstance(rows, list) or not 1 <= len(rows) <= 12):
        raise UsageError('需要 version 1、encoding black 或 gray、1 到 12 组 variants。')
    root = args.input.resolve().parent
    source = {kind: _path(root, spec.get(kind)) for kind in ('sky', 'stars')}
    if source['sky'].samefile(source['stars']):
        raise InvalidInput('底图和星点不能使用同一文件。')
    previous = args.reuse.resolve() if args.reuse else None
    if previous and not previous.is_dir():
        raise InvalidInput('找不到要复用的结果目录。')
    versions = {p: fingerprint(p) for p in source.values()}
    with star_input(source['sky'], allow_untagged=allow) as (b, icc, _), \
            star_input(source['stars'], allow_untagged=allow) as (s, profile, _):
        if b.shape != s.shape or profile != icc:
            raise InvalidInput('底图与星点尺寸或 ICC 不匹配，请先在同一工程导出。')
        if not icc:
            report['warnings'].append('两图均无 ICC。请确认它们来自相同的颜色空间。')
        shape = b.shape
        crop = spec.get('crop')
        if crop is not None and (not isinstance(crop, list) or len(crop) != 4 or any(type(i) is not int for i in crop)):
            raise UsageError('crop 需要四个整数，依次为左、上、宽、高。')
        try:
            box = center_box(shape, crop)
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
    if (box[2]-box[0])*(box[3]-box[1])*(len(rows)+1) > 16_000_000:
        raise UsageError('请缩小局部对照区域。')
    report.update(workflowVersion=1, encoding=encoding, variants=[], branches={}, box=list(box),
                  cache=dict(reused=0, computed=0), plannedOutputs=['workflow.json','comparison.tif','report.json'])
    tasks, hashes = {}, {}
    report['skyCoreSha256'] = sha256(b''.join((ROOT/'backend'/f).read_bytes() for f in
                                              ('sky_signal.py', 'sky_detail.py', 'cli_detail.py'))).hexdigest()

    def identify(path):
        if path not in hashes:
            hashes[path] = file_sha256(path)
        return hashes[path]

    for index, row in enumerate(rows, 1):
        _keys(row, 'sky stars')
        if not row:
            raise UsageError('每组候选至少指定一个处理分支。')
        entry = dict(composite=f'v{index:02}.tif', sky=None, stars=None, glow=None)
        report['plannedOutputs'].append(entry['composite'])
        if encoding == 'gray':
            entry['fullRange'] = f'v{index:02}-range.tif'
            report['plannedOutputs'].append(entry['fullRange'])
        for kind, options in row.items():
            command, inputs = _branch(root, options, kind, encoding, allow, source[kind], args.output)
            for path in inputs:
                versions.setdefault(path, fingerprint(path))
            command.dry_run = True
            action = run_scan if kind == 'stars' else run_detail
            check = dict(warnings=[], timings={}, cache={})
            action(command, check, lambda *_: None)
            if args.dry_run:
                report['warnings'].extend(x for x in check['warnings'] if x not in report['warnings'])
            inputs_id = [identify(p) for p in inputs]
            key = [report['coreVersion'], report['starCoreSha256' if kind == 'stars' else 'skyCoreSha256'],
                   kind, encoding, inputs_id,
                   {k: v for k, v in options.items() if k not in ('source','protectMask')}]
            branch = kind+'-'+sha256(json.dumps(key, sort_keys=True).encode('utf8')).hexdigest()[:20]
            if branch not in tasks:
                tasks[branch] = (action, command, check['plannedOutputs'])
                report['plannedOutputs'].extend(branch+'/'+p for p in check['plannedOutputs'])
            entry[kind] = branch+('/stars.tif' if kind == 'stars' else '/enhanced.tif')
            if 'glow.tif' in check['plannedOutputs']:
                entry['glow'] = branch+'/glow.tif'
        report['variants'].append(entry)
    report['inputHashes'] = {role: identify(path) for role, path in source.items()}
    copies = len(rows)*(3 if encoding == 'gray' else 1)
    copies += sum(name.endswith('.tif') for _, _, names in tasks.values() for name in names)
    required = copies*math.prod(shape)*2 + (box[2]-box[0])*(box[3]-box[1])*(len(rows)+1)*6
    report['estimatedPixelBytes'] = required
    if shutil.disk_usage(args.output.parent).free < required:
        raise OSError('可用磁盘空间不足。')
    if args.dry_run:
        if any(fingerprint(path) != version for path, version in versions.items()):
            raise InvalidInput('检查期间输入文件已变化，请重新检查。')
        return
    spec.update({kind: _relative(path, args.output) for kind, path in source.items()})
    with staging(args.output) as folder:
        total = len(tasks)+len(rows)
        for i, (branch, (action, command, expected)) in enumerate(tasks.items()):
            report['step'] = branch
            started = perf_counter()
            command.output, command.dry_run = folder/branch, False
            record = _reuse(previous, branch, expected, command.output)
            reused = record is not None
            if not reused:
                record = dict(ok=True, workflowKey=branch, coreVersion=report['coreVersion'], warnings=[],
                              timings={}, cache={}, command=command.command)
                action(command, record, lambda *_: None)
            report['warnings'].extend(x for x in record['warnings'] if x not in report['warnings'])
            (command.output/'report.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf8')
            report['cache']['reused' if reused else 'computed'] += 1
            report['branches'][branch] = dict(reused=reused, ms=round((perf_counter()-started)*1000, 2),
                                               report=branch+'/report.json')
            progress(i+1, total)
        views = [_compose(source['sky'], source['stars'], None, encoding, box)[0]]
        for i, entry in enumerate(report['variants']):
            report['step'] = entry['composite']
            sky = folder/entry['sky'] if entry['sky'] else source['sky']
            stars = folder/entry['stars'] if entry['stars'] else source['stars']
            light = folder/entry['glow'] if entry['glow'] else None
            view, clipped = _compose(sky, stars, light, encoding, box, folder/entry['composite'])
            entry['clippedChannels'] = clipped
            if clipped:
                report['warnings'].append(entry['composite']+' 灰底线性光合成超出显示范围，未裁切数值保存在 '+entry['fullRange']+'。')
            views.append(view)
            progress(len(tasks)+i+1, total)
        tifffile.imwrite(folder/'comparison.tif', np.concatenate(views, axis=1), photometric='rgb',
                         metadata=None, iccprofile=icc)
        (folder/'workflow.json').write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding='utf8')
        if any(fingerprint(path) != version for path, version in versions.items()):
            raise InvalidInput('处理期间输入文件已变化，已取消输出。')
        report.pop('step')
        final = dict(report, ok=True, outputs=report['plannedOutputs'])
        (folder/'report.json').write_text(json.dumps(final, ensure_ascii=False, indent=2), encoding='utf8')
    report['outputs'] = report['plannedOutputs']
