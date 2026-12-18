import numpy as np
import pytest

from backend.star_processing import gaussian_halo, glow_source
from tools.p0_filters import compare, preview_pyramid


@pytest.mark.parametrize('sigma', [4., 9., 12., 36., 120.])
def test_preview_only_diffusion_preserves_phase_color_and_reflected_edges(sigma):
    points = np.zeros((129, 151, 3), np.float32)
    points[0, 0] = 1, .5, .25
    points[68, 71] = .2, .5, 1
    points[-1, -1] = .3, 1, .3
    original = points.copy()
    exact = gaussian_halo(points, sigma)
    draft = preview_pyramid(points, sigma)
    np.testing.assert_array_equal(original, points)
    assert draft.shape == exact.shape and draft.dtype == np.float32
    difference = compare(exact, draft)
    assert difference['relativeL1'] < .001
    assert difference['maxCode'] <= 1
    np.testing.assert_allclose(draft.sum((0, 1), dtype=np.float64),
                               exact.sum((0, 1), dtype=np.float64), rtol=.0001)


def test_halo_selection_before_resampling_preserves_tiny_bright_targets():
    pixels = np.zeros((245, 259, 3), np.float32)
    pixels[119, 133] = (1, .25, .75)
    pixels[42, 58] = .04
    selected = glow_source(pixels, .2, 1., .1)
    draft = preview_pyramid(selected, 12.)
    assert not selected[42, 58].any()
    assert np.unravel_index(draft[..., 0].argmax(), draft.shape[:2]) == (119, 133)
    assert draft[119, 133, 0] > 0
    np.testing.assert_allclose(draft[119, 133]/draft[119, 133, 0], (1, .25, .75), rtol=1e-5)


def test_preview_does_not_introduce_light_in_empty_field():
    data = np.zeros((32, 32, 3), np.float32)
    assert compare(data, preview_pyramid(data, 12.))['changed16'] == 0
