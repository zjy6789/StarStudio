import json

import numpy as np
import pytest
from PIL import ImageCms
import tifffile

from tools.p0_quality import catalog, measure, metrics, summarize


def points():
    y, x = np.mgrid[:160, :240]
    light = sum(a*np.exp(-((x-l)**2+(y-t)**2)/(2*1.75**2)) for l, t, a in
                [(35, 38, .035), (79, 50, .15), (140, 52, .7), (60, 92, .6), (74, 92, .75)])
    return (light[..., None]*[.84, .99, 1.0]).astype(np.float32)


def test_measure_all_stars_at_fixed_coordinates_including_vanished_peaks():
    img = points()
    obj, isolated = catalog(img)
    assert len(obj) == 5 and isolated.sum() == 3
    before = metrics(img, obj, isolated)
    after = metrics(np.zeros_like(img), obj, isolated)
    summary = summarize(obj, before, after)
    assert summary['weak']['lostPeaks'] == 1
    assert summary['bright']['lostPeaks'] == 3
    assert summary['bright']['isolatedPairs'] == 0
    assert summarize(obj, after, before)['bright']['medianPeakRatio'] is None


@pytest.mark.parametrize('empty', [False, True])
def test_quality_compares_one_sky_profile_and_native_pixel_crops_without_touching_source(tmp_path, empty):
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    img = (points()*65535).astype(np.uint16)
    if empty:
        img.fill(0)
    sky = np.full_like(img, 17513)
    for name, data in [('stars', img), ('StarStudio-P0-sky', sky)]:
        tifffile.imwrite(tmp_path/(name+'.tif'), data, photometric='rgb', iccprofile=icc)
    out = tmp_path/'对比'
    measure(tmp_path, out, [(8, 8, 160, 128)], start=.4, end=.4, glow=0)
    record = json.loads((out/'quality.json').read_text(encoding='utf8'))['rows'][0]
    assert record['detected'] == (0 if empty else 5)
    with tifffile.TiffFile(out/record['file']) as f:
        sheet = f.asarray()
        assert f.pages[0].tags.valueof(34675) == icc
    assert sheet.shape == (128, 640, 3)
    source, previous, quick, exact = np.split(sheet, 4, axis=1)
    np.testing.assert_array_equal(previous, exact)
    assert record['compositeDifference16']['max'] <= 1
    if empty:
        np.testing.assert_array_equal(source, sky[8:136, 8:168])
    else:
        assert np.any(source != exact)
    with pytest.raises(FileExistsError):
        measure(tmp_path, out, [(0, 0, 90, 90)])
    np.testing.assert_array_equal(tifffile.imread(tmp_path/'stars.tif'), img)
