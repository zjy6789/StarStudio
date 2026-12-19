import numpy as np
import pytest

from backend.star_catalog import detect, illuminate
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


def test_adaptive_stripe_boundaries_match_full_gaussian_support(tmp_path):
    from backend.star_processing import _diffuse, _restore_glow_source
    pixels = np.zeros((1031, 1960, 3), 'f4')
    pixels[897:, :332] = field()[:134, :, :3]
    cache = {}
    process_stars(pixels, effects(radius=2), tmp_path, cache=cache)
    source = _restore_glow_source(pixels, cache['glow_selection']['blocks'], lambda: False)
    expected = _diffuse(source, 2, .35, lambda: False, False)
    np.testing.assert_array_equal(cache['glow']['halo'], expected)


@pytest.mark.parametrize('channels', [1, 2, 3, 4])
def test_empty_or_hidden_stars_do_not_light_the_frame(tmp_path, channels):
    pixels = np.zeros((128, 128, channels), np.float32)
    if channels % 2 == 0:
        pixels[80:89, 80:89, :-1] = 1
        pixels[:70, :, -1] = 1
    out, info = process_stars(pixels, effects(), tmp_path, cache={})
    assert info['selectedStars'] == 0
    np.testing.assert_array_equal(out, pixels)
