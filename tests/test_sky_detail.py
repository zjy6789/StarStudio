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
from backend.sky_detail import enhance, reference_support
from backend.sky_signal import _reference_color, reference_enhance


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


def color_pair(channel):
    base, _ = field()
    y, x = np.indices(base.shape[:2], dtype='f4')
    signal = np.repeat(base[...,1:2],3,axis=2)
    # A field not present in the target, recorded only in the reference.
    signal[...,channel] += .05*np.exp(-((x-250)**2+(y-245)**2)/(2*16**2))
    return base, np.rint(signal*65535).astype('u2')


@pytest.mark.parametrize('mode,channel', [('nebula',0), ('airglow-red',0), ('airglow-green',1)])
def test_reference_color_depends_on_measured_excess_protects_alpha_and_feather(mode,channel):
    base, ref = color_pair(channel)
    base = np.dstack([base, np.ones_like(base[...,0])])
    original, external = base.copy(), ref.copy()
    full, weights, details = reference_enhance(base,ref,mode,1)
    assert details['signal']['source']=='reference' and not details['signal']['spectralIdentification']
    assert weights[245,250]>.1 and full[245,250,channel]-base[245,250,channel]>.003
    assert 0 <= full.min() <= full.max() <= 1
    np.testing.assert_array_equal(full[...,3],base[...,3])
    np.testing.assert_array_equal(original,base)
    np.testing.assert_array_equal(external,ref)
    # A neutral or uniformly offset reference supplies no local color.
    uniform = np.repeat(ref[...,2:],3,axis=2)
    uniform[...,channel] += 2300
    neutral, zeros, _ = reference_enhance(base,uniform,mode,1)
    np.testing.assert_array_equal(neutral,base)
    assert not zeros.any()
    protect = np.zeros_like(base[...,:1])
    protect[:, :195] = 1
    protect[:, 195:290] = .5
    result, scope, _ = reference_enhance(base,ref,mode,.4,protection=protect)
    np.testing.assert_array_equal(result[:,:195],base[:,:195])
    assert np.all(scope <= weights*(1-protect[...,0])+1e-6)
    assert np.all(np.abs(result-base) <= .4*np.abs(full-base)*(1-protect)+1e-7)
    assert result[245,250,channel] > base[245,250,channel]
    with pytest.raises(InterruptedError):
        reference_enhance(base,ref,mode,1,canceled=lambda:True)


def test_nebula_reference_keeps_red_over_green_even_when_blue_is_stronger():
    base, ref = color_pair(0)
    ref[...,2] = ref[...,0]+800
    result, weights, _ = reference_enhance(base,ref,'nebula',1)
    delta = result[245,250]-base[245,250]
    assert weights[245,250]>.1 and delta[0]>.003
    np.testing.assert_allclose(delta/delta[0],np.array([.53,.08,.15])/.53,atol=1e-5)
    np.testing.assert_array_equal(result[:,450:],base[:,450:])


def test_color_reference_rejects_misregistration_and_keeps_invalid_tiles_neutral():
    base, ref = color_pair(0)
    shifted = np.roll(ref,15,axis=1)
    with pytest.raises(InvalidInput, match='配准'):
        reference_enhance(base,shifted,'nebula',.5)
    result, weights, stats = reference_enhance(base,shifted,'nebula',.5,auto_align=True)
    assert stats['alignment']['alignment']=='registered'
    assert weights[245,250] > weights[245,280]
    np.testing.assert_array_equal(result[:,-12:],base[:,-12:])
    unrelated = field(7)[1]
    with pytest.raises(InvalidInput, match='配准'):
        reference_enhance(base,unrelated,'nebula',1,auto_align=True)
    ref[:140,:170]=unrelated[:140,:170]
    result, weights, stats = reference_enhance(base,ref,'nebula',.5)
    assert not weights[:100,:100].any()
    np.testing.assert_array_equal(result[:100,:100],base[:100,:100])


def test_registered_clipping_fades_inward_without_cutting_a_square_hole():
    # QA-024: a single clipped pixel used to jump from zero to 67% weight
    # in one pixel, even inside a correctly registered patch.
    mono = np.full((320,480), .25, 'f4')
    mono[160,200] = -.006
    mono[160,300] = .99
    verified = np.ones((4,6), 'f4')
    verified[0,0] = 0
    valid, opacity = reference_support(mono,verified)
    assert not opacity[:80,:80].any() and not opacity[valid==0].any()
    for x in (200,300):
        assert not opacity[154:167,x-6:x+7].any()
        ray = opacity[160,x:x+35]
        assert ray[-1] == 1 and np.all(np.diff(ray)>=0)
        assert np.max(np.diff(ray)) < .1
        assert abs(opacity[160,x+15]-opacity[169,x+12]) < .04
    assert opacity[240,260] == 1


def test_color_registration_distinguishes_cubic_overshoot_from_real_clipping():
    # On a half-pixel shift a valid 2x2 dark patch can go negative, or a
    # bright one above white. A real clipped neighborhood stays excluded.
    from backend.sky_detail import _warp
    from backend.sky_signal import _registered_rgb
    matrix = np.array([[1.,0.,.5],[0.,1.,.5],[0.,0.,1.]])
    ref = np.full((192,320,3), 20000, 'u2')
    samples = [(40,2250), (110,61000), (180,0), (250,65535)]
    for x,value in samples:
        ref[80:82,x:x+2] = value
    mono = cv2.cvtColor(ref.astype('f4')/65535,cv2.COLOR_RGB2GRAY)
    aligned = _warp(mono,matrix,mono.shape)
    assert aligned[80,40]<0 and aligned[80,110]>1
    rgb = _registered_rgb(ref,aligned,matrix)
    valid,opacity = reference_support(aligned,np.ones((2,3),'f4'))
    for x,value in samples:
        if value in (0,65535):
            assert valid[80,x]==opacity[80,x]==0
        else:
            assert aligned[80,x] == pytest.approx(value/65535,abs=.00002)
            assert np.all(rgb[80,x]==value)
            assert opacity[80,x]==1
    assert rgb[60,45,1] == 20000


def test_reference_color_rolls_off_at_mapped_source_border_only():
    # Position the top of the reference 80 px inside the target. A narrow
    # chromatic edge in the stretched TIFF must not become a bright stripe.
    ref = np.full((800,960,3), 16000, 'u2')
    ref[9:19,:,0] += 3000
    ref[330:340,:,0] += 3000
    valid = np.ones(ref.shape[:2], 'f4')
    direct = _reference_color(ref,'nebula',{},valid,None,lambda:None)
    report = {'targetToReference': [[1.,0.,0.],[0.,1.,-80.],[0.,0.,1.]]}
    valid[:80] = 0
    shifted = _reference_color(np.roll(ref,80,axis=0),'nebula',report,valid,None,lambda:None)
    assert direct[14,450] > .01
    assert shifted[94,450] < .1*direct[14,450]
    assert shifted[414,450] == pytest.approx(direct[334,450],abs=.0001)
    assert not shifted[:80].any()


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


def test_reference_detail_rolls_off_over_a_bright_horizon_but_not_an_open_star_field():
    from backend.sky_detail import _transfer
    y, x = np.indices((548,830), dtype='f4')
    signal = .32+.04*np.cos(x/14)+.023*np.sin(x/3)+.015*np.sin(y/5)
    sky = np.full((*y.shape,3),.33,'f4')
    sky += (.37*np.clip((y-320)/200,0,1))[...,None]
    terrain = sky.copy()
    terrain[(x>600) & (y>450-.2*(x-600))] = .11
    planes = [{}, {}]
    for base, bands in zip([sky, terrain], planes):
        _transfer(base,signal,np.ones((4,6),'f4'),.4,lambda:None,bands,None)
    for name, original in planes[0].items():
        assert original[470:,:500].std() > .003
        assert not np.any(planes[1][name][470:, :500])
        assert not np.any(planes[1][name][490:, 700:])
        np.testing.assert_array_equal(planes[1][name][:280],original[:280])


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


def test_starred_target_recovers_known_shift_only_in_auto_mode():
    # Like the Orion composite, the target has bright stars missing from the TIFF.
    shape = (768, 1024)
    base, ref = field(shape=shape)
    rng = np.random.default_rng(66)
    stars = np.zeros(shape, 'f4')
    xy = rng.integers([0, 0], shape, (3500, 2))
    stars[tuple(xy.T)] = rng.lognormal(-1, 1, len(xy))
    base = np.clip(base+6*cv2.GaussianBlur(stars, (0, 0), 1.65)[..., None], 0, 1)
    moved = cv2.warpAffine(ref, np.array([[1., 0, 11.], [0, 1., -6.]]), shape[::-1])
    original = base.copy()
    with pytest.raises(InvalidInput, match='配准'):
        enhance(base, moved, .35, auto_align=False)
    result, info = enhance(base, moved, .35, auto_align=True)
    assert info['alignment'] == 'registered' and info['starSuppressed']
    assert info['medianResidualPx'] < .45
    points = np.array([[[100, 100], [500, 400], [900, 600]]], 'f4')
    mapped = cv2.perspectiveTransform(points, np.array(info['targetToReference']))
    np.testing.assert_allclose(mapped, points+[11, -6], atol=.5)
    np.testing.assert_array_equal(base, original)
    np.testing.assert_array_equal(result[:, -8:], original[:, -8:])
    assert np.std(result-base) > .001
    with pytest.raises(InvalidInput, match='配准'):
        enhance(base, field(7, shape=shape)[1], .35, auto_align=True)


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


@pytest.mark.parametrize('mode,external', [('siril', True)] + [
    (mode, external) for mode in ('milkyway', 'nebula', 'airglow-green', 'airglow-red') for external in (False, True)])
def test_editable_layers_match_rgb16_cli_and_release_all_children(tmp_path, capsys, mode, external):
    base, signal = field()
    raw = np.rint(base*65535).astype('<u2')
    src, ref, out = tmp_path/'无星 底图.tif', tmp_path/'参考图.tif', tmp_path/'分层'
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    tifffile.imwrite(src, raw, photometric='rgb', metadata=None, iccprofile=icc)
    tifffile.imwrite(ref, signal, photometric='rgb', metadata=None)
    args = ['enhance', str(src), '--mode', mode, '--layers', '--strength', '0.4', '--output', str(out), '--json']
    if external:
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
    jid = store.job(dict(op='enhance', mode=mode, image=key, source=str(ref) if external else None,
                         protection=protection, strength=1, layers=True))
    end = time.monotonic()+10
    while store.jobs[jid]['state'] in ('queued', 'running') and time.monotonic()<end:
        time.sleep(.01)
    assert store.jobs[jid]['state'] == 'done', store.jobs[jid]
    result = store.jobs[jid]['result']
    assert [item['role'] for item in result['layers']] == roles
    if external:
        assert result['alignment'] == report['alignment']
    if not external or mode not in ('milkyway','siril'):
        assert result['signal']['mode'] == mode
        weights = store.image_band(result['weightImage'],'image',0,h,'rgb16')
        np.testing.assert_array_equal(np.frombuffer(weights,'<u2').reshape(raw.shape)[...,0],
                                      tifffile.imread(out/'weights.tif'))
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


@pytest.mark.parametrize('mode', ['siril', 'nebula', 'airglow-green'])
def test_siril_workflow_keeps_reference_and_mask_independent_of_json_key_order(tmp_path,capsys,mode):
    from tests.test_workflow import pair, run
    folder = tmp_path/'云气素材'
    spec = pair(folder)
    base, ref = field(shape=(270,384))
    if mode != 'siril':
        channel = 1 if mode == 'airglow-green' else 0
        ref = np.repeat(np.rint(base[...,1:2]*65535).astype('u2'), 3, axis=2)
        ref[65:105,120:175,channel] += 2700
    with tifffile.TiffFile(folder/'底图.tif') as t:
        icc = t.pages[0].tags.valueof(34675)
    raw = np.rint(base*65535).astype('u2')
    tifffile.imwrite(folder/'底图.tif',raw,photometric='rgb',iccprofile=icc,metadata=None)
    tifffile.imwrite(folder/'参考.tif',ref,photometric='rgb',metadata=None)
    mask = np.zeros(raw.shape[:2],'u1')
    mask[181:] = 255
    tifffile.imwrite(folder/'地景.tif',mask,metadata=None)
    sky = dict(mode=mode,strength=.4,protectMask='地景.tif',source='参考.tif',layers=True)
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
