import time
import subprocess
import sys
import os
import threading
from pathlib import Path

import numpy as np
import pytest

from backend.star_processing import SIRIL, process_stars, luminance, curve_values, gaussian_halo, glow_source
from scipy.ndimage import gaussian_filter
from backend.server import Store
from backend.star_parameters import normalize_settings, SPEC


def test_cold_shrink_does_not_start_the_curve_or_halo_libraries(tmp_path):
    probe = """
import sys
from pathlib import Path
import numpy as np
from backend.star_processing import process_stars, curve_values
pixels = np.ones((64, 64, 4), 'f4')
pixels[..., :3] = 0
pixels[34, 25, :3] = .5
output, _ = process_stars(pixels, {'reduction': {'enabled': True}}, Path(sys.argv[1]))
assert output[34, 25, 0] < .5
assert curve_values(np.linspace(0, 1, 256), {})[-1] == 1
assert not {'scipy.interpolate', 'scipy.signal', 'scipy.ndimage'}.intersection(sys.modules)
"""
    subprocess.run([sys.executable, '-B', '-c', probe, str(tmp_path)], check=True,
                   cwd=Path(__file__).resolve().parents[1])


def test_shared_star_settings_resolve_defaults_and_reject_invalid_active_values():
    assert SPEC['version'] == 1
    for name, spec in SPEC['tools'].items():
        defaults = normalize_settings({name: {'enabled': True}})[name]
        for key, field in spec['parameters'].items():
            assert field['min'] <= defaults[key] == field['default'] <= field['max']
            assert field['unit'] and field['step'] > 0
            for bad in [field['min']-1, field['max']+1, None, False, '0.3', np.nan]:
                with pytest.raises(ValueError, match=f'{name}.{key}'):
                    normalize_settings({name: {'enabled': True, key: bad}})
    for invalid in [{'unknown': {}}, {'curve': {'enabled': True, 'unknown': 1}},
                    {'reduction': {'enabled': 'false'}}, None]:
        with pytest.raises(ValueError):
            normalize_settings(invalid)


def test_inactive_controls_and_implicit_defaults_do_not_invalidate_the_halo(tmp_path):
    cache = {}
    image = star_image(89)
    settings = {'reduction': {'enabled': True}, 'glow': {'enabled': True, 'radius': 2}}
    expected, _ = process_stars(image, settings, tmp_path, cache=cache)
    halo = cache['glow']['halo']
    explicit = normalize_settings(settings)
    explicit['color'] = {'enabled': False, 'saturation': 1.25}
    actual, _ = process_stars(image, explicit, tmp_path, cache=cache)
    np.testing.assert_array_equal(actual, expected)
    assert cache['glow']['halo'] is halo


@pytest.mark.parametrize('reduce', [True, False])
@pytest.mark.parametrize('curved', [True, False])
@pytest.mark.parametrize('strength,radius', [(0, 3), (1, 5), (1.5, 12), (5, 2), (3, 35)])
def test_glow_basis_is_bounded_against_full_precision_with_quantized_opacity(tmp_path, reduce, strength, radius, curved):
    from backend.star_processing import star_basis, star_basis_band
    pixels = star_image(180)
    settings = {'reduction': dict(enabled=reduce), 'glow': dict(enabled=True, strength=strength, radius=radius)}
    cache = {}
    process_stars(pixels, settings, tmp_path, cache=cache)
    basis = star_basis(pixels, settings, cache, 'glow', curved=curved)
    low, high = basis['interval']
    assert 0 <= low <= strength <= high <= 5 and high > low
    assert ('curve' in basis) == curved
    endpoints = [star_basis_band(pixels, cache, basis, k, slice(None)).astype(np.float64)/65535 for k in [0, 1]]
    for f in [0., .16, .4, .5, .68, .99, 1.]:
        settings['glow']['strength'] = low+f*(high-low)
        exact, _ = process_stars(pixels, settings, tmp_path, cache=cache)
        opacity = f+basis.get('curve', 0)*f*(1-f)
        approx = endpoints[0]+(endpoints[1]-endpoints[0])*(round(opacity*255)/255)
        assert np.max(np.abs(approx-exact[..., :3])) <= .001


def test_glow_curve_keeps_all_opacity_steps_bounded():
    from backend.star_processing import star_basis
    # Exercise the largest supported span and intermediate, dim and bright halos.
    pixels = np.ones((1, 257, 4), np.float32)
    field = np.linspace(0, .2, 257, dtype=np.float32)
    cache = {'glow': {'halo': field}}
    settings = {'glow': {'enabled': True, 'strength': 0}}
    basis = star_basis(pixels, settings, cache, 'glow', curved=True)
    old = star_basis(pixels, settings, cache, 'glow')
    width = basis['interval'][1]
    assert width == pytest.approx(1.75*old['interval'][1])
    f = np.linspace(0, 1, 4097)[:, None]
    opacity = f+basis['curve']*f*(1-f)
    assert opacity[0] == 0 and opacity[-1] == 1 and np.all(np.diff(opacity[:, 0]) > 0)
    predicted = np.round(opacity*255)/255*(-np.expm1(-width*field))
    assert np.abs(predicted+np.expm1(-f*width*field)).max() < .0008


def test_glow_interval_is_not_offered_for_a_too_narrow_peak_or_missing_halo(tmp_path):
    from backend.star_processing import star_basis
    pixels = np.ones((32, 32, 4), np.float32)
    settings = dict(glow=dict(enabled=True, lower=0, radius=.5, softness=.001))
    cache = {}
    assert star_basis(pixels, settings, cache, 'glow') is None
    process_stars(pixels, settings, tmp_path, cache=cache)
    assert star_basis(pixels, settings, cache, 'glow') is None
    pixels[..., :3] = 0
    cache.clear()
    process_stars(pixels, settings, tmp_path, cache=cache)
    assert star_basis(pixels, settings, cache, 'glow')['interval'] == [0, 5]


def star_image(size=192):
    y, x = np.mgrid[:size, :size]
    stars = .65*np.exp(-((x-58)**2/50+(y-47)**2/6.48))
    stars += .12*np.exp(-((x-66)**2/35+(y-49)**2/9))
    stars += .35*np.exp(-((x-133)**2+(y-139)**2)/10)
    rgb = stars[..., None]*np.array([.75, 1, .6])
    return np.concatenate([rgb, np.ones((size, size, 1))], axis=2).astype(np.float32)


@pytest.mark.parametrize('channels', [1, 2, 3, 4])
def test_disabled_edits_identity_and_alpha(tmp_path, channels):
    image = np.random.default_rng(5).random((31, 29, channels), dtype=np.float32)
    image[0] = 0
    original = image.copy()
    result, details = process_stars(image, {}, tmp_path)
    np.testing.assert_array_equal(result, image)
    np.testing.assert_array_equal(image, original)
    assert result.dtype == np.float32
    assert details['reconstructedStars'] == 0


@pytest.mark.parametrize('encoding', ['gray', 'signed'])
def test_corrected_stars_keep_negative_signal_and_alpha_during_processing(tmp_path, encoding):
    signed = np.random.default_rng(2).uniform(-.3, .3, (31, 29, 4)).astype(np.float32)
    signed[..., 3] = np.random.default_rng(3).random((31, 29), dtype=np.float32)
    signed[0, :, 3] = 0
    image = signed.copy()
    if encoding == 'gray':
        image[..., :3] = (image[..., :3]+1)/2
    neutral, _ = process_stars(image, {}, tmp_path, encoding=encoding)
    np.testing.assert_array_equal(neutral, image)
    positive = image.copy()
    decoded = image[..., :3]*2-1 if encoding == 'gray' else image[..., :3]
    positive[..., :3] = np.maximum(decoded, 0)
    settings = {'curve': {'enabled': True, 'exposure': .5},
                'glow': {'enabled': True, 'radius': 2, 'lower': .05}}
    expected, _ = process_stars(positive, settings, tmp_path)
    expected[..., :3] += np.minimum(decoded, 0)
    if encoding == 'gray':
        expected[..., :3] = (expected[..., :3]+1)/2
    expected[0] = image[0]
    result, _ = process_stars(image, settings, tmp_path, encoding=encoding)
    # SIMD rounding of processed RGB can differ by one float32 epsilon.
    np.testing.assert_allclose(result[..., :3], expected[..., :3], rtol=0, atol=np.finfo(np.float32).eps)
    np.testing.assert_array_equal(result[0], image[0])
    np.testing.assert_array_equal(result[..., 3], image[..., 3])


@pytest.mark.parametrize('encoding', ['gray', 'signed'])
def test_corrected_processing_rejects_out_of_range_instead_of_truncating(tmp_path, encoding):
    for value in [-1.1, 1.1, float('nan')]:
        image = np.full((2, 3, 3), value, dtype=np.float32)
        with pytest.raises(ValueError):
            process_stars(image, {}, tmp_path, encoding=encoding)


def test_curve_monotone_black_and_hue(tmp_path):
    v = np.linspace(0, 1, 1024, dtype=np.float32)
    curve = dict(enabled=True, shadows=.15, midtones=.62, highlights=.87)
    mapped = curve_values(v, curve)
    assert mapped[0] == 0 and mapped[-1] == 1
    assert np.min(np.diff(mapped)) >= 0
    image = np.array([[[.03, .06, .09, .8], [0, 0, 0, 0]]], dtype=np.float32)
    result, _ = process_stars(image, {'curve': curve}, tmp_path)
    np.testing.assert_allclose(result[0, 0, :3]/result[0, 0, 1], [.5, 1, 1.5], rtol=1e-6)
    np.testing.assert_array_equal(result[..., 3], image[..., 3])
    assert np.max(result[0, 1]) == 0
    with pytest.raises(ValueError, match='暗部'):
        process_stars(image, {'curve': dict(enabled=True, shadows=.8, midtones=.5)}, tmp_path)


def test_reduction_shrinks_and_preserves_hue(tmp_path):
    image = star_image()
    result, _ = process_stars(image, {'reduction': dict(enabled=True, strength=.8, radius=1.5, threshold=0, protect=1)}, tmp_path)
    assert np.sum(result[..., :3]) < np.sum(image[..., :3])*.85
    assert result[47, 58, 1] < image[47, 58, 1]
    np.testing.assert_allclose(result[47, 58, :3]/result[47, 58, 1], [.75, 1, .6], rtol=1e-6)
    np.testing.assert_array_equal(result[..., 3], image[..., 3])


@pytest.mark.parametrize('channels', [1, 3])
@pytest.mark.parametrize('density', [.001, .125, .98])
def test_tiled_pixel_operations_match_unblocked_float32_at_any_density(channels, density):
    from backend.star_processing import reduce_rgb, apply_glow, smooth, eroded_luminance
    rng = np.random.default_rng(251)
    image = rng.random((1025, 1019, channels), dtype=np.float32)
    image[rng.random(image.shape[:2]) > density] = 0
    image[0, :4] = np.array([.01, 1e-13, .8, 1], 'f4')[:, None]
    halo = rng.random(image.shape, dtype=np.float32)*.2
    halo[10] -= .0000001
    lum = luminance(image).copy()
    eroded = eroded_luminance(lum, 1.5)
    for threshold in (0., .01):
        weight = smooth((lum-threshold)/.03)*(1-smooth((lum-.8)/max(1-.8, .001)))
        target = lum+(eroded-lum)*weight*.57
        expected = image*np.divide(target, lum, out=np.ones_like(lum), where=lum > 1e-12)[..., None]
        actual = image.copy()
        reduce_rgb(actual, lum, eroded, .57, threshold, .8)
        np.testing.assert_array_equal(actual.view('u4'), expected.view('u4'))
        expected += (1-expected)*(-np.expm1(-1.37*halo))
        apply_glow(actual, halo, 1.37)
        np.testing.assert_array_equal(actual.view('u4'), expected.view('u4'))


@pytest.mark.parametrize('channels', [1, 2, 3, 4])
@pytest.mark.parametrize('opaque', [True, False])
def test_channel_layout_roundtrip_preserves_hidden_pixels_and_does_not_alias(tmp_path, channels, opaque):
    rng = np.random.default_rng(561)
    raw = rng.random((128, 85, channels*2), dtype=np.float32)
    data = raw[..., ::2]
    if channels % 2 == 0:
        if opaque:
            data[..., -1] = 1
        else:
            data[:7, :, -1] = 0
    original = raw.copy()
    result, _ = process_stars(data, {}, tmp_path)
    np.testing.assert_array_equal(result.view('u4'), data.view('u4'))
    result[:] = .23
    np.testing.assert_array_equal(original, raw)


@pytest.mark.parametrize('channels', [3, 4])
@pytest.mark.parametrize('encoding', ['gray', 'signed'])
def test_corrected_star_reduction_reuses_private_decoded_frame(tmp_path, channels, encoding, monkeypatch):
    from backend import star_processing as stars
    image = np.random.default_rng(2).random((108, 123, channels), dtype=np.float32)
    if channels == 4:
        image[::3, :, 3] = 0
    if encoding == 'signed':
        image[..., :3] -= .5
    image.setflags(write=False)
    before = image.copy()
    observed = []
    reduce = stars.reduce_rgb
    def track(rgb, *args, **kwargs):
        observed.append(rgb)
        return reduce(rgb, *args, **kwargs)
    monkeypatch.setattr(stars, 'reduce_rgb', track)
    output, _ = process_stars(image, {'reduction': {'enabled': True}}, tmp_path, encoding=encoding)
    assert np.shares_memory(observed[0], output)
    assert not np.shares_memory(image, output)
    np.testing.assert_array_equal(image, before)
    if channels == 4:
        np.testing.assert_array_equal(output[..., 3], image[..., 3])
        np.testing.assert_array_equal(output[::3], image[::3])


def test_cancel_pixel_batches_waits_for_inflight_rows_only():
    from backend.star_processing import _pixel_blocks
    stop = threading.Event()
    calls = []
    def block(area):
        calls.append(area.start)
        stop.set()
    with pytest.raises(InterruptedError):
        _pixel_blocks((1200, 1000), 100_000, block, stop.is_set)
    assert 1 <= len(calls) <= 4 and max(calls) < 400


@pytest.mark.parametrize('encoding', ['black', 'gray', 'signed'])
def test_reduction_cache_reuses_morphology_and_keeps_exact_pixels(tmp_path, encoding, monkeypatch):
    from backend import star_processing as stars
    image = np.random.default_rng(14).random((67, 71, 4), dtype=np.float32)
    image[0, :, 3] = 0
    if encoding == 'signed':
        image[..., :3] -= .3
    cache, calls, planes = {}, [], []
    erode = stars.eroded_luminance
    def count(lum, radius):
        calls.append(radius)
        planes.append(lum)
        return erode(lum, radius)
    monkeypatch.setattr(stars, 'eroded_luminance', count)
    for params in [dict(strength=.1), dict(strength=.75), dict(protect=.65),
                   dict(threshold=.03), dict(radius=2.3)]:
        settings = {'reduction': dict(enabled=True, **params)}
        actual, _ = process_stars(image, settings, tmp_path, encoding=encoding, cache=cache)
        with monkeypatch.context() as fresh:
            fresh.setattr(stars, 'eroded_luminance', erode)
            expected, _ = process_stars(image, settings, tmp_path, encoding=encoding)
        np.testing.assert_array_equal(actual, expected)
    assert calls == [1, 2.3]
    assert planes[0] is planes[1]
    assert set(cache) == {'reduction'}
    assert cache['reduction']['eroded'].shape == image.shape[:2]


def test_reduction_drops_luminance_after_upstream_edit_and_radius_dependent_guards(tmp_path, monkeypatch):
    from backend import star_processing as stars
    monkeypatch.setattr(stars, 'round_stars', lambda rgb, *args: (rgb*.85, 1))
    cache = {}
    image = star_image()
    settings = {'reduction': dict(enabled=True)}
    process_stars(image, settings, tmp_path, cache=cache)
    lum = cache['reduction']['lum']
    cache['reduction'].update(sensitivityKey='old', sensitivity=.1)
    settings['reduction']['radius'] = 1.5
    process_stars(image, settings, tmp_path, cache=cache)
    assert 'sensitivityKey' not in cache['reduction']
    settings['coma'] = dict(enabled=True, strength=.5)
    actual, _ = process_stars(image, settings, tmp_path, cache=cache)
    assert cache['reduction']['lum'] is not lum
    expected, _ = process_stars(image, settings, tmp_path)
    np.testing.assert_array_equal(actual, expected)


def test_cancelled_erosion_does_not_cache_a_partial_result(tmp_path, monkeypatch):
    from backend import star_processing as stars
    done = threading.Event()
    cache = {}
    def erode(lum, radius):
        done.set()
        return lum
    monkeypatch.setattr(stars, 'eroded_luminance', erode)
    with pytest.raises(InterruptedError):
        process_stars(star_image(), {'reduction': dict(enabled=True)}, tmp_path,
                      cache=cache, canceled=done.is_set)
    assert 'reduction' not in cache


def test_processing_source_lifetime_and_monochrome_cache(tmp_path):
    from backend.star_processing import processing_source
    image = np.random.default_rng(8).random((43, 29, 1), dtype=np.float32)
    cache = {}
    opts = {'reduction': dict(enabled=True, strength=.25)}
    for amount in (.25, .88, .63):
        opts['reduction']['strength'] = amount
        result, _ = process_stars(image, opts, tmp_path, cache=processing_source(cache, 'upload1'))
        expected, _ = process_stars(image, opts, tmp_path)
        np.testing.assert_array_equal(result, expected)
    for source in [('upload2', 1, 'black'), ('upload2', .5, 'black'), ('upload2', .5, 'gray')]:
        cache['glow'] = object()
        processing_source(cache, *source)
        assert cache == {'source': source}


def test_opaque_validation_never_transfers_to_another_array_or_mutable_view(tmp_path):
    image = np.ones((10, 12, 4), dtype='f4')
    image.flags.writeable = False
    cache = {'opaque16': image}
    other = image.copy()
    other[0, 0, 0] = np.nan
    other.flags.writeable = False
    with pytest.raises(ValueError, match='NaN'):
        process_stars(other, {}, tmp_path, cache=cache)
    image.flags.writeable = True
    image[0, 0, 0] = 2
    with pytest.raises(ValueError, match='0..1'):
        process_stars(image, {}, tmp_path, cache=cache)


def test_glow_selects_bright_sources_radius_and_range(tmp_path):
    image = np.zeros((192, 192, 4), dtype=np.float32)
    image[..., 3] = 1
    image[48, 48, :3] = [.4, .8, .2]
    image[145, 145, :3] = .1
    options = dict(enabled=True, strength=3, radius=5, lower=.3, upper=1, softness=.01, spread=0)
    result, _ = process_stars(image, {'glow': options}, tmp_path)
    assert result[48, 53, 1] > .003
    assert result[48, 48, 1] > image[48, 48, 1]
    assert result[145, 148, 1] == 0
    wide, _ = process_stars(image, {'glow': dict(options, radius=12)}, tmp_path)
    assert wide[48, 67, 1] > result[48, 67, 1]
    excluded, _ = process_stars(image, {'glow': dict(options, upper=.5)}, tmp_path)
    np.testing.assert_array_equal(excluded, image)
    with pytest.raises(ValueError, match='下限'):
        process_stars(image, {'glow': dict(options, lower=.8, upper=.5)}, tmp_path)


def test_invisible_rgb_does_not_generate_glow(tmp_path):
    image = np.zeros((41, 41, 4), dtype=np.float32)
    image[..., 3] = 1
    image[20, 20] = [1, 1, 1, 0]
    result, _ = process_stars(image, {'glow': dict(enabled=True, lower=.1)}, tmp_path)
    np.testing.assert_array_equal(result, image)


def test_curve_and_star_color_use_bounded_rows_with_the_same_float_pixels(tmp_path, monkeypatch):
    from backend import star_processing as stars
    image = np.random.default_rng(18).random((497, 719, 3), dtype=np.float32)
    image[::37] = 0
    image.setflags(write=False)
    curve = dict(enabled=True, exposure=.32, shadows=.20, midtones=.52, highlights=.84)
    color = dict(enabled=True, saturation=1.51, protect=.85)
    lum = luminance(image)
    gain = np.divide(curve_values(lum, curve), lum, out=np.ones_like(lum), where=lum > 1e-12)
    expected = stars.adjust_color(stars.bounded_color(image*gain[..., None]), 1.51, .85)
    np.clip(expected, 0, 1, out=expected)
    for name in ('bounded_color', 'adjust_color'):
        def limited(pixels, *args, apply=getattr(stars, name)):
            assert pixels.shape[0]*pixels.shape[1] <= 131072
            return apply(pixels, *args)
        monkeypatch.setattr(stars, name, limited)
    actual, _ = process_stars(image, {'curve': curve, 'color': color}, tmp_path)
    np.testing.assert_array_equal(actual.view('u4'), expected.view('u4'))


def test_saturation_luminance_and_gamut(tmp_path):
    image = np.array([[[.1, .3, .8, .42]]], dtype=np.float32)
    neutral, _ = process_stars(image, {'color': dict(enabled=True, saturation=0, protect=1)}, tmp_path)
    np.testing.assert_allclose(neutral[..., :3], np.broadcast_to(luminance(image[..., :3])[..., None], (1, 1, 3)))
    colorful, _ = process_stars(image, {'color': dict(enabled=True, saturation=2, protect=1)}, tmp_path)
    np.testing.assert_allclose(luminance(colorful[..., :3]), luminance(image[..., :3]), atol=1e-7)
    assert colorful.min() >= 0 and colorful.max() <= 1
    assert colorful[..., 3] == image[..., 3]


@pytest.mark.skipif(not SIRIL.is_file(), reason='Requires installed Siril 1.4+')
def test_siril_reconstruction_correct_position_roundness_and_float(tmp_path):
    image = star_image()
    result, details = process_stars(image, {'coma': dict(enabled=True, strength=1, radius=8, sigma=1, roundness=.9)}, tmp_path)
    assert details['reconstructedStars'] >= 1
    # The asymmetric, off-center fixture exposes swapped/vertical-flipped coordinates.
    assert np.max(np.abs(result[32:65, 35:90, :3]-image[32:65, 35:90, :3])) > .1
    np.testing.assert_array_equal(result[120:160, 120:160], image[120:160, 120:160])
    def ratio(a):
        a = a[32:65, 35:90, 1].astype(float)
        y, x = np.mgrid[:a.shape[0], :a.shape[1]]
        mx, my = np.sum(a*x)/a.sum(), np.sum(a*y)/a.sum()
        return np.sqrt(np.sum(a*(x-mx)**2)/np.sum(a*(y-my)**2))
    assert abs(ratio(result)-1) < abs(ratio(image)-1)*.3
    np.testing.assert_array_equal(result[..., 3], image[..., 3])
    assert result.dtype == np.float32
    assert not list(tmp_path.iterdir())


def test_processing_job_preview_and_full_match(tmp_path):
    store = Store(tmp_path)
    image = star_image()
    key = store.save(image)
    settings = {'curve': dict(enabled=True, midtones=.62), 'glow': dict(enabled=True, radius=4, lower=.3)}
    ids = [store.job(dict(op='processStars', image=key, settings=settings, preview=preview)) for preview in (True, False)]
    deadline = time.monotonic()+10
    while any(store.jobs[j]['state'] in ('queued', 'running') for j in ids) and time.monotonic() < deadline:
        time.sleep(.02)
    a, b = [store.jobs[j] for j in ids]
    assert a['state'] == b['state'] == 'done', (a, b)
    assert a['result']['preview'].startswith('data:image/png;base64,')
    assert len(a['result']['curve']) == 256
    np.testing.assert_array_equal(store.get(a['result']['image']), store.get(b['result']['image']))
    np.testing.assert_array_equal(store.get(key), image)


@pytest.mark.parametrize('sigma', [.5, 12, 31.875, 32, 120, 360])
@pytest.mark.parametrize('channels', [1, 3])
def test_full_resolution_gaussian_matches_finite_reflected_filter(sigma, channels):
    # Asymmetric edges expose periodic, zero, or whole-sample mirror padding.
    image = np.random.default_rng(17).random((173, 149, channels), dtype=np.float32)
    image[:9, :23] = 0
    image[0, -1] = 1
    image[83, 61] = 1
    expected = gaussian_filter(image, (sigma, sigma, 0), mode='reflect')
    actual = gaussian_halo(image, sigma)
    assert actual.shape == image.shape and actual.dtype == np.float32
    np.testing.assert_allclose(actual, expected, rtol=0, atol=5e-7)


@pytest.mark.parametrize('radius', [4, 12, 32])
@pytest.mark.parametrize('spread', [0, .35, 1])
def test_last_glow_pass_reuses_only_private_selection_and_skips_unused_scale(monkeypatch, radius, spread):
    from backend import star_processing as stars
    source = np.random.default_rng(38).random((205, 193, 3), dtype=np.float32)
    source[::5, 2:] = 0
    scratch = source.copy()
    reference = gaussian_halo(source, radius)*(1-spread)
    if spread:
        reference += gaussian_halo(source, 3*radius)*spread
    passes = []
    def trace(pixels, sigma, **kwargs):
        np.testing.assert_array_equal(pixels, source)
        result = gaussian_halo(pixels, sigma, **kwargs)
        passes.append((sigma, result is scratch))
        return result
    monkeypatch.setattr(stars, 'gaussian_halo', trace)
    actual = stars._diffuse(scratch, radius, spread, lambda: False, False)
    np.testing.assert_array_equal(actual.view('u4'), reference.view('u4'))
    expected = [(radius, not spread)] if spread < 1 else []
    if spread:
        expected.append((3*radius, True))
    assert passes == expected


def test_cancel_late_outer_pass_preserves_source_and_does_not_cache_scratch(tmp_path, monkeypatch):
    from backend import star_processing as stars
    image = star_image(271)
    original, cache = image.copy(), {}
    settings = {'glow': dict(enabled=True, radius=12)}
    expected = process_stars(image, settings, tmp_path)[0]
    stopped = False
    def interrupt(source, sigma, **kwargs):
        nonlocal stopped
        result = gaussian_halo(source, sigma, **kwargs)
        stopped = result is source
        return result
    monkeypatch.setattr(stars, 'gaussian_halo', interrupt)
    with pytest.raises(InterruptedError):
        process_stars(image, settings, tmp_path, cache=cache, canceled=lambda: stopped)
    assert 'glow' not in cache
    np.testing.assert_array_equal(image, original)
    np.testing.assert_array_equal(process_stars(image, settings, tmp_path, cache=cache)[0], expected)


def test_sparse_glow_selection_survives_only_diffusion_and_strength_edits(tmp_path, monkeypatch):
    from backend import star_processing as stars

    image = np.zeros((519, 511, 4), np.float32)
    image[..., 3] = 1
    image[::7, ::19, :3] = [.96, .54, .23]
    image[-1, -1, :3] = 1
    cache = stars.processing_source({}, 'real')
    settings = dict(reduction=dict(enabled=True), glow=dict(enabled=True, radius=2))
    calls = []

    def select(*args, **kwargs):
        calls.append(True)
        return glow_source(*args, **kwargs)

    monkeypatch.setattr(stars, 'glow_source', select)
    process_stars(image, settings, tmp_path, cache=cache)
    settings['glow']['radius'] = 5.5
    settings['glow']['strength'] = 2
    radius = process_stars(image, settings, tmp_path, cache=cache)[0]
    settings['glow']['spread'] = .8
    spread = process_stars(image, settings, tmp_path, cache=cache)[0]
    assert len(calls) == 1
    for tool, key, value in [('glow', 'upper', .95), ('glow', 'lower', .05), ('glow', 'softness', .01),
                             ('reduction', 'strength', .65)]:
        settings[tool][key] = value
        process_stars(image, settings, tmp_path, cache=cache)
    assert len(calls) == 5
    stars.processing_source(cache, 'new')
    process_stars(image, settings, tmp_path, cache=cache)
    assert len(calls) == 6
    for value, candidate in ((.35, radius), (.8, spread)):
        settings = dict(reduction=dict(enabled=True), glow=dict(enabled=True, radius=5.5, strength=2, spread=value))
        np.testing.assert_array_equal(candidate, process_stars(image, settings, tmp_path)[0])


def test_gray_manual_glow_reuses_sparse_selection_on_radius_change(tmp_path, monkeypatch):
    from backend import star_processing as stars
    image = np.full((213, 174, 4), .5, np.float32)
    image[..., 3] = 1
    image[3::7, 12::19, :3] = [.98, .77, .62]
    cache = {}
    glow = dict(enabled=True, radius=1)
    process_stars(image, dict(glow=glow), tmp_path, cache=cache, encoding='gray')
    glow['radius'] = 3
    expected, _ = process_stars(image, dict(glow=glow), tmp_path, encoding='gray')
    monkeypatch.setattr(stars, 'glow_source', lambda *a, **kw: pytest.fail('selection was not reused'))
    actual, _ = process_stars(image, dict(glow=glow), tmp_path, cache=cache, encoding='gray')
    np.testing.assert_array_equal(actual, expected)


def test_dense_glow_selection_does_not_keep_a_second_image(tmp_path):
    image = np.ones((294, 921, 4), np.float32)
    image[20:] = 0
    image[..., 3] = 1
    cache = {}
    process_stars(image, dict(glow=dict(enabled=True, radius=1)), tmp_path, cache=cache)
    assert 'glow_selection' not in cache


def test_interrupted_sparse_restore_discards_the_partial_glow(tmp_path, monkeypatch):
    from backend import star_processing as stars

    image = np.zeros((517, 513, 4), np.float32)
    image[..., 3] = .65
    image[0, 0] = image[-1, -1] = [.6, .43, 1, .7]
    cache = {}
    settings = dict(glow=dict(enabled=True, radius=1))
    process_stars(image, settings, tmp_path, cache=cache)
    settings['glow']['radius'] = 2
    restore = stars._restore_glow_source

    def interrupt(rgb, blocks, canceled):
        checks = iter([False, True])
        return restore(rgb, blocks, lambda: next(checks))

    selection = cache['glow_selection']
    with monkeypatch.context() as m:
        m.setattr(stars, '_restore_glow_source', interrupt)
        with pytest.raises(InterruptedError):
            process_stars(image, settings, tmp_path, cache=cache)
    assert 'glow' not in cache
    assert cache['glow_selection'] is selection
    np.testing.assert_array_equal(process_stars(image, settings, tmp_path, cache=cache)[0],
                                  process_stars(image, settings, tmp_path)[0])


def test_glow_cache_reuses_strength_and_invalidates_upstream(tmp_path, monkeypatch):
    calls = []
    def blur(source, sigma, **kwargs):
        calls.append(sigma)
        return gaussian_halo(source, sigma, **kwargs)
    monkeypatch.setattr('backend.star_processing.gaussian_halo', blur)
    image, cache = star_image(), {}
    settings = {'glow': dict(enabled=True, radius=12, lower=.3, strength=1)}
    first, _ = process_stars(image, settings, tmp_path, cache=cache)
    assert calls == [12, 36]
    halo = cache['glow']['halo']
    settings['glow']['strength'] = 2
    cached, _ = process_stars(image, settings, tmp_path, cache=cache)
    assert calls == [12, 36]
    assert cache['glow']['halo'] is halo
    fresh, _ = process_stars(image, settings, tmp_path)
    np.testing.assert_array_equal(cached, fresh)
    assert np.max(np.abs(first-cached)) > 0
    settings['curve'] = dict(enabled=True, midtones=.62)
    process_stars(image, settings, tmp_path, cache=cache)
    assert cache['glow']['halo'] is not halo
    assert calls == [12, 36]*3
    assert set(cache) == {'glow', 'glow_selection'}


@pytest.mark.skipif(not SIRIL.is_file(), reason='Requires installed Siril 1.4+')
def test_coma_cache_reuses_detection_for_strength(tmp_path, monkeypatch):
    from backend import star_processing
    popen, calls = star_processing.subprocess.Popen, []
    def tracked(*args, **kwargs):
        calls.append(args[0])
        return popen(*args, **kwargs)
    monkeypatch.setattr(star_processing.subprocess, 'Popen', tracked)
    image, cache = star_image(), {}
    settings = {'coma': dict(enabled=True, strength=.3, radius=8, sigma=1, roundness=.9)}
    process_stars(image, settings, tmp_path, cache=cache)
    correction = cache['coma']['correction']
    settings['coma']['strength'] = .8
    cached, _ = process_stars(image, settings, tmp_path, cache=cache)
    assert len(calls) == 1 and cache['coma']['correction'] is correction
    fresh, _ = process_stars(image, settings, tmp_path)
    np.testing.assert_array_equal(cached, fresh)
    settings['coma']['roundness'] = .8
    process_stars(image, settings, tmp_path, cache=cache)
    assert len(calls) == 3 and cache['coma']['correction'] is not correction


@pytest.mark.parametrize('encoding', ['black', 'gray', 'signed'])
def test_neutral_enabled_controls_preserve_source_and_negative_correction(tmp_path, encoding):
    image = np.random.default_rng(73).random((37, 43, 4), dtype=np.float32)
    if encoding == 'signed':
        image[..., :3] -= .4
    original = image.copy()
    settings = {'coma': dict(enabled=True, strength=0),
                'reduction': dict(enabled=True, strength=0),
                'curve': dict(enabled=True, exposure=0),
                'color': dict(enabled=True, saturation=1),
                'glow': dict(enabled=True, strength=0)}
    result, details = process_stars(image, settings, tmp_path, encoding=encoding)
    # Existing float arithmetic can round neutral colour/encoding operations.
    np.testing.assert_allclose(result, original, rtol=0, atol=1e-7)
    np.testing.assert_array_equal(result[..., 3], original[..., 3])
    np.testing.assert_array_equal(image, original)
    negative = original[..., :3] < (.5 if encoding == 'gray' else 0)
    np.testing.assert_array_equal(result[..., :3][negative], original[..., :3][negative])
    assert details['reconstructedStars'] == 0


@pytest.mark.parametrize('sigma', [.8, 1.5, 3])
def test_natural_control_starting_radius_depends_on_star_pixels_not_canvas_size(tmp_path, sigma):
    patches = []
    for height, width in [(96, 96), (192, 256), (512, 768)]:
        y, x = np.mgrid[:height, :width]
        cy, cx = height//2, width//2
        stars = .9*np.exp(-((x-cx)**2+(y-cy)**2)/(2*sigma*sigma))
        stars += .004*np.exp(-((x-(cx-28))**2+(y-(cy-28))**2)/8)
        image = np.concatenate([np.repeat(stars[..., None], 3, axis=2),
                                np.ones((height, width, 1))], axis=2).astype(np.float32)
        original = image.copy()
        result, _ = process_stars(image, {'reduction': dict(enabled=True, strength=.25,
                                  radius=1, threshold=.01, protect=.8)}, tmp_path)
        before = image[cy-16:cy+17, cx-16:cx+17, :3]
        after = result[cy-16:cy+17, cx-16:cx+17, :3]
        loss = 1-after.sum()/before.sum()
        assert 0 < loss < .25
        assert result[cy, cx, 0] > image[cy, cx, 0]*.75
        np.testing.assert_array_equal(result[cy-34:cy-21, cx-34:cx-21], image[cy-34:cy-21, cx-34:cx-21])
        np.testing.assert_array_equal(result[..., 3], image[..., 3])
        np.testing.assert_array_equal(image, original)
        patches.append(after)
    # Padding a photograph does not justify increasing its morphological radius.
    for patch in patches[1:]:
        np.testing.assert_array_equal(patch, patches[0])


@pytest.mark.parametrize('sigma', [1e-16, .5, 12, 31.875])
@pytest.mark.parametrize('channels', [1, 3])
def test_batched_small_gaussian_is_bitwise_identical_on_strided_input(sigma, channels):
    image = np.random.default_rng(81).random((271, 263, channels*2), dtype=np.float32)[..., ::2]
    original = image.copy()
    image[0, -1] = 1
    original[0, -1] = 1
    actual = gaussian_halo(image, sigma)
    expected = gaussian_filter(image, (sigma, sigma, 0), mode='reflect')
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_array_equal(image, original)


@pytest.mark.parametrize('channels', [1, 3])
@pytest.mark.parametrize('lower,upper,softness', [(.2, 1, .1), (.2, .8, .015), (.1, .7, .15), (0, 1, .001)])
@pytest.mark.parametrize('with_alpha', [False, True])
def test_glow_selection_is_identical_for_sparse_dense_and_strided_blocks(channels, lower, upper, softness, with_alpha):
    rng = np.random.default_rng(7)
    pixels = rng.random((521, 513, channels), dtype=np.float32)
    pixels[:511, :] *= .01
    pixels[::27, ::9] = 1
    edge = np.float32(lower-softness)
    if edge > 0:
        pixels[1, :3, :] = np.array([np.nextafter(edge, np.float32(0)), edge, np.nextafter(edge, np.float32(1))])[:, None]
    alpha = rng.random((521, 513, 1), dtype=np.float32) if with_alpha else None
    peak = pixels.max(axis=2)
    rq = np.clip(peak-lower+softness, 0, 2*softness)
    selected = np.maximum(rq*rq/(4*softness), peak-lower)/np.maximum(peak, 1e-5)
    if upper < 1:
        t = np.clip((peak-upper)/softness, 0, 1)
        selected *= 1-t*t*(3-2*t)
    expected = pixels*selected[..., None]
    if with_alpha:
        expected *= alpha
    for sl in [np.s_[:], np.s_[::-1, ::2]]:
        result = glow_source(pixels[sl], lower, upper, softness, alpha[sl] if with_alpha else None)
        np.testing.assert_array_equal(result.view('u4'), expected[sl].view('u4'))


def test_glow_source_can_be_stopped_before_diffusion():
    calls = []
    def canceled():
        calls.append(1)
        return len(calls) == 2
    with pytest.raises(InterruptedError, match='已取消'):
        glow_source(np.zeros((522, 513, 3), np.float32), .2, 1, .1, canceled=canceled)


@pytest.mark.parametrize('sigma, operation', [(12, 'gaussian_filter1d'), (36, 'oaconvolve')])
def test_cancel_glow_after_first_batch_stops_and_does_not_cache_partial_halo(tmp_path, monkeypatch, sigma, operation):
    from scipy import ndimage, signal
    filters = ndimage if sigma < 32 else signal
    real_filter = getattr(filters, operation)
    calls = []
    def interrupted(*args, **kwargs):
        result = real_filter(*args, **kwargs)
        calls.append(1)
        return result
    monkeypatch.setattr(filters, operation, interrupted)
    image, cache = star_image(271), {}
    original = image.copy()
    settings = {'glow': dict(enabled=True, radius=sigma, lower=.01)}
    with pytest.raises(InterruptedError, match='已取消'):
        process_stars(image, settings, tmp_path, cache=cache, canceled=lambda: bool(calls))
    assert len(calls) == 1
    assert 'glow' not in cache
    np.testing.assert_array_equal(image, original)


@pytest.mark.parametrize('sigma', [.5, 12, 31.875, 32, 36, 120, 360])
@pytest.mark.parametrize('channels', [1, 3])
def test_large_gaussian_uses_bounded_parallel_batches_without_changing_values(monkeypatch, sigma, channels):
    from scipy import ndimage, signal
    filters = ndimage if sigma < 32 else signal
    operation = 'gaussian_filter1d' if sigma < 32 else 'oaconvolve'
    image = np.random.default_rng(811).random((1025, 1024, channels*2), dtype=np.float32)[..., ::2]
    original = image.copy()
    monkeypatch.setattr(os, 'cpu_count', lambda: 1)
    expected = gaussian_halo(image, sigma)
    real_filter = getattr(filters, operation)
    workers, lock, overlap = set(), threading.Lock(), threading.Event()
    def traced(*args, **kwargs):
        with lock:
            workers.add(threading.get_ident())
            if len(workers) >= 2:
                overlap.set()
        if threading.current_thread() is not threading.main_thread():
            assert overlap.wait(5), 'Independent native filter blocks must overlap'
        return real_filter(*args, **kwargs)
    monkeypatch.setattr(filters, operation, traced)
    monkeypatch.setattr(os, 'cpu_count', lambda: 128)
    actual = gaussian_halo(image, sigma)
    assert overlap.is_set() and 2 <= len(workers) <= 4
    np.testing.assert_array_equal(actual.view('u4'), expected.view('u4'))
    np.testing.assert_array_equal(image, original)


@pytest.mark.parametrize('sigma, operation', [(12, 'gaussian_filter1d'), (36, 'oaconvolve')])
def test_wide_fields_split_the_same_batch_over_eight_workers(monkeypatch, sigma, operation):
    from scipy import ndimage, signal
    filters = ndimage if sigma < 32 else signal
    monkeypatch.setattr(os, 'cpu_count', lambda: 20)
    image = np.zeros((2049, 4001, 1), np.float32)
    image[::149, ::397, 0] = .4
    original = image.copy()
    calls = []
    real_filter = getattr(filters, operation)
    def trace(pixels, *args, **kwargs):
        calls.append(pixels.shape[1])
        return real_filter(pixels, *args, **kwargs)
    monkeypatch.setattr(filters, operation, trace)
    with pytest.raises(InterruptedError):
        gaussian_halo(image, sigma, canceled=lambda: len(calls) >= 8)
    assert calls == [64]*8
    np.testing.assert_array_equal(original, image)
    monkeypatch.setattr(filters, operation, real_filter)
    result = gaussian_halo(image, sigma)
    monkeypatch.setattr(os, 'cpu_count', lambda: 4)
    reference = gaussian_halo(image, sigma)
    np.testing.assert_array_equal(result.view('u4'), reference.view('u4'))


@pytest.mark.parametrize('sigma, operation', [(12, 'gaussian_filter1d'), (36, 'oaconvolve')])
def test_cancel_large_parallel_glow_drains_current_batch_and_preserves_source(tmp_path, monkeypatch, sigma, operation):
    from scipy import ndimage, signal
    filters = ndimage if sigma < 32 else signal
    real_filter = getattr(filters, operation)
    canceled, calls = threading.Event(), []
    def interrupted(*args, **kwargs):
        result = real_filter(*args, **kwargs)
        calls.append(1)
        canceled.set()
        return result
    monkeypatch.setattr(os, 'cpu_count', lambda: 4)
    monkeypatch.setattr(filters, operation, interrupted)
    image = np.full((1025, 1024, 4), .4, dtype=np.float32)
    original, cache = image.copy(), {}
    with pytest.raises(InterruptedError, match='已取消'):
        process_stars(image, {'glow': dict(enabled=True, radius=sigma)}, tmp_path,
                      cache=cache, canceled=canceled.is_set)
    assert 1 <= len(calls) <= 4
    assert 'glow' not in cache
    np.testing.assert_array_equal(image, original)


@pytest.mark.parametrize('stage', [0, .25, .4, .55, .7, .95, 1])
@pytest.mark.parametrize('encoding', ['black', 'gray', 'signed'])
def test_processing_cancels_at_stages_and_preserves_source(tmp_path, stage, encoding):
    image = star_image(72)
    if encoding == 'signed':
        image[..., :3] -= .1
    original = image.copy()
    reports = [0]
    settings = {'curve': dict(enabled=True, midtones=.62), 'glow': dict(enabled=True, radius=1)}
    with pytest.raises(InterruptedError, match='已取消'):
        process_stars(image, settings, tmp_path, encoding=encoding, progress=reports.append,
                      canceled=lambda: reports[-1] >= stage)
    assert reports[-1] == stage
    np.testing.assert_array_equal(image, original)


@pytest.mark.parametrize('reason', ['cancel', 'timeout'])
def test_siril_interruption_reaps_only_owned_child_and_cleans_temporary_files(tmp_path, monkeypatch, reason):
    from backend import star_processing
    monkeypatch.setattr(star_processing, 'SIRIL', Path(sys.executable))
    canceled, calls = [], []
    class Child:
        returncode = None
        def communicate(self, timeout=None):
            calls.append(('communicate', timeout))
            if timeout is not None:
                canceled.append(True)
                raise subprocess.TimeoutExpired('owned-siril', timeout)
            return b'', b''
        def poll(self):
            return self.returncode
        def kill(self):
            calls.append(('kill',))
            self.returncode = -1
    child = Child()
    monkeypatch.setattr(star_processing.subprocess, 'Popen', lambda *a, **k: child)
    if reason == 'timeout':
        times = iter([0, 601])
        monkeypatch.setattr(star_processing, 'monotonic', lambda: next(times))
    expected = InterruptedError if reason == 'cancel' else subprocess.TimeoutExpired
    with pytest.raises(expected) as failure:
        star_processing.round_stars(star_image(12)[..., :3], {}, tmp_path, 1,
                                    canceled=lambda: bool(canceled))
    if reason == 'timeout':
        assert failure.value.timeout == 600
    assert calls[-2:] == [('kill',), ('communicate', None)]
    assert not list(tmp_path.glob('star-shape-*'))


@pytest.mark.parametrize('limit', [None, '1'])
def test_siril_respects_processor_limits_without_forcing_eight(tmp_path, monkeypatch, limit):
    from backend import star_processing
    monkeypatch.setattr(star_processing, 'SIRIL', Path(sys.executable))
    if limit:
        monkeypatch.setenv('OMP_THREAD_LIMIT', limit)
    else:
        monkeypatch.delenv('OMP_THREAD_LIMIT', raising=False)
    def inspect(command, **kwargs):
        assert 'setcpu' not in Path(command[-1]).read_text(encoding='utf8')
        assert kwargs['env']['OMP_THREAD_LIMIT'] == (limit or '8')
        raise InterruptedError('checked')
    monkeypatch.setattr(subprocess, 'Popen', inspect)
    with pytest.raises(InterruptedError, match='checked'):
        star_processing.round_stars(star_image(12)[..., :3], {}, tmp_path, 1)
    assert os.environ.get('OMP_THREAD_LIMIT') == limit


def test_cancel_siril_drains_both_pipes_and_reaps_real_owned_child(tmp_path, monkeypatch):
    from backend import star_processing
    monkeypatch.setattr(star_processing, 'SIRIL', Path(sys.executable))
    popen, children = subprocess.Popen, []
    marker = tmp_path/'pipes-drained'
    def owned_child(command, **kwargs):
        script = ('import sys,time; from pathlib import Path; '
                  'sys.stdout.buffer.write(b"x"*200000); sys.stdout.flush(); '
                  'sys.stderr.buffer.write(b"y"*200000); sys.stderr.flush(); '
                  'Path(sys.argv[1]).touch(); time.sleep(10)')
        child = popen([sys.executable, '-c', script, str(marker)], **kwargs)
        children.append(child)
        return child
    monkeypatch.setattr(star_processing.subprocess, 'Popen', owned_child)
    deadline = time.monotonic()+3
    try:
        with pytest.raises(InterruptedError, match='已取消'):
            star_processing.round_stars(star_image(12)[..., :3], {}, tmp_path, 1,
                                        canceled=lambda: marker.exists() or time.monotonic() >= deadline)
        assert marker.is_file(), 'Both full pipes must be drained before cancellation'
        assert len(children) == 1 and children[0].poll() is not None
        assert children[0].stdout.closed and children[0].stderr.closed
        assert not list(tmp_path.glob('star-shape-*'))
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.communicate()
