"""RGB16 starless detail transfer, based on fixed scenes and explicit failures."""
import json
import time

import cv2
import numpy as np
from PIL import ImageCms
import pytest
import tifffile

from backend.cli import main
from backend.cli_files import InvalidInput
from backend.server import Store
from backend.sky_detail import enhance


def field(seed=4, shape=(480, 720)):
    rng = np.random.default_rng(seed)
    h, w = shape
    y, x = np.indices(shape, dtype='f4')
    structure = sum(cv2.resize(rng.normal(0, amp, (h//cell, w//cell)).astype('f4'), (w, h),
                              interpolation=cv2.INTER_CUBIC) for cell, amp in [(80, .045), (21, .022), (5, .007)])
    mono = np.clip(.23+.11*x/w+.025*y/h+structure, .04, .64)
    base = mono[..., None]*np.array([.72, 1, 1.23], 'f4')
    source = np.clip((mono-.18)*2+.05, .005, .95)[..., None]*np.array([1., .8, .3], 'f4')
    return base, np.rint(source*65535).astype('u2')


def test_detail_respects_base_color_levels_strength_and_hidden_source():
    base, signal = field()
    original, external = base.copy(), signal.copy()
    signal[:50, :] = 0
    base[-20:, :120] = [.6, .9, 1.]
    original[:] = base
    full, report = enhance(base, signal, 1., auto_align=True)
    mild, _ = enhance(base, signal, .25, auto_align=False)
    assert report['alignment'] == 'verified' and report['medianResidualPx'] < .25
    assert report['verifiedRegions'] >= 6
    np.testing.assert_allclose(mild, base+.25*(full-base), atol=1e-7)
    np.testing.assert_array_equal(full[:50], base[:50])
    np.testing.assert_array_equal(full[-20:, :120], base[-20:, :120])
    assert np.isfinite(full).all() and 0 <= full.min() < full.max() <= 1
    np.testing.assert_allclose(full/base, np.broadcast_to((full/base)[..., 1:2], full.shape), atol=3e-7)
    assert np.std(full-base) > .001
    assert abs((full-base).mean()) < .006
    assert np.std(full[80:400, :, 1]) > np.std(base[80:400, :, 1])
    np.testing.assert_array_equal(base, original)
    np.testing.assert_array_equal(signal[50:], external[50:])


def test_separate_bands_reconstruct_the_same_image_and_ignore_unverified_area():
    base, ref = field(shape=(640, 960))
    ref[:210, :240] = field(17, shape=(210, 240))[1]
    layers = {}
    result, report = enhance(base, ref, .4, layers=layers)
    assert set(layers) == {'structure','texture'}
    assert report['verifiedRegions'] < report['totalRegions']
    assert all(a.shape == base.shape[:2] and np.isfinite(a).all() and a.std() > .0001 for a in layers.values())
    for plane in layers.values():
        assert not np.any(plane[:130, :150])
    np.testing.assert_allclose(base*(1+.4*sum(layers.values()))[..., None],result,atol=2e-7)


def test_siril_detail_protects_selected_foreground():
    base, ref = field()
    protect = np.zeros((*base.shape[:2],1), 'f4')
    protect[:, :320] = 1
    layers = {}
    out, _ = enhance(base, ref, 1, protection=protect, layers=layers)
    np.testing.assert_array_equal(out[:, :320],base[:, :320])
    assert all(not np.any(a[:, :320]) for a in layers.values())
    assert np.std(out[:, 350:]-base[:, 350:]) > .001


def test_siril_soft_protection_attenuates_once_and_full_protection_leaves_the_base():
    base, ref = field()
    full, _ = enhance(base, ref, 1)
    for weight in (.5, 1.):
        protect = np.full((*base.shape[:2], 1), weight, 'f4')
        out, _ = enhance(base, ref, 1, protection=protect)
        np.testing.assert_allclose(out, base+(1-weight)*(full-base), atol=2e-7)


def test_siril_feather_cannot_invert_or_amplify_layers_or_their_sum():
    base, ref = field()
    original, masked = {}, {}
    full, _ = enhance(base, ref, .4, layers=original)
    ramp = np.clip((np.arange(len(base), dtype='f4')-298)/24, 0, 1)
    protect = np.broadcast_to(ramp[:,None], base.shape[:2])
    out, _ = enhance(base, ref, .4, layers=masked, protection=protect[...,None])
    for key, band in masked.items():
        limit = original[key]*(1-protect)
        assert np.all(band >= np.minimum(0, limit)-1e-7)
        assert np.all(band <= np.maximum(0, limit)+1e-7)
    limit = (full-base)*(1-protect[...,None])
    assert np.all(out-base >= np.minimum(0, limit)-1e-7)
    assert np.all(out-base <= np.maximum(0, limit)+1e-7)
    assert np.std(out[:100]-base[:100]) > .001


def test_mismatch_fails_closed_but_robust_alignment_can_recover_a_crop():
    base, signal = field(shape=(768, 1024))
    matrix = cv2.getRotationMatrix2D((512, 384), 1.7, 1.015)
    matrix[:, -1] += [22, -14]
    moved = cv2.warpAffine(signal, matrix, (1024, 768))
    with pytest.raises(InvalidInput, match='配准'):
        enhance(base, moved, .5, auto_align=False)
    with pytest.raises(InvalidInput, match='尺寸'):
        enhance(base, moved[8:], .5, auto_align=False)
    registered, info = enhance(base, moved[8:], .5, auto_align=True)
    assert info['alignment'] == 'registered' and info['medianResidualPx'] < .45
    ref, _ = enhance(base, signal, .5, auto_align=False)
    assert np.corrcoef((ref-base)[80:-80, 80:-80, 1].ravel(),
                       (registered-base)[80:-80, 80:-80, 1].ravel())[0, 1] > .95


@pytest.mark.parametrize('problem', ['unrelated', 'flat', 'shifted_half', 'noisy', 'stripe'])
def test_bad_references_refused(problem):
    base, signal = field()
    if problem == 'unrelated':
        signal = field(7)[1]
    elif problem == 'shifted_half':
        signal[230:] = np.roll(signal[230:], 8, axis=1)
    elif problem == 'noisy':
        signal = np.random.default_rng(103).integers(0, 65535, signal.shape, dtype='u2')
    elif problem == 'flat':
        signal[:] = 20000
    elif problem == 'stripe':
        signal[60:] = 0
    with pytest.raises(InvalidInput, match='配准'):
        enhance(base, signal, .5, auto_align=True)


def test_cancel_and_non_opaque_source():
    base, signal = field()
    with pytest.raises(InterruptedError):
        enhance(base, signal, 1., canceled=lambda: True)
    rgba = np.concatenate((base, np.ones((*base.shape[:2], 1), 'f4')), axis=2)
    rgba[0, 0, -1] = .95
    with pytest.raises(InvalidInput, match='不透明'):
        enhance(rgba, signal, .5)


def test_unverified_tiles_never_transfer_unrelated_structures():
    base, signal = field(shape=(640, 960))
    signal[:210, :240] = field(17, shape=(210, 240))[1]
    result, info = enhance(base, signal, .7, auto_align=False)
    assert info['verifiedRegions'] < info['totalRegions']
    np.testing.assert_array_equal(result[:130, :150], base[:130, :150])
    assert np.std((result-base)[300:]) > 1e-3


def test_file_and_bridge_match_keep_icc_and_do_not_overwrite(tmp_path, capsys):
    target, ref = field()
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    raw = np.rint(target*65535).astype('u2')
    src, signal, out = tmp_path/'无星 底图.tif', tmp_path/'Siril 参考图.tif', tmp_path/'结果'
    tifffile.imwrite(src, raw, photometric='rgb', metadata=None, iccprofile=icc)
    tifffile.imwrite(signal, ref, photometric='rgb', metadata=None)
    args = ['enhance', str(src), '--source', str(signal), '--output', str(out),
            '--strength', '0.4', '--json', '--aligned-only']
    assert main([*args, '--dry-run']) == 0
    assert not out.exists() and json.loads(capsys.readouterr().out)['warnings']
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['outputs'] == ['enhanced.tif', 'report.json']
    assert report['alignment']['alignment'] == 'verified'
    assert main(args) == 5
    with tifffile.TiffFile(out/'enhanced.tif') as t:
        assert t.pages[0].tags.valueof(34675) == icc
        expected = t.asarray()
    store = Store(tmp_path/'bridge')
    h, w, _ = raw.shape
    key = store.create(w, h, 4)
    store.images[key]['upload16'] = True
    store.upload_band(key, 'image', dict(y=0, rows=h, format='u16', opaque='1'), raw.tobytes())
    job = store.job(dict(op='enhance', image=key, source=str(signal), strength=.4, autoAlign=False))
    until = time.monotonic()+8
    while store.jobs[job]['state'] in ('queued', 'running') and time.monotonic()<until:
        time.sleep(.01)
    assert store.jobs[job]['state'] == 'done', store.jobs[job]
    result = store.jobs[job]['result']
    assert result['packed16'] and result['alignment'] == report['alignment']
    rgba = np.frombuffer(store.image_band(result['image'], 'image', 0, h, 'u16'), '<u2').reshape(h, w, 4)
    np.testing.assert_array_equal(rgba[..., :3], expected)
    np.testing.assert_array_equal(rgba[..., 3], 65535)
    np.testing.assert_array_equal(tifffile.imread(src), raw)
    np.testing.assert_array_equal(tifffile.imread(signal), ref)
    store.release_images()


@pytest.mark.parametrize('mode', ['siril', 'milkyway', 'nebula', 'airglow-green', 'airglow-red'])
def test_editable_layers_match_rgb16_cli_and_release_all_children(tmp_path, capsys, mode):
    base, signal = field()
    raw = np.rint(base*65535).astype('<u2')
    src, ref, out = tmp_path/'无星 底图.tif', tmp_path/'参考图.tif', tmp_path/'分层'
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    tifffile.imwrite(src, raw, photometric='rgb', metadata=None, iccprofile=icc)
    tifffile.imwrite(ref, signal, photometric='rgb', metadata=None)
    args = ['enhance', str(src), '--mode', mode, '--layers', '--strength', '0.4', '--output', str(out), '--json']
    if mode == 'siril':
        args += ['--source', str(ref)]
    roles = ['structure', 'texture'] if mode in ('siril', 'milkyway') else [mode]
    assert main([*args,'--dry-run']) == 0 and not out.exists()
    plan = json.loads(capsys.readouterr().out)
    assert all(k+'.tif' in plan['plannedOutputs'] for k in roles)
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['layers']['opacity'] == .4
    assert report['layers']['blend'] == 'linearLight'
    store = Store(tmp_path/'bridge')
    h, w = raw.shape[:2]
    key = store.create(w, h, 4)
    store.images[key]['upload16'] = True
    store.upload_band(key, 'image', dict(y=0, rows=h, format='u16', opaque='1'), raw.tobytes())
    protection = store.save(np.zeros((h,w,1), 'f4'))
    jid = store.job(dict(op='enhance', mode=mode, image=key, source=str(ref) if mode=='siril' else None,
                         protection=protection, strength=1, layers=True))
    end = time.monotonic()+10
    while store.jobs[jid]['state'] in ('queued', 'running') and time.monotonic()<end:
        time.sleep(.01)
    assert store.jobs[jid]['state'] == 'done', store.jobs[jid]
    result = store.jobs[jid]['result']
    assert [item['role'] for item in result['layers']] == roles
    combined = raw.astype('f8')
    for item in result['layers']:
        path = out/(item['role']+'.tif')
        assert path.name in report['hashes']
        with tifffile.TiffFile(path) as t:
            assert t.pages[0].tags.valueof(34675) == icc
            plane = t.asarray()
        for fmt in ('u16','rgb16'):
            band = store.image_band(item['image'],'image',0,h,fmt)
            np.testing.assert_array_equal(np.frombuffer(band,'<u2').reshape(raw.shape),plane)
        combined += .4*(2*plane.astype('f8')-65535)
    np.testing.assert_allclose(combined, tifffile.imread(out/'enhanced.tif'), rtol=0, atol=1.4)
    store.delete(result['image'])
    assert set(store.images)=={key, protection}
    store.release_images()


def test_siril_workflow_keeps_reference_and_mask_independent_of_json_key_order(tmp_path,capsys):
    from tests.test_workflow import pair, run
    folder = tmp_path/'云气素材'
    spec = pair(folder)
    base, ref = field(shape=(270,384))
    with tifffile.TiffFile(folder/'底图.tif') as t:
        icc = t.pages[0].tags.valueof(34675)
    raw = np.rint(base*65535).astype('u2')
    tifffile.imwrite(folder/'底图.tif',raw,photometric='rgb',iccprofile=icc,metadata=None)
    tifffile.imwrite(folder/'参考.tif',ref,photometric='rgb',metadata=None)
    mask = np.zeros(raw.shape[:2],'u1')
    mask[181:] = 255
    tifffile.imwrite(folder/'地景.tif',mask,metadata=None)
    sky = dict(mode='siril',strength=.4,protectMask='地景.tif',source='参考.tif',layers=True)
    spec['variants'] = [dict(sky=sky),dict(sky=dict(reversed(list(sky.items()))))]
    out = tmp_path/'含保护'
    done = run(folder/'工作流.json',spec,capsys,out)
    assert done['cache']['computed']==1
    data = tifffile.imread(out/done['variants'][0]['sky'])
    np.testing.assert_array_equal(data[181:],raw[181:])
    assert np.any(data[:150]!=raw[:150])
    replay = json.loads((out/'workflow.json').read_text(encoding='utf8'))
    for row in replay['variants']:
        for key in ('source','protectMask'):
            assert (out/row['sky'][key]).resolve()==folder/sky[key]


def test_failed_reference_writes_no_output_or_staging(tmp_path, capsys):
    src, ref, out = tmp_path/'base.tif', tmp_path/'ref.tif', tmp_path/'out'
    for name, seed in [(src, 2), (ref, 9)]:
        tifffile.imwrite(name, field(seed)[1], photometric='rgb', metadata=None)
    args = ['enhance', str(src), '--source', str(ref), '--output', str(out), '--json']
    assert main([*args, '--strength', 'nan']) == 2
    assert main(args) == 3
    capsys.readouterr()
    assert main([*args, '--allow-untagged']) == 3
    error = json.loads(capsys.readouterr().out)['error']
    assert error['code'] == 'INPUT' and '配准' in error['message']
    assert set(tmp_path.iterdir()) == {src, ref}
