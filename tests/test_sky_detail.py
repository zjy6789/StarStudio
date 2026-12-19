"""RGB16 starless detail transfer, based on fixed scenes and explicit failures."""
import cv2
import numpy as np
import pytest

from backend.cli_files import InvalidInput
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
