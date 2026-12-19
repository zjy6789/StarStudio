"""Publish stack outputs only after every requested file has been written."""
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import time

from .stack_io import write_result
from .stack_quality import file_sha256


def layer_targets(output, format, multi=False):
    output = Path(output)
    targets = {'master': output,
               'sky': output if format == 'tiff32' else output.parent/'StarStudio_sky_PS.tif',
               'reference': output.parent/('StarStudio_ground_PS.tif' if multi else 'StarStudio_reference_ground.tif'),
               'record': output.with_suffix(output.suffix+'.json')}
    if targets['reference'] == output or (format != 'tiff32' and targets['sky'] == output):
        raise ValueError('主文件名与分层附件冲突，请换一个结果名称。')
    if not output.parent.is_dir():
        raise ValueError('分层结果文件夹不存在，请重新选择输出文件夹。')
    for path in targets.values():
        if path.exists() or path.is_symlink():
            raise ValueError(f'分层输出文件已存在：{path}；请使用新的结果文件夹。')
    return targets


def _publish(staged, check):
    committed = []
    try:
        for path, source in staged.items():
            check()
            if path.exists() or path.is_symlink():
                raise ValueError(f'输出文件已存在：{path}；本次未覆盖。')
            # Same-volume rename does not replace an existing file on Windows.
            source.rename(path)
            committed.append(path)
        check()
    except BaseException:
        for path in reversed(committed):
            path.unlink()
        raise


def save_single(output, photoshop_output, image, meta, format, summary, started, check):
    record = output.with_suffix(output.suffix+'.json')
    with ExitStack() as temporary:
        def workspace(parent):
            return Path(temporary.enter_context(tempfile.TemporaryDirectory(prefix='.starstudio-stack-', dir=parent)))
        work = workspace(output.parent)
        staged = {output: work/output.name}
        encoding = write_result(staged[output], image, meta, format, calibration=summary['calibration'])
        check()
        if photoshop_output != output:
            staged[photoshop_output] = workspace(photoshop_output.parent)/photoshop_output.name
            write_result(staged[photoshop_output], image, meta, 'tiff32')
        if 'quality' in summary:
            summary['quality']['sourceSHA256'] = file_sha256(staged[output], check)
        summary.update(encoding=encoding, photoshopOutput=str(photoshop_output), seconds=round(time.monotonic()-started, 2))
        staged[record] = work/record.name
        staged[record].write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
        _publish(staged, check)


def save_layers(targets, image, reference, meta, format, summary, started, check, ground=None):
    output = targets['master']
    with tempfile.TemporaryDirectory(prefix='.starstudio-layers-', dir=output.parent) as directory:
        work = Path(directory)
        check()
        encoding = write_result(work/output.name, image, meta, format, calibration=summary['calibration'])
        check()
        if targets['sky'] != output:
            write_result(work/targets['sky'].name, image, meta, 'tiff32', calibration=summary['calibration'])
            check()
        if ground:
            Path(ground['output']).rename(work/targets['reference'].name)
        else:
            write_result(work/targets['reference'].name, reference, meta, 'tiff32', calibration=summary['calibration'])
        check()
        if 'quality' in summary:
            summary['quality']['sourceSHA256'] = file_sha256(work/output.name,check)
        summary.update(encoding=encoding, photoshopOutput=str(targets['sky']),
                       seconds=round(time.monotonic()-started, 2),
                       layers={'sky': str(targets['sky']), 'reference': str(targets['reference']),
                               'referenceSource': summary['reference'], 'referenceFrames': 1,
                               'referenceResampled': False, 'referenceVisible': False,
                               'profile': 'Star Studio Linear ProPhoto RGB', 'depth': 32})
        if ground:
            summary['ground'] = {k:v for k,v in ground.items() if k not in ('output','photoshopOutput')}
            summary['layers'].update(referenceSource=ground['reference'], referenceFrames=ground['frames'],
                                     referenceResampled=ground['resampledFrames'] > 0)
        (work/targets['record'].name).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
        _publish({path: work/path.name for path in targets.values()}, check)
    return summary
