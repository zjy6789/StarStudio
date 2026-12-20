"""Publish stack outputs only after every requested file has been written."""
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import time

from .linear_preparation import fingerprint
from .paths import rename_new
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


def publish_stack_files(staged, check):
    committed = []
    try:
        for path, source in staged.items():
            check()
            if path.exists() or path.is_symlink():
                raise ValueError(f'输出文件已存在：{path}；本次未覆盖。')
            # Record our file before exposing its name to other applications.
            revision = fingerprint(source)
            rename_new(source, path)
            committed.append((path, revision))
        check()
    except BaseException:
        for path, revision in reversed(committed):
            try:
                if not path.is_symlink() and fingerprint(path) == revision:
                    path.unlink()
            except OSError:
                # A moved or unavailable file must not prevent cleanup of the others.
                continue
        raise


def _stage_master(staged, output, image, meta, format, summary, check, siril):
    master = staged[output]
    encoding = write_result(master, image, meta, format, calibration=summary['calibration'],
                            siril=siril and format == 'fits32')
    check()
    if siril:
        target = output
        if format != 'fits32':
            target = output.with_name(output.stem+'_Siril.fit')
            staged[target] = master.parent/target.name
            write_result(staged[target], image, meta, 'fits32', calibration=summary['calibration'], siril=True)
            check()
        summary['siril'] = dict(file=target.name, format='fits32', rowOrder='BOTTOM-UP', space=meta['space'])
    return encoding


def save_single(output, photoshop_output, image, meta, format, summary, started, check, *, siril=False):
    record = output.with_suffix(output.suffix+'.json')
    with ExitStack() as temporary:
        def workspace(parent):
            return Path(temporary.enter_context(tempfile.TemporaryDirectory(prefix='.starstudio-stack-', dir=parent)))
        work = workspace(output.parent)
        staged = {output: work/output.name}
        encoding = _stage_master(staged, output, image, meta, format, summary, check, siril)
        if photoshop_output != output:
            staged[photoshop_output] = workspace(photoshop_output.parent)/photoshop_output.name
            write_result(staged[photoshop_output], image, meta, 'tiff32')
        if 'quality' in summary:
            summary['quality']['sourceSHA256'] = file_sha256(staged[output], check)
        summary.update(encoding=encoding, photoshopOutput=str(photoshop_output), seconds=round(time.monotonic()-started, 2))
        staged[record] = work/record.name
        staged[record].write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
        publish_stack_files(staged, check)


def save_layers(targets, image, reference, meta, format, summary, started, check, ground=None, *, siril=False):
    output = targets['master']
    with tempfile.TemporaryDirectory(prefix='.starstudio-layers-', dir=output.parent) as directory:
        work = Path(directory)
        check()
        staged = {path: work/path.name for path in targets.values()}
        encoding = _stage_master(staged, output, image, meta, format, summary, check, siril)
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
        publish_stack_files(staged, check)
    return summary
