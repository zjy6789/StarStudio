import numpy as np
import pytest

from backend.star_processing import encode16, preview_region, processing_source, process_region, process_stars, region_bounds


@pytest.mark.parametrize('base,radius,strength', [(1, .1, 1), (1, .65, .35), (.4, .8, .25), (.4, .25, 0)])
def test_subpixel_display_opacity_uses_product_of_amount_and_radius(tmp_path, base, radius, strength):
    from backend.star_processing import star_basis, star_basis_band

    image = np.random.default_rng(35).random((149, 192, 4), dtype=np.float32)
    image[..., 3] = 1
    settings = dict(reduction=dict(enabled=True, radius=base, threshold=.15, protect=.65))
    cache = {}
    process_stars(image, settings, tmp_path, cache=cache)
    basis = star_basis(image, settings, cache)
    high = star_basis_band(image, cache, basis, 1, slice(None)).astype(np.float32)
    low = encode16(image[..., :3]).astype(np.float32)
    settings['reduction'].update(strength=strength, radius=radius)
    expected = encode16(process_stars(image, settings, tmp_path)[0][..., :3])
    interpolated = low+(high-low)*(strength*radius/base)
    np.testing.assert_allclose(np.rint(interpolated), expected, atol=1, rtol=0)


@pytest.mark.parametrize('amount', [0, .35, 1])
@pytest.mark.parametrize('radius', [1.5, 12])
def test_changed_endpoints_rebuild_both_full_bands_from_the_packed_result(tmp_path, amount, radius):
    from backend.star_processing import star_basis, star_basis_band, star_basis_changes
    pixels = np.zeros((283, 376, 4), np.float32)
    pixels[..., 3] = 1
    pixels[::7, ::5, :3] = np.random.default_rng(24).random(pixels[::7, ::5, :3].shape)
    pixels[160:, :, :3] = 0
    pixels[0, 0, :3] = 1
    cache = {}
    settings = dict(reduction=dict(enabled=True, strength=amount, radius=1.2),
                    glow=dict(enabled=True, strength=2, radius=radius))
    exact, _ = process_stars(pixels, settings, tmp_path, cache=cache)
    basis = star_basis(pixels, settings, cache)
    for rows in [slice(0, 113), slice(113, 173), slice(173, 283)]:
        changes = star_basis_changes(pixels, cache, basis, rows)
        ids = changes[:, :2].copy().view('<u4').ravel()
        assert len(ids) < pixels[rows].shape[0]*pixels.shape[1]//10
        if rows.start == 173:
            assert not len(ids)
        for end in [0, 1]:
            rgb = encode16(exact[rows])[..., :3].copy()
            rgb.reshape(-1, 3)[ids] = changes[:, 2+end*3:5+end*3]
            np.testing.assert_array_equal(rgb, star_basis_band(pixels, cache, basis, end, rows))
    cache['reduction']['lum'].fill(.5)
    cache['reduction']['eroded'].fill(0)
    assert star_basis_changes(pixels, cache, basis, slice(None)) is None


def test_large_stripes_of_each_warm_layer_match_the_unsplit_formulas():
    from backend.star_processing import apply_glow, eroded_luminance, luminance, reduce_rgb, star_basis_band

    rng = np.random.default_rng(89)
    image = rng.random((518, 2049, 4), dtype=np.float32)
    image[250:450, :, :3] = 0
    image[::7, ::11, :3] = .65
    image[..., 3] = 1
    lum = luminance(image[..., :3])
    eroded = eroded_luminance(lum, 2)
    halo = rng.random(image[..., :3].shape, dtype=np.float32)*.025
    for source in [image, lum, eroded, halo]:
        source.flags.writeable = False
    cache = dict(reduction=dict(lum=lum, eroded=eroded), glow=dict(halo=halo))
    rows = slice(3, 515)
    options = dict(strength=.35, threshold=.01, protect=.8)
    for mode, end, amount, strength in [('joint', 0, 1., None), ('joint', 1, None, 1.8),
                                        ('glow', 0, .35, .1), ('glow', 1, .35, 1.7),
                                        ('reduction', 0, 0., .9), ('reduction', 1, 1., .9)]:
        basis = dict(mode=mode, width=1.8, reduction=options, interval=[.1, 1.7],
                     glow=None if mode == 'joint' else .9)
        if amount is None:
            rgb = -np.expm1(-strength*halo[rows])
        else:
            rgb = image[rows, :, :3].copy()
            reduce_rgb(rgb, lum[rows], eroded[rows], amount, .01, .8)
            if strength:
                apply_glow(rgb, halo[rows], strength)
        expected = encode16(np.clip(rgb, 0, 1))
        np.testing.assert_array_equal(star_basis_band(image, cache, basis, end, rows), expected)


def test_region_bounds_follow_finite_support_and_true_image_edges():
    shape, box = (4040, 6064, 4), (2000, 1500, 2512, 2012)
    settings = dict(reduction=dict(enabled=True, radius=1.5), glow=dict(enabled=True, radius=12))
    assert region_bounds(shape, box, settings) == (1854, 1354, 2658, 2158)
    settings['glow']['spread'] = 0
    assert region_bounds(shape, box, settings) == (1950, 1450, 2562, 2062)
    settings['glow'].update(radius=120, spread=.35)
    assert region_bounds(shape, (0, 0, 512, 512), settings) == (0, 0, 1954, 1954)
    assert region_bounds(shape, (6063, 4039, 6064, 4040), settings) == (4621, 2597, 6064, 4040)
    assert region_bounds(shape, box, {'coma': {'enabled': True}}) is None
    for invalid in [(-1, 0, 10, 20), (0, 0, 0, 10), (True, 0, 32, 32), (1.2, 0, 20, 30),
                    (0, 0, 6065, 2), (0, 0, 2, 4041), (1, 2, 3)]:
        with pytest.raises(ValueError, match='区域'):
            region_bounds(shape, invalid, settings)


@pytest.mark.parametrize('encoding', ['black', 'gray', 'signed'])
@pytest.mark.parametrize('channels', [1, 2, 3, 4])
@pytest.mark.parametrize('radius', [0, 1.5, 12])
def test_region_matches_full_frame_including_transparent_edges_and_seams(tmp_path, encoding, channels, radius):
    image = np.random.default_rng(124).random((217, 347, channels), dtype=np.float32)
    if encoding == 'signed':
        image[..., :3 if channels >= 3 else 1] -= .36
    if channels in (2, 4):
        image[10:15, :, -1] = 0
    original = image.copy()
    settings = dict(reduction=dict(enabled=True, radius=2.3, strength=.68),
                    color=dict(enabled=True, saturation=1.33),
                    curve=dict(enabled=True, exposure=.25))
    if radius:
        settings['glow'] = dict(enabled=True, radius=radius, strength=1.3)
    exact, _ = process_stars(image, settings, tmp_path, encoding=encoding)
    for box in [(0, 0, 96, 90), (96, 0, 129, 90), (199, 142, 347, 217), (165, 104, 166, 105)]:
        x, y, r, b = box
        roi = process_region(image, box, settings, tmp_path, encoding=encoding)
        expected = exact[y:b, x:r]
        assert roi.dtype == np.float32 and roi.flags.owndata
        # Cropped and full-width RGB rows can take different vectorized kernels.
        # This bound is below 0.066 of a 16-bit code, including at tile seams.
        if channels >= 3 or radius >= 12:
            np.testing.assert_allclose(roi, expected, rtol=0, atol=1e-6)
        else:
            np.testing.assert_array_equal(roi, expected)
        if channels in (2, 4):
            np.testing.assert_array_equal(roi[..., -1], image[y:b, x:r, -1])
            np.testing.assert_array_equal(roi[expected[..., -1] == 0], expected[expected[..., -1] == 0])
    np.testing.assert_array_equal(image, original)


@pytest.mark.parametrize('radius', [.5, 3.125, 12])
def test_display_blur_uses_the_same_support_and_never_enters_exact_cache(tmp_path, monkeypatch, radius):
    import cv2

    image = np.zeros((788, 850, 4), np.float32)
    image[..., 3] = 1
    image[:2, :3, :3] = [1, .3, .6]
    image[::6, 3::8, :3] = [1, .9, .1]
    image[120:138, 90:98, :3] = 1
    settings = dict(glow=dict(enabled=True, radius=radius, strength=5, spread=.6))
    box = [0, 0, 230, 190]
    cache = processing_source({}, 'same')
    calls = []
    original = cv2.GaussianBlur

    def track(src, ksize, sigmaX, **kwargs):
        calls.append((ksize, sigmaX, kwargs['borderType']))
        return original(src, ksize, sigmaX, **kwargs)

    monkeypatch.setattr(cv2, 'GaussianBlur', track)
    exact = process_region(image, box, settings, tmp_path, cache=cache)
    patch = preview_region(image, box, settings, tmp_path, cache, lambda: False)
    np.testing.assert_allclose(patch[:-32, :-32], encode16(exact[:-32, :-32]), rtol=0, atol=1)
    assert calls == [((2*int(4*s+.5)+1,)*2, s, cv2.BORDER_REFLECT) for s in (radius, 3*radius)]
    preview_region(image, box, settings, tmp_path, cache, lambda: False)
    assert len(calls) == 2 and 'glow' not in cache
    again = process_region(image, box, settings, tmp_path, cache=cache)
    np.testing.assert_array_equal(again, exact)
    assert len(calls) == 2


@pytest.mark.parametrize('sigma', [12, 31.375, 36, 72])
def test_display_passes_preserve_edges_and_odd_strips(monkeypatch, sigma):
    import cv2
    from backend import star_processing as stars

    monkeypatch.setattr(stars.os, 'cpu_count', lambda: 8)
    source = np.random.default_rng(42).random((571, 609, 3), dtype=np.float32)
    source[::128] = [0, 0, 1]
    source[:, 127::128] = [1, 1, 0]
    source[0, 0] = source[-1, -1] = 1
    original = source.copy()
    size = 2*int(4*sigma+.5)+1
    expected = cv2.GaussianBlur(source, (size, size), sigma, borderType=cv2.BORDER_REFLECT)
    result = stars._display_halo(source, sigma, lambda: False)
    np.testing.assert_array_equal(source, original)
    np.testing.assert_allclose(result, expected, rtol=0, atol=1e-6)


def test_cold_display_uses_the_shortest_path_for_common_radii(monkeypatch):
    from backend import star_processing as stars

    size = (911, 901, 3)
    monkeypatch.delitem(stars.sys.modules, 'scipy.ndimage', raising=False)
    monkeypatch.delitem(stars.sys.modules, 'scipy.fft', raising=False)
    assert not stars._use_cosine(size, 12, .35)
    assert not stars._use_cosine(size, 24, .35)
    assert stars._use_cosine(size, 25, .35)
    monkeypatch.setitem(stars.sys.modules, 'scipy.ndimage', object())
    assert stars._use_cosine(size, 12, .35)
    assert not stars._use_cosine(size, 12, 0)
    assert not stars._use_cosine((100, 100, 3), 12, .35)


def test_display_can_expand_but_must_never_clip_support_or_exceed_its_pixel_budget():
    from backend.star_processing import _display_bounds
    from scipy.fft import next_fast_len

    # Touch the right and lower image edges. Extra samples must come from the other side.
    shape = (1400, 1650, 4)
    bounds = (752, 502, 1650, 1400)
    length = next_fast_len(898, real=True)
    assert _display_bounds(shape, bounds) == (1650-length, 1400-length, 1650, 1400)
    assert _display_bounds((1000, 1615, 4), (0, 0, 898, 898)) == (0, 0, 898, 898)
    assert _display_bounds((9000, 6000, 4), (0, 0, 2119, 2119)) == (0, 0, 2119, 2119)


@pytest.mark.parametrize('box', [[0, 0, 423, 398], [624, 509, 1047, 907], [295, 317, 718, 715]])
def test_fast_display_uses_real_margins_and_retains_original_coordinates(tmp_path, box):
    from scipy.fft import next_fast_len

    image = np.zeros((907, 1047, 4), np.float32)
    image[..., 3] = 1
    image[::7, 1::5, :3] = (.4, .9, 1.)
    image[:8, :15, :3] = image[-15:, -8:, :3] = (.9, .1, .02)
    settings = dict(reduction=dict(enabled=True, radius=1.4), glow=dict(enabled=True, radius=8, strength=5))
    expected = process_region(image, box, settings, tmp_path)
    cache = processing_source({}, 'source')
    actual = process_region(image, box, settings, tmp_path, _display=True, cache=cache)
    x, y, r, b = region_bounds(image.shape, box, settings)
    assert cache['region']['glow']['halo'].shape[:2] == tuple(next_fast_len(n, real=True) for n in (b-y, r-x))
    np.testing.assert_allclose(encode16(actual), encode16(expected), atol=1, rtol=0)
    exact = process_region(image, box, settings, tmp_path, cache=cache)
    np.testing.assert_array_equal(exact, expected)


@pytest.mark.parametrize('radius,spread', [(12, .35), (12.5, .35), (24, 1), (45, 0), (120, .9)])
def test_large_display_glow_reflects_the_finite_kernel_even_on_short_axes(radius, spread):
    from backend import star_processing as stars

    source = np.zeros((137, 291, 3), np.float32)
    source[:17, :19] = [.3, .9, .4]
    source[59:98, :150] = [.96, .17, .1]
    source[-1, -1] = [1, 0, 1]
    original = source.copy()
    expected = stars.gaussian_halo(source, radius)*(1-spread)
    if spread:
        expected += stars.gaussian_halo(source, 3*radius)*spread
    actual = stars._cosine_glow(source, radius, spread, lambda: False)
    np.testing.assert_array_equal(source, original)
    np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-6)
    scratch = source.copy()
    reused = stars._cosine_glow(scratch, radius, spread, lambda: False, overwrite=True)
    assert reused is scratch
    np.testing.assert_array_equal(actual, reused)


def test_large_display_glow_cache_is_private_and_cancel_does_not_publish(tmp_path, monkeypatch):
    from backend import star_processing as stars
    from scipy import fft
    import threading

    image = np.zeros((823, 1073, 4), np.float32)
    image[..., 3] = 1
    image[::7, 1::5, :3] = [.95, .5, .3]
    image[-80:-26, -45:, :3] = [.1, .3, .9]
    box = [876, 666, 1073, 823]
    settings = dict(reduction=dict(enabled=True), glow=dict(enabled=True, radius=24, strength=5))
    expected = encode16(process_stars(image, settings, tmp_path)[0][666:, 876:])
    # SciPy overlap-add uses a different FFT length on the smaller array.
    exact_tile = process_region(image, box, settings, tmp_path)
    np.testing.assert_allclose(encode16(exact_tile), expected, rtol=0, atol=1)
    cache = processing_source({}, 'display')
    canceled = threading.Event()
    transform = fft.dct

    def stop(*args, **kwargs):
        assert kwargs['axis'] == 1
        canceled.set()
        return transform(*args, **kwargs)

    monkeypatch.setattr(fft, 'dct', stop)
    with pytest.raises(InterruptedError):
        preview_region(image, box, settings, tmp_path, cache, canceled.is_set)
    assert 'glow' not in cache['region']
    monkeypatch.setattr(fft, 'dct', transform)
    patch = preview_region(image, box, settings, tmp_path, cache, lambda: False)
    np.testing.assert_allclose(patch[32:, 32:], expected[32:, 32:], rtol=0, atol=1)
    assert 'glow' in cache['region'] and 'glow' not in cache
    monkeypatch.setattr(stars, '_cosine_glow', lambda *args: pytest.fail('unexpected display pass'))
    np.testing.assert_array_equal(preview_region(image, box, settings, tmp_path, cache, lambda: False), patch)
    np.testing.assert_array_equal(process_region(image, box, settings, tmp_path, cache=cache), exact_tile)
    np.testing.assert_array_equal(encode16(process_stars(image, settings, tmp_path, cache=cache)[0][666:, 876:]),
                                  expected)


def test_cancel_between_display_passes_never_starts_a_vertical_strip(monkeypatch):
    import cv2
    from backend import star_processing as stars

    monkeypatch.setattr(stars.os, 'cpu_count', lambda: 8)
    source = np.zeros((512, 512, 3), np.float32)
    calls = []
    original = cv2.sepFilter2D

    def track(src, depth, horizontal, vertical, **kwargs):
        assert vertical.size == 1
        result = original(src, depth, horizontal, vertical, **kwargs)
        calls.append(src.shape)
        return result

    monkeypatch.setattr(cv2, 'sepFilter2D', track)
    with pytest.raises(InterruptedError):
        stars._display_halo(source, 36, lambda: len(calls) == 4)
    assert calls == [(128, 512, 3)]*4


def test_preview_uses_full_halo_and_erosion_when_only_strength_changes(tmp_path, monkeypatch):
    image = np.random.default_rng(12).random((437, 581, 4), dtype=np.float32)
    image[..., 3] = 1
    settings = dict(reduction=dict(enabled=True), glow=dict(enabled=True, radius=45))
    cache = processing_source({}, 'stable')
    process_stars(image, settings, tmp_path, cache=cache)
    settings['glow']['strength'] = .83
    full, _ = process_stars(image, settings, tmp_path)
    def unexpected(*args, **kwargs):
        pytest.fail('Recomputed a valid full-size stage')
    monkeypatch.setattr('backend.star_processing.gaussian_halo', unexpected)
    monkeypatch.setattr('backend.star_processing.eroded_luminance', unexpected)
    for x, y in [(1, 2), (205, 181)]:
        box = [x, y, x+227, y+156]
        patch = preview_region(image, box, settings, tmp_path, cache, lambda: False)
        np.testing.assert_array_equal(patch[32:-32, 32:-32], encode16(full[y+32:y+124, x+32:x+195]))
    # On a miss the required halo would exceed the bounded ROI budget.
    settings['reduction']['strength'] = .6
    assert preview_region(image, box, settings, tmp_path, cache, lambda: False) is None
    assert 'region' not in cache
    settings['reduction']['strength'] = .35
    settings['glow']['lower'] = .64
    assert preview_region(image, box, settings, tmp_path, cache, lambda: False) is None


def test_new_light_uses_full_erosion_for_padded_view_but_never_the_previous_glow(tmp_path, monkeypatch):
    from backend import star_processing
    image = np.random.default_rng(18).random((703, 901, 4), dtype=np.float32)
    image[..., 3] = 1
    settings = dict(reduction=dict(enabled=True, radius=1.4), glow=dict(enabled=True, radius=3))
    cache = processing_source({}, 'fixed')
    process_stars(image, settings, tmp_path, cache=cache)
    erosion, light = cache['reduction'], cache['glow']
    settings['reduction'].update(strength=.65, protect=.76)
    settings['glow']['radius'] = 5
    exact, _ = process_stars(image, settings, tmp_path)
    calls = []
    erode = star_processing.eroded_luminance
    def trace(mono, radius):
        calls.append(radius)
        return erode(mono, radius)
    monkeypatch.setattr(star_processing, 'eroded_luminance', trace)
    for box in [[0, 0, 223, 199], [103, 228, 326, 427], [678, 504, 901, 703]]:
        patch = preview_region(image, box, settings, tmp_path, cache, lambda: False)
        x, y, r, b = box
        np.testing.assert_allclose(patch[32:-32, 32:-32], encode16(exact[y+32:b-32, x+32:r-32]), atol=1, rtol=0)
        assert 'reduction' not in cache.get('region', {}), 'cropped stage retained a full-sized parent'
        assert cache['glow'] is light and cache['reduction'] is erosion
    assert calls == []
    settings['reduction']['radius'] = 3
    preview_region(image, box, settings, tmp_path, cache, lambda: False)
    assert calls == [3]


@pytest.mark.parametrize('radius,spread,reduce', [(4, .35, False), (12, .7, True), (12, 0, True)])
def test_diffusion_edit_reuses_full_selection_including_stars_outside_view(tmp_path, monkeypatch, radius, spread, reduce):
    from backend import star_processing as stars
    image = np.zeros((799, 1087, 4), np.float32)
    image[..., 3] = 1
    image[::13, 4::9, :3] = [.46, .37, .16]
    # The interior view crosses a sparse block boundary. Its left neighbour
    # is partly transparent and contributes to the halo but not the star core.
    image[264, 300] = [.87, .64, .14, .5]
    image[-1, -1, :3] = 1
    opts = dict(reduction=dict(enabled=reduce, radius=1.4), glow=dict(enabled=True, radius=2))
    cache = processing_source({}, 'starfield')
    process_stars(image, opts, tmp_path, cache=cache)
    light = cache['glow']
    selection = cache['glow_selection']
    assert selection['key'] == light['key'][0] and len(selection['blocks']) > 1
    opts['glow'].update(radius=radius, spread=spread, strength=1.3)
    boxes = [[0, 0, 219, 183], [301, 211, 602, 397], [850, 583, 1087, 799]]
    controls = [preview_region(image, box, opts, tmp_path, processing_source({}, 'ref'), lambda: False)
                for box in boxes]
    calls, select = [], stars.glow_source
    def tracked(*args, **kwargs):
        calls.append(args[0].shape)
        return select(*args, **kwargs)
    monkeypatch.setattr(stars, 'glow_source', tracked)
    for box, control in zip(boxes, controls):
        patch = preview_region(image, box, opts, tmp_path, cache, lambda: False)
        assert control is not None and cache['glow'] is light
        np.testing.assert_allclose(patch, control, rtol=0, atol=1)
        assert 'reduction' not in cache['region']
        np.testing.assert_array_equal(preview_region(image, box, opts, tmp_path, cache, lambda: False), patch)
    assert not calls
    opts['glow']['lower'] = .42
    preview_region(image, boxes[-1], opts, tmp_path, cache, lambda: False)
    assert len(calls) == 1
    opts['glow']['lower'] = .2
    opts['reduction'].update(enabled=True, strength=.72)
    preview_region(image, boxes[-1], opts, tmp_path, cache, lambda: False)
    assert len(calls) == 2


@pytest.mark.parametrize('reduce,glow', [(True, True), (True, False), (False, True)])
def test_opaque_preview_packs_bounded_rows_and_preserves_every_edge(tmp_path, monkeypatch, reduce, glow):
    from backend import star_processing as stars
    image = np.zeros((1147, 1509, 4), np.float32)
    image[..., 3] = 1
    image[::9, ::17, :3] = [.98, .66, .42]
    image[-1, -1, :3] = 1
    # Mix sparse and dense areas, including rows on candidate stripe edges.
    image[92:397, 116:911, :3] = np.random.default_rng(1).random((305, 795, 3), dtype=np.float32)
    image.flags.writeable = False
    cache = processing_source({}, 'stars')
    settings = dict(reduction=dict(enabled=reduce, strength=.65), glow=dict(enabled=glow, radius=2.5))
    process_stars(image, settings, tmp_path, cache=cache)
    boxes = [[0, 0, 907, 716], [147, 59, 1166, 849], [641, 351, 1509, 1147],
             [640, 600, 641, 603], [0, 15, 5, 49]]
    expected = [preview_region(image, box, settings, tmp_path, cache, lambda: False) for box in boxes]
    cache['opaque16'] = image
    shapes = []
    def record(data):
        shapes.append(data.shape)
        return encode16(data)
    monkeypatch.setattr(stars, 'encode16', record)
    for box, ref in zip(boxes, expected):
        shapes.clear()
        actual = preview_region(image, box, settings, tmp_path, cache, lambda: False)
        assert actual is not None and actual.flags.c_contiguous
        assert all(h*w <= 131072 for h, w, _ in shapes)
        np.testing.assert_array_equal(actual, ref)
    assert cache['opaque16'] is image and not image.flags.writeable


def test_patch_fade_uses_view_edges_even_when_both_edges_cross_stripes():
    from backend.star_processing import _pack_region
    pixels = np.ones((51, 27, 4), np.float32)
    box = [4, 2, 31, 53]
    alpha = np.ones(pixels.shape[:2], np.float32)
    for axis in (0, 1):
        view = np.moveaxis(alpha, axis, 0)
        t = np.arange(min(32, len(view)), dtype=np.float32)[:, None]/32
        ramp = t*t*(3-2*t)
        view[:len(t)] *= ramp
        view[-len(t):] *= ramp[::-1]
    rows = [_pack_region(pixels[y:y+7], box, (80, 60, 4), y) for y in range(0, len(pixels), 7)]
    np.testing.assert_array_equal(np.concatenate(rows)[..., 3], encode16(alpha))


def test_opaque_region_interruption_does_not_publish_half_a_patch(tmp_path, monkeypatch):
    from backend import star_processing as stars
    image = np.ones((863, 1440, 4), np.float32)
    image.flags.writeable = False
    cache = processing_source({}, 'stars')
    cache['opaque16'] = image
    settings = dict(reduction=dict(enabled=True))
    process_stars(image, settings, tmp_path, cache=cache)
    box = [152, 70, 1053, 694]
    base = cache['reduction']
    def interrupt(pixels):
        result = encode16(pixels)
        packed.append(True)
        return result
    packed = []
    monkeypatch.setattr(stars, 'encode16', interrupt)
    with pytest.raises(InterruptedError):
        preview_region(image, box, settings, tmp_path, cache, lambda: bool(packed))
    assert cache['reduction'] is base
    assert preview_region(image, box, settings, tmp_path, cache, lambda: False).shape == (624, 901, 4)


def test_only_verified_immutable_uploads_can_skip_validation_in_an_exact_region(tmp_path, monkeypatch):
    from backend import star_processing as stars
    image = np.zeros((503, 607, 4), np.float32)
    image[..., 3] = 1
    image[::12, ::10, :3] = [.42, .78, 1]
    image.flags.writeable = False
    cache = processing_source({}, 'stable')
    cache['opaque16'] = image
    settings = dict(reduction=dict(enabled=True))
    box = [58, 59, 210, 224]
    process_stars(image, settings, tmp_path, cache=cache)
    expected = preview_region(image, box, settings, tmp_path, cache, lambda: False)
    with monkeypatch.context() as m:
        m.setattr(stars, 'validate_image', lambda *a: pytest.fail('rescanned verified upload'))
        actual = preview_region(image, box, settings, tmp_path, cache, lambda: False)
    np.testing.assert_array_equal(actual, expected)
    other = image.copy()
    other[90, 80, 0] = np.nan
    other.flags.writeable = False
    with pytest.raises(ValueError, match='NaN'):
        preview_region(other, box, settings, tmp_path, cache, lambda: False)
    image.flags.writeable = True
    image[90, 80, 0] = 2
    with pytest.raises(ValueError, match='0..1'):
        preview_region(image, box, settings, tmp_path, cache, lambda: False)
    image[90, 80, 3] = .2
    assert preview_region(image, box, settings, tmp_path, cache, lambda: False) is None


@pytest.mark.parametrize('radius', [1, 2.5])
def test_verified_glow_change_keeps_the_margin_only_until_blending(tmp_path, monkeypatch, radius):
    from backend import star_processing as stars
    image = np.zeros((709, 887, 4), np.float32)
    image[..., 3] = 1
    image[::27, ::19, :3] = [.54, .82, .93]
    image[183:189, 142:148, :3] = 1  # outside the viewport, but its halo can enter
    image.flags.writeable = False
    cache = processing_source({}, 'source')
    settings = dict(reduction=dict(enabled=True), glow=dict(enabled=True, radius=4))
    process_stars(image, settings, tmp_path, cache=cache)
    full = cache['glow']
    settings['reduction']['radius'] = radius
    settings['glow']['lower'] = .35
    boxes = [[148, 100, 347, 281], [0, 0, 199, 181], [688, 528, 887, 709]]
    expected = [preview_region(image, box, settings, tmp_path, cache, lambda: False) for box in boxes]
    assert expected[0][85, 0, 0] > 0
    cache['opaque16'] = image
    shapes = []
    blend = stars.apply_glow
    def record(rgb, halo, *args):
        shapes.append((rgb.shape, halo.shape))
        return blend(rgb, halo, *args)
    with monkeypatch.context() as m:
        m.setattr(stars, 'validate_image', lambda *a: pytest.fail('rescanned a verified margin'))
        m.setattr(stars, 'apply_glow', record)
        for box, ref in zip(boxes, expected):
            patch = preview_region(image, box, settings, tmp_path, cache, lambda: False)
            np.testing.assert_array_equal(patch, ref)
            assert cache['glow'] is full and 'opaque16' not in cache['region']
            if radius == 1:
                assert 'reduction' not in cache['region']
    assert shapes == [((181, 199, 3), (181, 199, 3))]*len(boxes)
    actual = process_stars(image, settings, tmp_path, cache=cache)[0]
    np.testing.assert_array_equal(actual, process_stars(image, settings, tmp_path)[0])


def test_interrupted_verified_margin_releases_slice_and_still_checks_other_uploads(tmp_path, monkeypatch):
    from backend import star_processing as stars
    image = np.ones((633, 709, 4), np.float32)
    image.flags.writeable = False
    cache = processing_source({}, 'readonly')
    cache['opaque16'] = image
    settings = dict(glow=dict(enabled=True, radius=5))
    box = [101, 151, 316, 334]
    def stop(*args):
        raise InterruptedError()
    with monkeypatch.context() as m:
        m.setattr(stars, 'apply_glow', stop)
        with pytest.raises(InterruptedError):
            preview_region(image, box, settings, tmp_path, cache, lambda: False)
    assert 'opaque16' not in cache['region'] and 'glow' not in cache
    other = image.copy()
    other[149, 100, 0] = np.nan
    other.flags.writeable = False
    with pytest.raises(ValueError, match='NaN'):
        preview_region(other, box, settings, tmp_path, cache, lambda: False)


@pytest.mark.parametrize('stage', ['restore', 'blur'])
def test_canceling_a_full_radius_edit_keeps_the_complete_selection_for_preview_and_apply(tmp_path, monkeypatch, stage):
    from backend import star_processing as stars
    image = np.zeros((670, 779, 4), np.float32)
    image[..., 3] = 1
    image[1::9, ::9, :3] = [.92, .52, .27]
    settings = dict(reduction=dict(enabled=True), glow=dict(enabled=True, radius=2))
    cache = processing_source({}, 'same')
    requested = [165, 115, 353, 266]
    process_stars(image, settings, tmp_path, cache=cache)
    settings['glow']['radius'] = 4
    def canceled(*args, **kwargs):
        raise InterruptedError()
    with monkeypatch.context() as m:
        m.setattr(stars, '_restore_glow_source' if stage == 'restore' else '_diffuse', canceled)
        with pytest.raises(InterruptedError):
            process_stars(image, settings, tmp_path, cache=cache)
    assert 'glow' not in cache
    settings['glow']['radius'] = 6
    reference = process_stars(image, settings, tmp_path)[0]
    def repeated(*args, **kwargs):
        pytest.fail('unchanged selection recomputed')
    with monkeypatch.context() as m:
        m.setattr(stars, 'glow_source', repeated)
        patch = preview_region(image, requested, settings, tmp_path, cache, lambda: False)
        assert patch is not None and 'glow' not in cache
        exact = process_stars(image, settings, tmp_path, cache=cache)[0]
    np.testing.assert_array_equal(exact, reference)
    np.testing.assert_allclose(patch[32:-32, 32:-32], stars.encode16(reference[147:234, 197:321]), atol=1, rtol=0)


@pytest.mark.parametrize('encoding', ['black','gray'])
@pytest.mark.parametrize('controls', ['color','curve','both'])
def test_tone_preview_composes_cached_full_star_stages_at_native_scale(tmp_path, encoding, controls):
    image = np.random.default_rng(37).uniform(.0, .05, (406, 603, 4)).astype('f4')
    image[151:158, 218:225, :3] = [.95, .64, .23]
    image[122:126, 375:379, :3] = [.38, .63, .97]
    if encoding == 'gray':
        image[..., :3] = .49 + .5*image[..., :3]
    image[..., 3] = 1
    image.setflags(write=False)
    cache = processing_source({}, 'stars', encoding=encoding)
    cache['opaque16'] = image
    settings = dict(reduction=dict(enabled=True, strength=.35),
                    glow=dict(enabled=True, radius=5, selection=.54, adaptive=1))
    process_stars(image, settings, tmp_path, cache=cache, encoding=encoding)
    prior = {k:cache[k] for k in ('reduction','glow','catalog')}
    box = [62, 39, 514, 290]
    if controls != 'curve':
        settings['color'] = dict(enabled=True, saturation=1.51)
    if controls != 'color':
        settings['curve'] = dict(enabled=True, exposure=.32)
    patch = preview_region(image, box, settings, tmp_path, cache, lambda: False, encoding)
    assert patch is not None
    assert all(cache[k] is v for k, v in prior.items())
    exact, _ = process_stars(image, settings, tmp_path, encoding=encoding)
    np.testing.assert_allclose(patch[..., :3], encode16(exact[39:290, 62:514, :3]), atol=1, rtol=0)
    assert patch[0,0,3] == 0 and patch[120,135,3] == 65535
    assert preview_region(image, box, settings, tmp_path, {}, lambda: False, encoding) is None
    settings['reduction']['radius'] = 2.5
    assert preview_region(image, box, settings, tmp_path, cache, lambda: False, encoding) is None


def test_only_cached_sparse_light_gets_a_wider_transform_and_keeps_just_the_view(tmp_path, monkeypatch):
    from backend import star_processing as stars
    from scipy import fft  # warm FFT path
    width, height = 6064, 4040
    image = np.broadcast_to(np.array([0, 0, 0, 1], np.float32), (height, width, 4))
    cache = processing_source({}, 'night')
    opts = dict(glow=dict(enabled=True, radius=12))
    key = stars._glow_key(stars.normalize_settings(opts))
    indices = np.array([width*16+2000], np.int32)
    cache['glow_selection'] = dict(key=key[0], blocks={1850: (indices, np.ones((1, 3), np.float32))})
    box = [1800, 1290, 3919, 2649]
    sizes = []
    def record(src, radius, spread, canceled, *, overwrite=False):
        assert overwrite and np.count_nonzero(src) == 3
        sizes.append(src.shape)
        return src
    monkeypatch.setattr(stars, '_cosine_glow', record)
    opts['glow']['radius'] = 24
    assert preview_region(image, box, opts, tmp_path, cache, lambda: False) is not None
    assert sizes == [(fft.next_fast_len(1935, real=True), fft.next_fast_len(2695, real=True), 3)]
    halo = cache['region']['glow']['halo']
    assert halo.shape == (1359, 2119, 3) and halo.base is None
    opts['glow']['radius'] = 60
    assert preview_region(image, box, opts, tmp_path, cache, lambda: False) is None
    opts['glow'].update(radius=24, lower=.6)
    assert preview_region(image, box, opts, tmp_path, cache, lambda: False) is None
    opts['glow']['lower'] = .2
    del cache['glow_selection']
    assert preview_region(image, box, opts, tmp_path, cache, lambda: False) is None
    assert len(sizes) == 1


def test_cancel_or_repeat_a_diffusion_tile_never_publishes_it_as_full_glow(tmp_path, monkeypatch):
    from backend import star_processing as stars
    image = np.zeros((681, 860, 4), np.float32)
    image[..., 3] = 1
    image[::12, 1::8, :3] = [.4, .6, .8]
    # Leave a whole block empty and place a star at the bottom edge.
    image[:320, :, :3] = 0
    image[-1, -1, :3] = .94
    opts = dict(glow=dict(enabled=True, radius=2))
    cache = processing_source({}, 'night')
    process_stars(image, opts, tmp_path, cache=cache)
    light = cache['glow']
    opts['glow'].update(radius=12, strength=2)
    box = [660, 512, 860, 681]
    diffuse = stars._diffuse
    completed = []
    def cancel_after_blur(*args):
        halo = diffuse(*args)
        completed.append(True)
        return halo
    monkeypatch.setattr(stars, '_diffuse', cancel_after_blur)
    with pytest.raises(InterruptedError):
        preview_region(image, box, opts, tmp_path, cache, lambda: bool(completed))
    assert cache['glow'] is light and 'glow' not in cache['region']
    for _ in range(2):
        patch = preview_region(image, box, opts, tmp_path, cache, lambda: False)
    assert len(completed) == 2 and cache['glow'] is light
    actual = process_stars(image, opts, tmp_path, cache=cache)[0]
    assert len(completed) == 3
    expected = process_stars(image, opts, tmp_path)[0]
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_allclose(patch[32:, 32:], encode16(expected[544:, 692:]), rtol=0, atol=1)


@pytest.mark.parametrize('radius,spread,lower,upper,softness,strength', [
    (.5, 0, .2, 1., .1, 5.), (4, .35, .2, 1., .1, 5.), (12, .35, .2, 1., .1, 1.),
    (36, 1., .27, 1., .1, 2.), (8, .25, .02, .7, .1, 2.), (3, .8, .03, 1., .5, 3.)
])
def test_combo_limits_previous_halo_reuse_before_it_can_dominate_the_new_cores(
        tmp_path, radius, spread, lower, upper, softness, strength):
    from backend.star_processing import star_basis, star_basis_band
    image = np.zeros((163, 223, 4), dtype=np.float32)
    image[..., 3] = 1
    image[::11, ::7, :3] = .82, .55, .26
    image[15:19, 4:7, :3] = 1, .4, .8
    image[40:90, 60:150, :3] = np.random.default_rng(1).random((50, 90, 3))
    options = dict(reduction=dict(enabled=True, strength=.35),
                   glow=dict(enabled=True, radius=radius, spread=spread, strength=strength, lower=lower,
                             upper=upper, softness=softness))
    cache = processing_source({}, 'same')
    process_stars(image, options, tmp_path, cache=cache)
    basis = star_basis(image, options, cache)
    limit = basis['maxDelta']
    assert 0 < limit <= 1
    if radius <= 4:
        assert limit < .1
    low, high = [star_basis_band(image, cache, basis, end, slice(None)).astype('f4')/65535 for end in [0, 1]]
    for value in [max(0, .35-limit), min(1, .35+limit)]:
        options['reduction']['strength'] = value
        expected, _ = process_stars(image, options, tmp_path)
        predicted = low+(high-low)*value
        assert np.max(np.abs(predicted-expected[..., :3])) < .0161


def test_reuse_limit_depends_on_the_photo_and_changing_selection_not_current_strength(tmp_path):
    from backend.star_processing import star_basis
    image = np.zeros((100, 120, 4), dtype=np.float32)
    image[..., 3] = 1
    image[50, 20, :3] = .55
    cache = processing_source({}, 'same')
    settings = dict(reduction=dict(enabled=True), glow=dict(enabled=True, radius=1, strength=1))
    def limit():
        process_stars(image, settings, tmp_path, cache=cache)
        return star_basis(image, settings, cache)['maxDelta']
    initial = limit()
    assert 0 < initial < 1
    settings['reduction']['strength'] = 1
    assert limit() == initial
    settings['glow']['strength'] = 2
    assert limit() == pytest.approx(initial/2)
    settings['glow']['lower'] = .9
    assert limit() == 1.
    settings['glow'].update(lower=.1, strength=0)
    assert limit() == 1.


def test_region_cache_never_overwrites_full_resolution_or_another_location(tmp_path):
    image = np.random.default_rng(11).random((203, 211, 4), dtype=np.float32)
    settings = dict(reduction=dict(enabled=True), glow=dict(enabled=True, radius=1.5))
    cache = processing_source({}, 'original')
    exact, _ = process_stars(image, settings, tmp_path, cache=cache)
    full_stage = cache['glow']['halo']
    a, b = (35, 52, 85, 102), (85, 65, 135, 115)
    first = process_region(image, a, settings, tmp_path, cache=cache)
    halo = cache['region']['glow']['halo']
    np.testing.assert_array_equal(first, exact[52:102, 35:85])
    settings['glow']['strength'] = 2.3
    process_region(image, a, settings, tmp_path, cache=cache)
    assert cache['region']['glow']['halo'] is halo
    second = process_region(image, b, settings, tmp_path, cache=cache)
    assert cache['region']['glow']['halo'] is not halo
    assert cache['glow']['halo'] is full_stage
    fresh, _ = process_stars(image, settings, tmp_path)
    np.testing.assert_array_equal(second, fresh[65:115, 85:135])
    processing_source(cache, 'replacement')
    assert 'region' not in cache and 'glow' not in cache
    with pytest.raises(ValueError, match='全图'):
        process_region(image, b, {'coma': {'enabled': True}}, tmp_path)
    with pytest.raises(InterruptedError):
        process_region(image, b, settings, tmp_path, canceled=lambda: True)
