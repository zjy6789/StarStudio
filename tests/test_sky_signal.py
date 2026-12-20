import json
import time

import numpy as np
import pytest
import tifffile

from backend.cli import main
from backend.server import Store
from backend.sky_signal import local_enhance


def field(channel, width=640):
    y, x = np.mgrid[:384, :width].astype('f4')
    sky = .32 + x*.00007
    rgb = np.dstack([sky*.84, sky, sky*1.09])
    if channel is not None:
        rgb[..., channel] += .052*np.exp(-((x-250)**2+(y-174)**2)/(2*28**2))
    return rgb


@pytest.mark.parametrize('mode,channel', [('nebula', 0), ('airglow-green', 1), ('airglow-red', 0)])
def test_local_chroma_rejects_global_cast_and_unrelated_hue(mode, channel):
    pixels = field(channel)
    original = pixels.copy()
    result, mask, stats = local_enhance(pixels, mode, .5)
    np.testing.assert_array_equal(pixels, original)
    assert result[174, 250, channel] > original[174, 250, channel]+.002
    assert mask[174, 250] > .3 and mask[150, 540] == 0
    assert stats['mode'] == mode and 0 < stats['coverage'] < .3
    for other in [None, 1-channel]:
        opposite = field(other)
        out, weights, _ = local_enhance(opposite, mode, 1)
        assert not np.any(weights[:, 210:290]) and np.array_equal(out[:, 210:290], opposite[:, 210:290])


def test_green_airglow_recovers_broad_low_sky_on_both_sides_without_coloring_land():
    y, x = np.indices((400,640), dtype='f4')
    rgb = np.full((400,640,3), .34, 'f4')
    # A blue sky with a green excess over the mean, even when blue is strongest.
    rgb[...,0] -= .06
    rgb[...,2] += .06
    rgb[...,1] += .025*np.clip((y-115)/125,0,1)*np.clip((abs(x-320)-85)/85,0,1)
    rgb[(x>440) & (y>350-.25*(x-440))] = [.055,.18,.06]
    out, mask, _ = local_enhance(rgb,'airglow-green',.25)
    delta = out-rgb
    for area in (np.s_[275:355,30:130], np.s_[256:286,502:601]):
        assert delta[area][...,1].mean() > .009
        assert mask[area].mean() > .65
    for area in (np.s_[:80], np.s_[260:,280:360], np.s_[365:,490:]):
        assert not mask[area].any() and not delta[area].any()
    np.testing.assert_array_equal(local_enhance(np.full_like(rgb,[.215,.35,.24]),'airglow-green',.5)[0],
                                  np.full_like(rgb,[.215,.35,.24]))


def test_candidate_map_is_soft_preserves_alpha_and_respects_protected_pixels():
    img = np.dstack([field(0), np.ones((384, 640), 'f4')])
    protect = np.zeros((384, 640, 1), 'f4')
    protect[:, :240] = 1
    half, mask, _ = local_enhance(img, 'nebula', .5, protection=protect)
    full, _, _ = local_enhance(img, 'nebula', 1, protection=protect)
    np.testing.assert_allclose(half, (full+img)*.5, atol=1e-7)
    np.testing.assert_array_equal(half[..., 3], img[..., 3])
    assert np.array_equal(half[:, :240], img[:, :240]) and not mask[:, :240].any()
    assert mask.shape == img.shape[:2] and np.count_nonzero((mask > 0) & (mask < 1)) > 100
    assert 0 <= full.min() <= full.max() <= 1


@pytest.mark.parametrize('mode', ['milkyway', 'nebula', 'airglow-green', 'airglow-red'])
def test_no_new_detail_in_blank_sky_or_zero_strength(mode):
    uniform = np.full((230, 317, 3), [.23, .14, .18], dtype='f4')
    out, mask, _ = local_enhance(uniform, mode, 1)
    np.testing.assert_array_equal(out, uniform)
    assert not np.any(mask)
    pixels = field(0)
    out, _, _ = local_enhance(pixels, mode, 0)
    np.testing.assert_array_equal(out, pixels)
    with pytest.raises(InterruptedError):
        local_enhance(pixels, mode, 1, canceled=lambda: True)


def test_milkyway_preserves_chroma_and_avoids_bright_cores_and_noise():
    rgb = field(None)
    y, x = np.mgrid[:384, :640]
    texture = 1+.12*np.sin(x/17.)*np.exp(-((y-140)/68)**2)
    rgb *= texture[..., None]
    rgb[82:90, 92:110] = 1
    out, mask, _ = local_enhance(rgb, 'milkyway', .5)
    np.testing.assert_allclose(out[..., 0]/out[..., 1], rgb[..., 0]/rgb[..., 1], atol=1e-6)
    assert out[140, :, 1].std() > rgb[140, :, 1].std()
    np.testing.assert_array_equal(out[82:90, 92:110], rgb[82:90, 92:110])
    assert not mask[82:90, 92:110].any()
    noisy = .23+np.random.default_rng(141).normal(0, .004, rgb.shape).astype('f4')
    changed, _, _ = local_enhance(noisy, 'milkyway', 1)
    assert changed.std() < 1.04*noisy.std()


def test_two_detail_components_are_independent_but_match_full_composite():
    rgb = field(None)
    y, x = np.mgrid[:384, :640]
    rgb *= (1+.11*np.sin(x/17.)+.02*np.sin(y/2.5))[...,None]
    rgb[50:70,40:75] = 1
    protect = np.zeros((384,640,1),'f4')
    protect[:,400:] = 1
    layers = {}
    result, mask, _ = local_enhance(rgb,'milkyway',.4,protection=protect,layers=layers)
    assert set(layers)=={'structure','texture'}
    for plane in layers.values():
        assert plane.std() > .0001 and np.isfinite(plane).all()
        assert not plane[50:70,40:75].any() and not plane[:,400:].any()
    np.testing.assert_allclose(rgb*(1+.4*sum(layers.values()))[...,None],result,atol=1e-7)
    assert not mask[:,400:].any()


def test_milkyway_recovers_faint_coherent_detail_below_the_pixel_noise():
    y, x = np.mgrid[:768,:1024]
    cloud = .006*np.cos(x/15.)+.004*np.cos(y/2.9)
    noise = np.random.default_rng(130).normal(0,.021,cloud.shape)
    def transfer(signal):
        rgb = np.repeat((.36+signal)[...,None],3,axis=2).astype('f4')
        out, _, _ = local_enhance(rgb,'milkyway',.4)
        return out[...,1]-rgb[...,1]
    delta = transfer(noise+cloud)
    for template in [np.cos(x/15.),np.cos(y/2.9)]:
        assert np.mean(delta*template) > .04*np.mean(cloud*template)
    noise_only = transfer(noise)
    assert (noise_only+noise).std()<1.02*noise.std()
    assert abs(noise_only.mean()) < .0001


def test_unstructured_noise_or_lamp_does_not_light_up_the_sky():
    noisy = .23+np.random.default_rng(7).normal(0, .006, (512, 768, 3)).astype('f4')
    noisy[180:188, 198:206] = [1., .7, .08]
    noisy[200:207, 204:210] = 0
    for mode in ('nebula', 'airglow-green', 'airglow-red'):
        out, mask, _ = local_enhance(noisy, mode, .7)
        np.testing.assert_array_equal(out[180:188, 198:206], noisy[180:188, 198:206])
        np.testing.assert_array_equal(out[200:207, 204:210], noisy[200:207, 204:210])
        assert mask.mean() < .001
        assert np.isfinite(out).all() and 0 <= out.min() <= out.max() <= 1


@pytest.mark.parametrize('mode,channel', [('nebula',0),('airglow-red',0),('airglow-green',1)])
def test_compact_colored_trail_does_not_create_rings_or_remove_diffuse_cloud(mode, channel):
    # An isolated blink, a broken line, and a point touching the frame edge.
    img = field(channel)
    y, x = np.indices(img.shape[:2])
    before, _, _ = local_enhance(img, mode, .4)
    area = np.zeros(img.shape[:2],bool)
    for cx, cy in [(95,58),(360,191),(421,226),(488,265),(559,309),(636,354)]:
        r2 = (x-cx)**2+(y-cy)**2
        img[...,channel] += .68*np.exp(-r2/7.)
        area |= r2<16**2
    np.clip(img,0.,1.,out=img)
    result, mask, _ = local_enhance(img, mode, .4)
    assert np.max(result[area]-img[area])<.0006
    assert np.max(mask[area])<.03
    assert result[174,250,channel] >= before[174,250,channel]-.00015
    assert result[174,250,channel] > img[174,250,channel]+.001


@pytest.mark.parametrize('mode', ['milkyway','nebula','airglow-green'])
def test_protected_foreground_cannot_generate_a_band_in_the_sky(mode):
    base = np.full((400,640,3),.34,'f4')
    protect = np.zeros((400,640,1),'f4')
    protect[287:] = 1.
    base[287:303,:,1 if mode=='airglow-green' else 0] += .15
    out, weights, _ = local_enhance(base,mode,1,protection=protect)
    np.testing.assert_allclose(out,base,rtol=0,atol=1e-6)
    assert not weights.any()


@pytest.mark.parametrize('mode', ['nebula','airglow-green','airglow-red','milkyway'])
def test_moving_feather_across_gradient_cannot_invent_a_signal(mode):
    y, x = np.indices((392, 583), dtype='f4')
    base = np.full((*y.shape, 3), .30, 'f4')
    channel = 1 if mode == 'airglow-green' else 0
    base[...,channel] += .0004*y + .065*np.exp(-((x-205)**2+(y-85)**2)/(2*19**2))
    reference = {}
    full, weights, _ = local_enhance(base, mode, .4, layers=reference)
    for edge in (205, 245):
        protect = np.clip((y-edge)/12, 0, 1)
        bands = {}
        out, scope, _ = local_enhance(base, mode, .4, protection=protect[...,None], layers=bands)
        for name, signal in bands.items():
            limit = reference[name]*(1-protect[...,None] if signal.ndim==3 else 1-protect)
            assert np.all(signal >= np.minimum(0, limit)-1e-7)
            assert np.all(signal <= np.maximum(0, limit)+1e-7)
        limit = (full-base)*(1-protect[...,None])
        assert np.all(out-base >= np.minimum(0, limit)-1e-7)
        assert np.all(out-base <= np.maximum(0, limit)+1e-7)
        assert np.all(scope <= weights+1e-6)
        assert out[85,205,channel]-base[85,205,channel] > .9*(full[85,205,channel]-base[85,205,channel]) > 0


def test_input_limits():
    v = field(0)
    for mode, strength in [('nebula', 1.1), ('green', .2), ('milkyway', True), ('nebula', float('nan'))]:
        with pytest.raises(ValueError):
            local_enhance(v, mode, strength)
    with pytest.raises(ValueError):
        local_enhance(v, 'nebula', .5, protection=v)
    with pytest.raises(ValueError):
        local_enhance(np.dstack([v, np.zeros(v.shape[:2], 'f4')]), 'nebula', .5)


@pytest.mark.parametrize('mode', ['milkyway', 'airglow-green', 'nebula'])
def test_sky_adjustment_encodes_only_its_change_from_the_original(tmp_path, mode):
    raw = np.rint(field(1 if mode=='airglow-green' else 0)*65535).astype('<u2')
    h, w = raw.shape[:2]
    store = Store(tmp_path/'bridge')
    key = store.create(w, h, 4)
    store.images[key]['upload16'] = True
    store.upload_band(key, 'image', dict(y=0, rows=h, format='u16', opaque='1'), raw.tobytes())
    base = store.get(key).copy()
    expected, _, _ = local_enhance(base, mode, 1)
    jid = store.job(dict(op='enhance', image=key, mode=mode, strength=1, difference=True))
    for _ in range(80):
        job = store.status(jid,'done')
        if job['state'] not in ('queued','running'):
            break
    assert job['state']=='done', job
    result = job['result']
    assert result['difference'] is True
    pixels = store.get(result['image'])
    np.testing.assert_allclose(base[..., :3]+2*pixels[..., :3]-1, expected[..., :3], rtol=0, atol=2e-7)
    np.testing.assert_array_equal(pixels[..., 3], 1)
    np.testing.assert_array_equal(base, store.get(key))
    store.release_images()


def test_direct_cli_and_bridge_offer_matching_weights_and_respect_selections(tmp_path, capsys):
    raw = np.rint(field(0)*65535).astype('<u2')
    h, w = raw.shape[:2]
    file, out = tmp_path/'无星 底图.tif', tmp_path/'增强'
    tifffile.imwrite(file, raw, photometric='rgb', metadata=None)
    args = ['enhance', str(file), '--allow-untagged', '--mode', 'nebula', '--output', str(out), '--json']
    assert main([*args, '--aligned-only']) == 2 and not out.exists()
    capsys.readouterr()
    assert main([*args, '--dry-run']) == 0 and not out.exists()
    capsys.readouterr()
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['signal']['spectralIdentification'] is False and not report['autoAlign']
    expected, weights = tifffile.imread(out/'enhanced.tif'), tifffile.imread(out/'weights.tif')
    assert weights.shape == (h, w) and weights[174, 250] > 0
    store = Store(tmp_path/'bridge')
    key = store.create(w, h, 4)
    store.images[key]['upload16'] = True
    store.upload_band(key, 'image', dict(y=0, rows=h, format='u16', opaque='1'), raw.tobytes())
    for selected in (False, True):
        mask = store.save(np.ones((h, w, 1), 'f4')) if selected else None
        jid = store.job(dict(op='enhance', mode='nebula', image=key, protection=mask))
        end = time.monotonic()+10
        while store.jobs[jid]['state'] in ('queued', 'running') and time.monotonic() < end:
            time.sleep(.01)
        assert store.jobs[jid]['state'] == 'done', store.jobs[jid]
        result = store.jobs[jid]['result']
        data = store.image_band(result['image'], 'image', 0, h, 'u16')
        np.testing.assert_array_equal(np.frombuffer(data, '<u2').reshape(h, w, 4)[..., :3], raw if selected else expected)
        data = store.image_band(result['weightImage'], 'image', 0, h, 'rgb16')
        view = np.frombuffer(data, '<u2').reshape(h, w, 3)
        np.testing.assert_array_equal(view[:, :, 0], weights*int(not selected))
        assert (view == view[..., :1]).all()
        store.delete(result['image'])
        assert result['weightImage'] not in store.images
    store.release_images()


@pytest.mark.parametrize('dtype', ['uint8','uint16','float32'])
def test_file_protection_matches_selection_and_reports_feathered_coverage(tmp_path, capsys, dtype):
    raw = np.rint(field(0)*65535).astype('<u2')
    file, mask, out = tmp_path/'底.tif', tmp_path/'保护 选区.tif', tmp_path/'增强'
    tifffile.imwrite(file, raw, photometric='rgb', metadata=None)
    weights = np.zeros(raw.shape[:2], 'f4')
    weights[:, :240] = 1
    weights[:, 240:260] = .5
    scale = 1 if dtype=='float32' else np.iinfo(dtype).max
    plane = (weights*scale).astype(dtype)
    tifffile.imwrite(mask, plane, photometric='minisblack', metadata=None)
    args = ['enhance',str(file),'--allow-untagged','--mode','nebula','--layers',
            '--protect-mask',str(mask),'--output',str(out),'--json']
    assert main([*args,'--dry-run'])==0 and not out.exists()
    check = json.loads(capsys.readouterr().out)
    assert check['protection']['whiteMeans']=='protect' and check['protection']['dtype']==dtype
    assert main(args)==0
    report = json.loads(capsys.readouterr().out)
    assert report['protection']['coverage']==pytest.approx(np.mean(plane/scale), abs=1e-6)
    assert report['signal']['protected'] and len(report['inputHashes'])==2
    expected, scope, _ = local_enhance(raw.astype('f4')/65535,'nebula',.35,
                                       protection=plane[...,None].astype('f4')/scale)
    from backend.star_processing import encode16
    np.testing.assert_array_equal(tifffile.imread(out/'enhanced.tif'), encode16(expected))
    np.testing.assert_array_equal(tifffile.imread(out/'weights.tif'), encode16(scope))
    assert np.all(tifffile.imread(out/'nebula.tif')[:,:240]==32768)
    np.testing.assert_array_equal(tifffile.imread(mask),plane)


@pytest.mark.parametrize('fault', ['dimensions','rgb','inverted','nan','over','rotate','multipage'])
def test_bad_protection_never_creates_a_result(tmp_path,capsys,fault):
    file, mask, out = tmp_path/'底.tif', tmp_path/'保护.tif', tmp_path/'增强'
    raw = np.rint(field(0)*65535).astype('<u2')
    tifffile.imwrite(file,raw,photometric='rgb',metadata=None)
    data = np.zeros(raw.shape[:2], 'f4')
    if fault=='dimensions': data = data.T
    if fault=='rgb': data = raw
    if fault=='nan': data[-1,0] = np.nan
    if fault=='over': data[0,0] = 1.02
    if fault=='multipage': data = np.stack((data,data))
    tifffile.imwrite(mask,data,photometric={'rgb':'rgb','inverted':'miniswhite'}.get(fault,'minisblack'),
                     extratags=[(274,'H',1,3,False)] if fault=='rotate' else None,metadata=None)
    assert main(['enhance',str(file),'--allow-untagged','--mode','nebula','--protect-mask',str(mask),
                 '--output',str(out),'--json','--dry-run'])==3
    assert '保护' in json.loads(capsys.readouterr().out)['error']['message']
    assert not out.exists()
