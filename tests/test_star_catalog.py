import numpy as np
import pytest

from backend.star_catalog import _extract, detect, illuminate
from backend.star_processing import (
    encode16, preview_region, process_stars, processing_source, star_basis,
)


def field():
    image = np.zeros((260, 332, 4), np.float32)
    image[..., -1] = 1
    y, x = np.indices(image.shape[:2])
    for i, (p, r, tint) in enumerate([(1.6, 4, (1., .73, .42)), (.82, 3, (.4, .6, 1.)),
                                      (.33, 1.8, (.9, 1., .8)), (.13, 1., (1., 1., 1.))]):
        light = p*np.exp(-((x-55-70*i)**2+(y-131)**2)/(2*r*r))
        image[..., :3] += np.minimum(light[..., None]*tint, 1.)
    image[129:134, 53:58, :3] = 1
    return image


def effects(**kwargs):
    return dict(reduction=dict(enabled=True, strength=.7, dim=.6, bright=.75),
                glow=dict(dict(enabled=True, adaptive=1, selection=.05, color=1, radius=4), **kwargs))


def test_detect_before_reduction_and_color_from_unclipped_wings(tmp_path):
    pixels = field()
    before = pixels.copy()
    cache = processing_source({}, 42)
    settings = effects()
    result, info = process_stars(pixels, settings, tmp_path, cache=cache)
    assert info['detectedStars'] == 4
    assert info['selectedStars'] >= 3
    assert np.array_equal(before, pixels)
    halo = cache['glow']['halo']
    catalog = cache['catalog']
    assert halo[131, 55, 0] > halo[131, 55, 1] > halo[131, 55, 2]
    assert halo[131, 125, 0] < halo[131, 125, 1] < halo[131, 125, 2]
    settings['reduction']['strength'] = .05
    changed, _ = process_stars(pixels, settings, tmp_path, cache=cache)
    assert not np.array_equal(result, changed)
    assert cache['glow']['halo'] is halo
    assert star_basis(pixels, settings, cache)['maxDelta'] == 1
    settings['glow']['strength'] = .15
    process_stars(pixels, settings, tmp_path, cache=cache)
    assert cache['glow']['halo'] is halo
    settings['glow']['selection'] = 1
    _, info = process_stars(pixels, settings, tmp_path, cache=cache)
    assert info['selectedStars'] == 1
    assert cache['catalog'] is catalog and cache['glow']['halo'] is not halo
    assert cache['glow']['halo'][131, 125, 2] < 1e-7
    processing_source(cache, 43)
    assert 'catalog' not in cache


def test_selection_view_displays_only_weighted_seeds_without_destroying_the_cached_halo(tmp_path):
    pixels = field()
    cache = processing_source({}, 11)
    opts = effects(selection=1.)
    full, _ = process_stars(pixels, opts, tmp_path, cache=cache)
    halo = cache['glow']['halo']
    view, details = process_stars(pixels, opts, tmp_path, cache=cache, selection_only=True)
    assert details['selectionOnly'] and details['selectedStars'] == 1
    assert view[131, 55, 0] > .7 and view[131, 125, 1] == 0
    assert view[131, 70, 0] == 0 and full[131, 70, 0] > 0
    assert np.all(view[..., -1] == 1)
    other, details = process_stars(pixels, effects(selection=0), tmp_path, cache=cache, selection_only=True)
    assert details['selectedStars'] == 4 and other[131, 125, 1] > .3
    same, again = process_stars(pixels, opts, tmp_path, cache=cache)
    assert cache['glow']['halo'] is halo
    np.testing.assert_array_equal(full, same)
    assert again['selectedStars'] == 1
    with pytest.raises(ValueError, match='筛选'):
        process_stars(pixels, effects(adaptive=0), tmp_path, cache=cache, selection_only=True)


def test_saturation_is_continuous_at_constant_light_and_no_color_guesses():
    pixels = field()
    pixels[80:89, 246:255, :3] = 1
    catalog = detect(pixels, 3, lambda: None)
    luma = np.array([.2126, .7152, .0722])
    samples = []
    for color in [0, .5, 1, 1.5, 2]:
        (pos, values), = illuminate(catalog, 0, color, lambda: None)[0].values()
        samples.append(values[pos == 131*332+55][0])
        np.testing.assert_allclose(values[pos == 84*332+250][0], 1., atol=1e-6)
    assert np.all(np.diff(np.ptp(samples, axis=1)) > 0)
    np.testing.assert_allclose(np.asarray(samples) @ luma, 1., atol=1e-5)


def test_smooth_relative_selection_and_more_flux_for_larger_clipped_stars():
    pixels = field()
    pixels[125:138, 119:132, :3] = 1.
    catalog = detect(pixels, 3, lambda: None)
    totals = []
    for s in np.linspace(0., 1., 201):
        blocks, _ = illuminate(catalog, s, 1., lambda: None)
        totals.append(sum(float(v.sum()) for _, v in blocks.values()))
    change = np.diff(totals)
    assert np.max(change) <= .0001 and np.min(change) < 0
    assert -np.min(change) < .12*(totals[0]-totals[-1])


def test_adaptive_viewport_consults_the_full_catalog(tmp_path):
    pixels = field()
    cache = processing_source({}, 1)
    box = [96, 95, 184, 169]
    settings = effects()
    assert preview_region(pixels, box, settings, tmp_path, cache, lambda: False) is None
    process_stars(pixels, settings, tmp_path, cache=cache)
    settings['glow'].update(color=1.7, selection=1.)
    tile = preview_region(pixels, box, settings, tmp_path, cache, lambda: False)
    full, _ = process_stars(pixels, settings, tmp_path)
    np.testing.assert_allclose(tile[30:45, 23:40, :3], encode16(full[125:140, 119:136, :3]), rtol=0, atol=1)
    assert cache['glow_selection']['count'] == 1
    # Changing the reduction radius needs a fresh reduction target.
    settings['reduction']['radius'] = 2
    assert preview_region(pixels, box, settings, tmp_path, cache, lambda: False) is None


@pytest.mark.parametrize('adaptive',[0,1])
def test_gray_viewport_preserves_negative_corrections_when_light_changes(tmp_path, adaptive):
    pixels = field()
    pixels[..., :3] = .5 + pixels[..., :3]*.5
    pixels[129:134, 100:105, :3] = [.4, .41, .36]
    pixels.flags.writeable = False
    cache = processing_source({}, 'gray', encoding='gray')
    cfg = effects(adaptive=adaptive)
    box = [51,65,189,188]
    args = (pixels,box,cfg,tmp_path,cache,lambda:False,'gray')
    assert preview_region(*args) is None
    cache['opaque16'] = pixels
    process_stars(pixels,cfg,tmp_path,cache=cache,encoding='gray')
    for change in ({'strength':.4},{'color':1.6,'selection':.15,'radius':3}):
        cfg['glow'].update(change)
        tile = preview_region(*args)
        full, _ = process_stars(pixels,cfg,tmp_path,encoding='gray')
        np.testing.assert_allclose(tile[32:-32,32:-32],encode16(full[97:156,83:157]),rtol=0,atol=1)
        assert tile[66,50,0] < 32768


def test_adaptive_stripe_boundaries_match_full_gaussian_support(tmp_path):
    from backend.star_processing import _diffuse, _restore_glow_source
    pixels = np.zeros((1031, 1960, 3), 'f4')
    pixels[897:, :332] = field()[:134, :, :3]
    cache = {}
    process_stars(pixels, effects(radius=2), tmp_path, cache=cache)
    source = _restore_glow_source(pixels, cache['glow_selection']['blocks'], lambda: False)
    expected = _diffuse(source, 2, .35, lambda: False, False)
    np.testing.assert_array_equal(cache['glow']['halo'], expected)


@pytest.mark.parametrize('radius,spread',[(4,0),(12,.35),(48,1),(120,.8)])
def test_full_adaptive_glow_preserves_reflected_edges_and_matches_double_precision(radius, spread):
    from scipy.ndimage import gaussian_filter
    from backend.star_processing import _adaptive_halo
    # Uneven dimensions, independent colors, and a star touching each boundary.
    pixels = np.zeros((67,103,3),'f4')
    pixels[0:3, -5:] = [1.2, .63, .02]
    pixels[-2:, :7] = [.04, .72, 1.2]
    pixels[30:33, 70:74] = [.92, .9, 1.]
    blocks = {}
    for y in range(0,len(pixels),23):
        part = pixels[y:y+23].reshape(-1,3)
        ids = np.flatnonzero(part.max(1))
        blocks[y] = (ids,part[ids])
    cache = dict(glow_selection=dict(key='test',blocks=blocks))
    _adaptive_halo(pixels,None,('test',radius,spread),cache,lambda:False)
    halo = cache['glow']['halo']
    def blur(r):
        return gaussian_filter(pixels.astype('f8'), (r,r,0),mode='reflect',truncate=4)
    reference = (1-spread)*blur(radius)+spread*blur(3*radius)
    assert halo.dtype == np.float32 and halo.min() >= 0
    np.testing.assert_allclose(halo,reference,rtol=1e-7,atol=1e-12)
    np.testing.assert_array_equal(encode16(halo),encode16(reference.astype('f4')))


def test_interrupted_full_glow_keeps_selection_but_not_a_partial_result(tmp_path,monkeypatch):
    from backend import star_processing
    cache = processing_source({}, 'stars')
    stop = False
    def first_channel(*args,**kwargs):
        nonlocal stop
        stop = True
    monkeypatch.setattr(star_processing, '_cosine_glow', first_channel)
    with pytest.raises(InterruptedError):
        process_stars(field(),effects(),tmp_path,cache=cache,canceled=lambda:stop)
    assert 'glow_selection' in cache and 'glow' not in cache


def test_bright_objects_on_tile_boundaries_have_one_complete_footprint():
    import sep
    y, x = np.indices((650, 1080))
    light = np.zeros(x.shape, 'f4')
    for px, py in [(511, 512), (526, 519), (1024, 511), (512, 100), (100, 513)]:
        light += .8*np.exp(-((x-px)**2+(y-py)**2)/22)
    whole, labels = sep.extract(light, .012, minarea=4, segmentation_map=True)
    tiled, indices = _extract(light, .012, lambda: None)
    assert len(tiled) == len(whole) == 5
    np.testing.assert_array_equal(indices > 0, labels > 0)
    # SEP can legitimately assign a different faint wing to either neighbour.
    np.testing.assert_allclose(np.sort(tiled['flux']), np.sort(whole['flux']), rtol=.01)
    for i, obj in enumerate(tiled):
        assert indices[obj['ypeak'], obj['xpeak']] == i+1
    catalog = detect(light[..., None], 1, lambda: None)
    again = detect(light[..., None], 1, lambda: None)
    for row, block in catalog['blocks'].items():
        for a, b in zip(block, again['blocks'][row]):
            np.testing.assert_array_equal(a, b)


def test_crowded_glow_recovers_across_the_boundary_and_keeps_an_isolated_faint_star():
    import cv2
    import sep

    # Only the right tile exceeds SEP's sub-object limit. Using a higher
    # threshold there alone would leave the other half fused into a few stars.
    sources = np.zeros((256, 512), 'f4')
    group = sources[62:240:6, 172:510:6]
    group[:] = np.random.default_rng(4).uniform(.4, .98, group.shape)
    sources[28, 59] = .12
    light = cv2.GaussianBlur(sources, (9, 9), 1.14)*8
    before = light.copy()
    limit = sep.get_sub_object_limit()
    objects, labels = _extract(light, .012, lambda: None, size=256)
    assert sep.get_sub_object_limit() == limit
    assert labels[28, 59] > 0
    peaks = labels[62:240:6, 172:510:6]
    for part in (peaks[:, :14], peaks[:, 14:]):
        assert np.unique(part[part > 0]).size > .70*part.size
    assert np.median(objects['a']) < 2
    np.testing.assert_array_equal(light, before)


@pytest.mark.parametrize('workers', [1, 2])
def test_catalog_progress_counts_finished_and_empty_tiles_including_parallel_tail(workers):
    light = np.zeros((80, 400), 'f4')
    light[20:26, 22:28] = .6
    light[26:32, 234:240] = .7
    events = []
    objects, _ = _extract(light, .012, lambda: None, size=100, workers=workers,
                          progress=lambda *args: events.append(args))
    assert len(objects) == 2
    assert events == [(n, 4, False) for n in range(5)]


def test_catalog_checks_the_densest_tile_first_and_does_not_retry_unrelated_errors(monkeypatch):
    import sep
    light = np.zeros((96, 288), 'f4')
    light[20, 20] = .2
    light[:, 192:] = .6
    peaks = []

    def fail(field, *args, **kwargs):
        peaks.append(float(field.max()))
        raise RuntimeError('unrelated error')

    monkeypatch.setattr(sep, 'extract', fail)
    with pytest.raises(RuntimeError, match='unrelated error'):
        _extract(light, .012, lambda: None, size=96)
    assert peaks == pytest.approx([.6])


def test_dense_catalog_is_independent_of_worker_count_and_scheduling():
    import cv2
    rng = np.random.default_rng(7)
    # Blends around tile edges exercise SEP's randomized assignment of faint wings.
    image = np.zeros((420, 570), 'f4')
    image[rng.integers(420, size=1500),rng.integers(570, size=1500)] = rng.uniform(.35,1,1500)
    image = cv2.GaussianBlur(image, (15,15), 1.8)
    ref, labels = _extract(image,.003,lambda:None,192,workers=1)
    objects, parallel = _extract(image,.003,lambda:None,192,workers=2)
    assert len(ref)>100
    np.testing.assert_array_equal(ref, objects)
    np.testing.assert_array_equal(labels, parallel)


def test_denied_worker_launch_falls_back_but_cancellation_does_not(monkeypatch):
    from backend import star_catalog
    calls = []
    def unavailable(*args, **kwargs):
        calls.append(1)
        raise failure

    pixels = field()
    reference = detect(pixels, 3, lambda: None)
    monkeypatch.setattr(star_catalog, '_worker_count', lambda *args: 4)
    monkeypatch.setattr(star_catalog, 'ProcessPoolExecutor', unavailable)
    for failure in (PermissionError(), star_catalog.BrokenProcessPool()):
        result = detect(pixels, 3, lambda: None)
        np.testing.assert_array_equal(result['colors'], reference['colors'])
        np.testing.assert_array_equal(result['fraction'], reference['fraction'])
    failure = InterruptedError()
    with pytest.raises(InterruptedError):
        detect(pixels, 3, lambda: None)
    assert len(calls) == 3


def test_importing_from_another_script_never_spawns_it_again(monkeypatch):
    import sys
    from backend import star_catalog
    monkeypatch.setattr(sys.modules['__main__'], '__file__', __file__)
    monkeypatch.setattr(star_catalog.os, 'cpu_count', lambda: 8)
    assert star_catalog._worker_count(24_000_000, np.ones(500), .01) == 1


def test_interrupted_detection_stops_before_requesting_the_whole_field():
    ticks = 0
    def stop():
        nonlocal ticks
        ticks += 1
        if ticks == 4:
            raise InterruptedError
    with pytest.raises(InterruptedError):
        _extract(np.ones((1024, 1000),'f4'),2.,stop,192,workers=2)
    assert ticks == 4


@pytest.mark.parametrize('channels', [1, 2, 3, 4])
def test_empty_or_hidden_stars_do_not_light_the_frame(tmp_path, channels):
    pixels = np.zeros((128, 128, channels), np.float32)
    if channels % 2 == 0:
        pixels[80:89, 80:89, :-1] = 1
        pixels[:70, :, -1] = 1
    out, info = process_stars(pixels, effects(), tmp_path, cache={})
    assert info['selectedStars'] == 0
    np.testing.assert_array_equal(out, pixels)
