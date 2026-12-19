import json
from pathlib import Path

import numpy as np
import pytest
import tifffile

from backend.cli import main
from backend.stack_quality import file_sha256
from test_ground import frames
from test_stack_layers import sequence


def cli(capsys, *argv, code=0):
    assert main([*map(str, argv), '--json']) == code
    capture = capsys.readouterr()
    report = json.loads(capture.out)
    assert report['ok'] == (code == 0)
    if '--progress' in argv:
        rows = [json.loads(line) for line in capture.err.splitlines()]
        assert rows[-1]['done'] == 100 and rows[-1]['unit'] == 'percent'
        assert [r['done'] for r in rows] == sorted(set(r['done'] for r in rows))
    return report


def test_fixed_input_directory_preflight_and_float_output(tmp_path, capsys):
    folder = tmp_path/'地景 素材'
    folder.mkdir()
    files = frames(folder)
    out = tmp_path/'新 文件夹'
    args = ['ground',folder,'--reference',files[1],'--output',out]
    pre = cli(capsys,*args,'--dry-run')
    assert pre['referenceIndex'] == 1 and pre['frames'] == 5 and not out.exists()
    r = cli(capsys,*args,'--progress')
    assert r['outputs'] == pre['plannedOutputs'] == ['ground.tif','ground.tif.json','report.json']
    assert r['format'] == 'tiff32' and r['groundResampled'] == 0
    np.testing.assert_array_equal(tifffile.imread(out/'ground.tif'),
                                  np.mean([tifffile.imread(p) for p in files],axis=0,dtype='f8').astype('f4'))
    assert all(x == file_sha256(out/n) for n,x in r['hashes'].items())
    assert str(tmp_path) not in str(r) and '.starstudio-' not in str(r)
    old = cli(capsys,*args,code=5)
    assert old['error']['code'] == 'OUTPUT_CONFLICT'


@pytest.mark.parametrize('paired',[True,False])
def test_sky_and_pair_preserve_separate_formats_no_temporary_paths(tmp_path, sequence, capsys, paired):
    out = tmp_path/'new'
    args = ['stack',*sequence['paths'],'--format','fits32','--landscape','--output',out]
    if paired:
        args.extend(['--ground',*sequence['paths'][:2],'--ground-mode','median'])
    result = cli(capsys,*args,'--progress')
    record = json.loads((out/'sky.fit.json').read_text('utf8'))
    assert '.starstudio-' not in str(record)
    assert set(result['outputs']) == {p.name for p in out.iterdir()}
    assert Path(record['output']) == out/'sky.fit'
    if paired:
        assert result['groundFrames'] == 2 and result['groundMode'] == 'median'
        for key in ('sky','reference'):
            assert Path(record['layers'][key]).is_file()
    else:
        assert not list(out.glob('*.tif'))


@pytest.mark.parametrize('fmt,paired', [('dng',False),('dng',True),('tiff32',True),('fits32',False)])
def test_siril_uses_same_float_master_with_upright_export_and_no_extra_stack(tmp_path, sequence, capsys, fmt, paired):
    from astropy.io import fits
    out = tmp_path/'天空 双输出'
    args = ['stack',*sequence['paths'],'--format',fmt,'--landscape','--siril','--output',out]
    if paired:
        args += ['--ground']
    plan = cli(capsys,*args,'--dry-run')
    assert not out.exists()
    result = cli(capsys,*args)
    assert result['outputs'] == plan['plannedOutputs']
    assert set(result['outputs']) == {p.name for p in out.iterdir()}
    assert len(list(out.glob('*.fit'))) == 1
    filename = 'sky.fit' if fmt == 'fits32' else 'sky_Siril.fit'
    assert result['siril']['file'] == filename
    assert result['hashes'][filename] == file_sha256(out/filename)
    master = {'dng':'sky.dng','tiff32':'sky.tif','fits32':'sky.fit'}[fmt]
    record = json.loads((out/(master+'.json')).read_text('utf8'))
    assert result['siril'] == record['siril']
    with fits.open(out/filename) as data:
        assert data[0].header['ROWORDER'] == 'BOTTOM-UP'
        assert data[0].header['BITPIX'] == -32
        if fmt != 'fits32':
            np.testing.assert_array_equal(np.moveaxis(data[0].data,0,-1)[::-1],tifffile.imread(out/master))


@pytest.mark.parametrize('opts,code', [(['--siril','--format','fits16'],2),(['--align-ground'],2),(['--ground','--ground-start','65'],2),
                                      (['--ground','--align-ground','--ground-start','4'],2),
                                      (['--darkflat','x'],2),(['--reference','no.tif'],3)])
def test_rejects_bad_arguments_without_output(tmp_path, capsys, opts, code):
    out = tmp_path/'bad'
    r = cli(capsys,'stack',*frames(tmp_path),*opts,'--output',out,code=code)
    assert not out.exists() and r['outputs'] == []


def test_ground_cmyk_gives_a_color_error_and_never_publishes_a_false_rgb(tmp_path,capsys):
    for i in range(2):
        tifffile.imwrite(tmp_path/f'cmyk-{i}.tif',np.full((32,44,4),255,dtype='u1'),photometric='separated')
    dest=tmp_path/'result'
    failure=cli(capsys,'ground',tmp_path,'--output',dest,code=3)
    assert failure['error']['code']=='INPUT' and 'RGB' in failure['error']['message']
    assert not dest.exists() and not list(tmp_path.glob('.starstudio-*'))


def test_ground_rejects_calibration_overlap_or_invalid_input(tmp_path, capsys):
    paths = frames(tmp_path)
    dest = tmp_path/'job'
    r = cli(capsys,'ground',*paths,'--linear-tiff','--bias',paths[0],'--output',dest,code=3)
    assert '校准' in r['error']['message'] and not dest.exists()
    bad = cli(capsys,'ground',paths[0],paths[0],'--output',dest,code=3)
    assert bad['error']['code'] == 'INPUT' and not dest.exists()


@pytest.mark.parametrize('role',['dark','bias','darkflat'])
def test_flat_cannot_double_as_a_dark_or_bias_in_preflight_or_backend(tmp_path, capsys, role):
    from backend.stacking import stack
    paths = frames(tmp_path)
    flat, lights = paths[0], paths[1:]
    out = tmp_path/'result'
    report = cli(capsys, 'ground', *lights, '--linear-tiff', '--flat', flat, '--'+role, flat,
                 '--output', out, '--dry-run', code=3)
    assert '平场' in report['error']['message'] and not out.exists()
    request = dict(paths=lights, target='ground', format='tiff32', output=str(tmp_path/'out.tif'),
                   calibration={'flat':[flat],role:[flat],'linearTiff':True})
    with pytest.raises(ValueError,match='平场.*相同文件'):
        stack(request,tmp_path,lambda _:None,lambda _:None)
    assert not (tmp_path/'out.tif').exists()


def test_preflight_checks_independent_ground_and_flat_by_file_identity(tmp_path,capsys):
    paths = frames(tmp_path)
    alias = tmp_path/'第二个名字.tif'
    alias.hardlink_to(paths[2])
    args = ['stack', *paths[:2], '--ground', *paths[2:4], '--linear-tiff', '--output', tmp_path/'result', '--dry-run']
    r = cli(capsys, *args, '--bias', alias, code=3)
    assert '亮场' in r['error']['message']
    r = cli(capsys, 'ground', *paths[:2], '--flat', paths[2], '--dark', alias,
            '--linear-tiff', '--output', tmp_path/'result', '--dry-run', code=3)
    assert '平场' in r['error']['message']
    # Reuse between the sky and ground, and a matched dark and flat-dark, remains valid.
    cli(capsys,'stack',*paths[:2],'--ground','--flat',paths[2],'--dark',paths[3],
        '--darkflat',paths[3],'--linear-tiff','--output',tmp_path/'result','--dry-run')


def test_preflight_cannot_use_rendered_flats_with_sensor_lights(tmp_path,capsys):
    raw = [tmp_path/'a.nef',tmp_path/'b.nef']
    flat = tmp_path/'flat.tif'
    for file in [*raw,flat]:
        file.touch()
    result = cli(capsys,'stack',*raw,'--flat',flat,'--linear-tiff','--output',tmp_path/'out','--dry-run',code=3)
    assert 'RAW' in result['error']['message'] and 'TIFF' in result['error']['message']
    assert not (tmp_path/'out').exists()
