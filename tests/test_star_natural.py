import numpy as np
import pytest

from backend.star_processing import (
    encode16, preview_region, process_stars, processing_source, star_basis,
    star_basis_band, star_basis_changes,
)


def star_field():
    image = np.zeros((196, 212, 4), np.float32)
    image[..., 3] = 1
    y, x = np.indices(image.shape[:2])
    for i, level in enumerate([.05, .21, .85]):
        light = level*np.exp(-((x-52-i*52)**2+(y-93)**2)/3)
        image[..., :3] += light[..., None]*[1, .95, .72]
    return image


def test_natural_protection_keeps_color_and_weak_peaks(tmp_path):
    pixels = star_field()
    before = pixels.copy()
    options = dict(enabled=True, strength=.8)
    cache = {}
    old, _ = process_stars(pixels, {'reduction': options}, tmp_path, cache=cache)
    eroded = cache['reduction']['eroded']
    options.update(dim=.6, bright=.75)
    new, _ = process_stars(pixels, {'reduction': options}, tmp_path, cache=cache)
    assert cache['reduction']['eroded'] is eroded
    assert np.array_equal(pixels, before)
    assert np.all(new[..., :3] <= pixels[..., :3]+1e-7)
    assert np.all(new >= old-1e-7)
    assert new[93, 52, 0] > .05*.7
    for x in [52, 104, 156]:
        assert old[93, x, 0] < new[93, x, 0] < pixels[93, x, 0]
        np.testing.assert_allclose(new[93, x, :3]/new[93, x, 0], [1, .95, .72], atol=1e-6)
    assert np.array_equal(new[..., 3], pixels[..., 3])


@pytest.mark.parametrize('radius', [.4, 1., 1.7])
def test_natural_basis_sparse_and_viewport_match_formal(tmp_path, radius):
    image = star_field()
    cache = processing_source({}, 7)
    options = dict(reduction=dict(enabled=True, dim=.6, bright=.75, radius=radius, strength=.47))
    full, _ = process_stars(image, options, tmp_path, cache=cache)
    basis = star_basis(image, options, cache)
    lo = encode16(image[..., :3]).astype(np.float32)
    hi = star_basis_band(image, cache, basis, 1, slice(None))
    changed = star_basis_changes(image, cache, basis, slice(None))
    ids = changed[:, :2].copy().view('<u4').ravel()
    np.testing.assert_array_equal(changed[:, 5:8], hi.reshape(-1, 3)[ids])
    np.testing.assert_allclose(np.rint(lo+.47*(hi-lo)), encode16(full[..., :3]), atol=1, rtol=0)
    tile = preview_region(image, [52, 73, 164, 113], options, tmp_path, cache, lambda: False)
    np.testing.assert_array_equal(tile[18:23, 49:56, :3], encode16(full[91:96, 101:108, :3]))
