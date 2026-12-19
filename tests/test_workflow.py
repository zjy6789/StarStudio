import json

import numpy as np
import pytest
import tifffile
from PIL import ImageCms

from backend.cli import main


def pair(folder, gray=False):
    folder.mkdir(exist_ok=True)
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    y, x = np.mgrid[:270, :384]
    sky = np.full((270, 384, 3), 13000, 'u2')
    sky[..., 0] += (3600*np.exp(-((x-210)**2+(y-96)**2)/400.)).astype('u2')
    stars = np.full_like(sky, 32768 if gray else 0)
    stars[70:79, 80:89] = 60100
    if gray:
        stars[35, 21] = 27900
        stars[36, 21] = 5000
    for name, data in [('底图', sky), ('星点', stars)]:
        tifffile.imwrite(folder/(name+'.tif'), data, photometric='rgb', iccprofile=icc, metadata=None)
    return dict(version=1, sky='底图.tif', stars='星点.tif', encoding='gray' if gray else 'black',
                crop=[5, 12, 240, 180], variants=[
                    dict(stars=dict(strength=.35, glow=.9, splitGlow=True),
                         sky=dict(mode='nebula', strength=.4)),
                    dict(stars=dict(strength=.45, glow=.7),
                         sky=dict(mode='nebula', strength=.4))])


def run(path, spec, capsys, out, *flags, code=0):
    path.write_text(json.dumps(spec, ensure_ascii=False), encoding='utf-8-sig')
    assert main(['run', str(path), '--output', str(out), '--json', *map(str, flags)]) == code
    data = json.loads(capsys.readouterr().out)
    assert data['ok'] == (code == 0)
    if code:
        assert data['outputs'] == []
    return data


@pytest.mark.parametrize('gray', [False, True])
def test_workflow_caches_by_input_and_parameters_not_variant_order(tmp_path, capsys, gray):
    folder = tmp_path/'中文 路径'
    spec = pair(folder, gray)
    recipe, first = folder/'修图.json', folder/'first'
    plan = run(recipe, spec, capsys, first, '--dry-run')
    assert not first.exists() and len(plan['variants']) == 2
    done = run(recipe, spec, capsys, first)
    assert done['plannedOutputs'] == plan['plannedOutputs']
    replay = first/'workflow.json'
    assert main(['run', str(replay), '--output', str(folder/'replay'), '--dry-run', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['plannedOutputs'] == plan['plannedOutputs']
    assert done['cache']['computed'] == 3 and len(done['branches']) == 3
    assert all((first/p).is_file() for p in done['outputs'])
    assert tifffile.imread(first/'comparison.tif').shape == (180, 720, 3)
    assert all(row['sky'] == done['variants'][0]['sky'] for row in done['variants'])
    row = done['variants'][0]
    with tifffile.TiffFile(first/row['composite']) as image:
        assert image.pages[0].tags.valueof(34675)
        a = image.asarray()
        assert a.dtype == np.uint16 and a.shape == (270, 384, 3)
        if gray:
            assert a[35, 21, 0] < 5000
            full = tifffile.imread(first/row['fullRange'])
            assert full.dtype == np.float32 and full[36, 21, 0] < 0 and a[36, 21, 0] == 0
            assert row['clippedChannels'] == np.count_nonzero((full < 0) | (full > 1))
            np.testing.assert_allclose(np.clip(full, 0, 1)*65535, a, atol=.51)
    spec['variants'].reverse()
    spec['variants'][0]['stars']['glow'] = .4
    second = folder/'second'
    again = run(recipe, spec, capsys, second, '--reuse', first)
    assert again['cache']['reused'] == 2 and again['cache']['computed'] == 1
    assert (second/again['variants'][1]['composite']).read_bytes() == (first/row['composite']).read_bytes()
    sky = first/row['sky']
    sky.write_bytes(b'changed')
    redone = run(recipe, spec, capsys, folder/'third', '--reuse', first)
    assert redone['cache']['reused'] == 1 and sky.read_bytes() == b'changed'


@pytest.mark.parametrize('fault', ['unknown', 'misaligned', 'icc', 'same', 'typo', 'empty', 'unsafe',
                                    'notNumber', 'version', 'noStar', 'crop', 'invalidSky'])
def test_bad_input_ends_before_any_output(tmp_path, capsys, fault):
    spec = pair(tmp_path)
    if fault == 'unknown':
        spec['exec'] = 'unsupported'
    elif fault in ('misaligned', 'icc'):
        path = tmp_path/'星点.tif'
        data = tifffile.imread(path)
        with tifffile.TiffFile(path) as f:
            icc = f.pages[0].tags.valueof(34675)
        tifffile.imwrite(path, data[:-1] if fault == 'misaligned' else data, photometric='rgb',
                         iccprofile=icc if fault == 'misaligned' else None)
        spec['allowUntagged'] = True
    elif fault == 'same':
        spec['stars'] = spec['sky']
    elif fault == 'typo':
        spec['variants'][1]['stars']['glwow'] = 1
    elif fault == 'empty':
        spec['variants'] = []
    elif fault == 'unsafe':
        spec['variants'][0]['stars']['output'] = '../'
    elif fault == 'notNumber':
        spec['variants'][0]['stars']['strength'] = True
    elif fault == 'version':
        spec['version'] = 9
    elif fault == 'noStar':
        spec['stars'] = 'missing.tif'
    elif fault == 'crop':
        spec['crop'] = [0, -1, 24, 28]
    else:
        spec['variants'][1]['sky']['strength'] = 1.1
    out = tmp_path/'result'
    report = run(tmp_path/'job.json', spec, capsys, out, code=3 if fault in ('misaligned','icc','same','noStar') else 2)
    assert report['error']['message'] and not out.exists()


def test_reject_bad_reference_without_partial_results(tmp_path, capsys):
    spec = pair(tmp_path)
    spec['variants'][1]['sky'] = dict(mode='siril', source=spec['stars'])
    out = tmp_path/'out'
    report = run(tmp_path/'job.json', spec, capsys, out, code=3)
    assert '配准' in report['error']['message']
    assert not out.exists() and not list(tmp_path.glob('.starstudio-*'))


def test_protection_mask_changes_only_the_sky_cache_and_replays_relative_paths(tmp_path, capsys):
    folder = tmp_path/'素材 1'
    spec = pair(folder)
    mask = folder/'地景.tif'
    tifffile.imwrite(mask,np.full((270,384),255,'u1'),metadata=None)
    for row in spec['variants']:
        row['sky'].update(protectMask=mask.name,layers=True)
    first = tmp_path/'第一轮'
    done = run(folder/'流程.json',spec,capsys,first)
    branch = first/done['variants'][0]['sky']
    assert branch.with_name('nebula.tif').is_file()
    np.testing.assert_array_equal(tifffile.imread(branch),tifffile.imread(folder/'底图.tif'))
    obj = json.loads((first/'workflow.json').read_text(encoding='utf8'))
    assert (first/obj['variants'][0]['sky']['protectMask']).resolve()==mask.resolve()
    tifffile.imwrite(mask,np.zeros((270,384),'u1'),metadata=None)
    second = tmp_path/'第二轮'
    assert main(['run',str(first/'workflow.json'),'--reuse',str(first),'--output',str(second),'--json'])==0
    again = json.loads(capsys.readouterr().out)
    assert again['cache']=={'computed':1,'reused':2}
    assert np.any(tifffile.imread(second/again['variants'][0]['sky'])!=tifffile.imread(branch))
