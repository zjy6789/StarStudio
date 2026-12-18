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


def test_joint_uses_full_frame_guard_and_light_for_every_crop(tmp_path):
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    img = np.zeros((256, 640, 3), np.uint16)
    img[48:208, :240] = (points()*65535).astype(np.uint16)
    img[123:132, 524:533] = 65535  # Outside both crops, sets the full-frame interval.
    for name, pixels in [('stars', img), ('StarStudio-P0-sky', np.zeros_like(img))]:
        tifffile.imwrite(tmp_path/(name+'.tif'), pixels, photometric='rgb', iccprofile=icc)
    boxes = [(8, 56, 160, 128), (32, 80, 160, 128)]
    out = tmp_path/'joint'
    report = measure(tmp_path, out, boxes, start=.4, end=.4, glow=.4, joint=True)
    assert 0 < report['joint']['width'] < 5
    a, b = report['rows']
    assert a['allowedByFullGuard'] and a['lightOpacity'] == b['lightOpacity']
    assert 0 < a['lightOpacity'] < 1
    assert 'allowedOnCrop' not in a
    quick = []
    for row in (a, b):
        _, previous, model, exact = np.split(tifffile.imread(out/row['file']), 4, axis=1)
        np.testing.assert_array_equal(previous, exact)
        assert row['compositeDifference16']['max'] <= 80
        quick.append(model)
    np.testing.assert_allclose(quick[0][24:, 24:], quick[1][:-24, :-24], rtol=0, atol=1)
    with pytest.raises(ValueError, match='glow'):
        measure(tmp_path, tmp_path/'bad', boxes, glow=0, joint=True)
    assert not (tmp_path/'bad').exists()


def test_blind_pairs_retain_the_full_frame_profile_and_match_the_original_pixel_views(tmp_path):
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    stars = np.tile((points()*65535).astype(np.uint16), (3, 2, 1))
    sky = np.full_like(stars, 8732)
    for name, pixels in [('stars', stars), ('StarStudio-P0-sky', sky)]:
        tifffile.imwrite(tmp_path/(name+'.tif'), pixels, photometric='rgb', iccprofile=icc)
    out = tmp_path/'盲比'
    report = measure(tmp_path, out, [(15, 8, 311, 270), (182, 205, 160, 128)],
                     start=.35, end=.45, glow=.5, joint=True, blind=True)
    full = {}
    for variant in ('A', 'B'):
        with tifffile.TiffFile(out/'blind'/(variant+'.tif')) as file:
            assert file.pages[0].tags.valueof(34675) == icc
            values = file.asarray()
            assert values.shape == stars.shape and values.dtype == np.uint16
            full[variant] = values
    assert not np.array_equal(full['A'], full['B'])
    delta = np.abs(full['A'].astype(np.int32)-full['B'])
    stats = report['fullDifference16']
    assert stats['channels'] == stars.size and stats['max'] == delta.max()
    assert stats['mean'] == pytest.approx(delta.mean())
    answer = json.loads((out/'answers.json').read_text(encoding='utf8'))
    assert set(answer) == {'full', 'view-01.tif', 'view-02.tif'}
    for row in report['rows']:
        name = row['file']
        x, y, r, b = row['box']
        _, _, fast, exact = np.split(tifffile.imread(out/name), 4, axis=1)
        for letter, half in zip('AB', np.split(tifffile.imread(out/'blind'/name), 2, axis=1)):
            first = (letter == answer[name]) == ('A' == answer['full'])
            np.testing.assert_array_equal(half, full['A' if first else 'B'][y:b, x:r])
            np.testing.assert_allclose(half, exact if answer[name] == letter else fast, atol=1, rtol=0)
    with pytest.raises(ValueError, match='joint'):
        measure(tmp_path, tmp_path/'no', [(0, 0, 120, 150)], blind=True)
    assert not (tmp_path/'no').exists()
    with pytest.raises(ValueError, match='reject'):
        measure(tmp_path, tmp_path/'blocked', [(0, 0, 120, 150)], start=0., end=1.,
                radius=4., glow=.5, joint=True, blind=True)
    assert not (tmp_path/'blocked').exists()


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
