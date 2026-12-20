"""File entry for the panel's StarNet separation and layer encodings."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import tifffile

from . import algorithms
from .cli_files import TIFF, InvalidInput, UsageError, check_destination, staging, star_input
from .linear_preparation import fingerprint
from .stack_quality import file_sha256
from .star_processing import encode16
from .starnet_install import starnet_info


def run_separate(args, report, progress):
    check_destination(args.output)
    if args.input.suffix.lower() not in TIFF or not args.input.is_file():
        raise InvalidInput('请指定已显影的 16 位 RGB TIFF。')
    if args.engine.name.lower() not in ('starnet2.exe', 'starnet++.exe', 'starnet2', 'starnet++') or not args.engine.is_file():
        raise InvalidInput('请指定完整安装的 StarNet CLI，Windows 选择 starnet2.exe 或 starnet++.exe，macOS 选择 starnet2。')
    info = starnet_info(args.engine)
    if not info['installation']['ready']:
        raise InvalidInput('StarNet 缺少文件：'+'、'.join(info['installation']['missing']))
    if not info['modern'] and args.stride == 384:
        raise UsageError('旧版引擎仅支持 64、128 和 256 步长。')
    license_id = info.get('license_sha256')
    confirmed = (args.license_sha256 or '').lower() == license_id if info['modern'] else None
    engine = dict(product=info['product'], licenseSha256=license_id, licenseConfirmed=confirmed,
                  stride=args.stride, provider=None)
    gray = args.encoding == 'gray'
    report.update(engine=engine, encoding=args.encoding, blend='linearLight' if gray else 'screen',
                  plannedOutputs=['starless.tif','stars.tif','workflow.json','report.json'])
    version = fingerprint(args.input)
    with star_input(args.input, allow_untagged=args.allow_untagged) as (pixels, icc, meta):
        report['input'] = meta
        if not icc:
            report['warnings'].append('输入无 ICC，分离结果同样保留无配置状态。')
        if confirmed is False:
            notice = '请用户阅读并接受该版 LICENSE.txt 后，以 --license-sha256 指定对应许可文件的 SHA-256。'
            if not args.dry_run:
                raise InvalidInput(notice)
            report['warnings'].append(notice)
        if args.dry_run:
            return
        report['inputHashes'] = [file_sha256(args.input)]
        engine['executableSha256'] = file_sha256(args.engine)
        engine['modelSha256'] = file_sha256(Path(info['installation']['modelPath']))
        engine['provider'] = '未知' if info['modern'] else 'CPU（旧版）'
        data = pixels.astype('f4')
        data /= 65535

    def update(state):
        if 'provider' in state:
            engine['provider'] = state['provider']
        report['timings'].update({k[:-7]+'Ms': round(v*1000, 3) for k,v in state.items() if k.endswith('Seconds')})

    with staging(args.output) as folder:
        with TemporaryDirectory(dir=folder) as work:
            model = algorithms.starnet(data, Path(work), args.engine, args.stride,
                                       lambda x:progress(int(x*90), 100), license_id, update)
        start = perf_counter()
        sky, stars = algorithms.separate(data, model, preserve_model=gray)
        del data, model
        report['timings']['separateMs'] = round((perf_counter()-start)*1000, 3)
        hashes = {}
        for i, (name, layer) in enumerate([('starless.tif', sky), ('stars.tif', stars)]):
            tifffile.imwrite(folder/name, encode16(layer), photometric='rgb', metadata=None, iccprofile=icc)
            hashes[name] = file_sha256(folder/name)
            progress(94+i*4, 100)
        spec = dict(version=1, sky='starless.tif', stars='stars.tif', encoding=args.encoding,
                    allowUntagged=not icc, variants=[dict(stars={}), dict(stars=dict(glow=.8, splitGlow=True))])
        (folder/'workflow.json').write_text(json.dumps(spec, indent=2), encoding='utf8')
        if fingerprint(args.input) != version:
            raise InvalidInput('分离过程中源图已变动，请检查后重新执行。')
        report.update(hashes=hashes, nextActions=['run workflow.json'])
        record = dict(report, ok=True, outputs=report['plannedOutputs'])
        (folder/'report.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf8')
    report['outputs'] = report['plannedOutputs']
    progress(100, 100)
