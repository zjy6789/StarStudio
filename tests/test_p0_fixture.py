import numpy as np
import pytest
import tifffile
from PIL import ImageCms

from backend.algorithms import separate
from backend.star_processing import process_stars
from tools.p0_fixture import prepare, read_rgb16, script_source
from tools.p0_host import prepare_host
from tools.p0_regions import measure as measure_regions
from tools.p0_visible import analyze


def test_probe_uses_formal_algorithm_across_tile_seams_and_preserves_icc(tmp_path):
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    rng = np.random.default_rng(72)
    paths = [tmp_path/'photo.tif', tmp_path/'model.tif']
    frames = rng.integers(0, 65536, (2, 519, 53, 3), dtype=np.uint16)
    frames[:, 0, 0] = 65535
    for path, pixels in zip(paths, frames):
        tifffile.imwrite(path, pixels, iccprofile=profile, photometric='rgb')
    out = tmp_path/"带 空格的'对照"
    prepare(*paths, out)
    with pytest.raises(FileExistsError):
        prepare(*paths, out)
    baseline, stars = separate(*(frames.astype(np.float32)/65535))
    for path, pixels in zip(paths, frames):
        np.testing.assert_array_equal(tifffile.imread(path), pixels)
    for name, pixels in [('StarStudio-P0-sky', baseline), ('stars', stars)]:
        copy, icc = read_rgb16(out/(name+'.tif'))
        assert icc == profile
        np.testing.assert_array_equal(copy, np.rint(pixels*65535))
    for value in (25, 50, 75, 100):
        options = {'reduction': dict(enabled=True, strength=value/100)}
        target, _ = process_stars(np.rint(stars*65535)/65535, options, tmp_path)
        copy, icc = read_rgb16(out/f'reduced-{value}.tif')
        assert icc == profile
        np.testing.assert_array_equal(copy, np.rint(target*65535))
    script = (out/'measure.psjs').read_text(encoding='utf8')
    assert 'P0_FIXTURE_URL' not in script and 'photo.tif' not in script
    assert 'async function showStarBasis' not in script
    warm = script_source(out, timing_only=True, host_frames=True)
    assert 'async function showStarBasis' in warm and 'const timingOnly = true;' in warm
    assert '/* HOST_MODULE */' not in warm and 'P0_FIXTURE_URL' not in warm


def test_probe_rejects_untagged_sources(tmp_path):
    path = tmp_path/'untagged.tif'
    tifffile.imwrite(path, np.zeros((16, 17, 3), np.uint16), photometric='rgb')
    with pytest.raises(ValueError, match='ICC'):
        prepare(path, path, tmp_path/'bad')
    assert not (tmp_path/'bad').exists()


@pytest.mark.parametrize('glow', [True, False])
def test_standalone_host_exercise_includes_real_host_and_exact_crops(tmp_path, glow):
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    stars = np.random.default_rng(4).integers(0, 65536, (100, 150, 3), dtype=np.uint16)
    for name in ('StarStudio-P0-sky.tif', 'stars.tif'):
        tifffile.imwrite(tmp_path/name, stars, photometric='rgb', iccprofile=icc)
    out = tmp_path/'原像素 复核'
    prepare_host(tmp_path, out, 64, glow)
    with pytest.raises(FileExistsError):
        prepare_host(tmp_path, out, 64, glow)
    script = (out/'host.psjs').read_text(encoding='utf8')
    assert 'HOST_MODULE' not in script and 'P0_FIXTURE_URL' not in script and 'fetch(' not in script
    assert 'async function installStarBasis' in script and 'check(!app.documents.length' in script
    pixels = np.fromfile(out/'input.f32', '<f4').reshape(64, 64, 4)
    np.testing.assert_array_equal(pixels[..., :3], stars[18:82, 43:107].astype(np.float32)/65535)
    for amount in (35, 70):
        opts = dict(reduction=dict(enabled=True, strength=amount/100), glow=dict(enabled=glow))
        expected, _ = process_stars(pixels, opts, tmp_path)
        np.testing.assert_array_equal(np.fromfile(out/f'exact-{amount}.f32', '<f4'), expected.ravel())
        np.testing.assert_array_equal(np.fromfile(out/f'exact-{amount}.u16', '<u2'),
                                      np.floor(expected.astype(np.float64)*65535+.5).ravel())
    assert all((out/f'end-{k}.u16').stat().st_size == 64*64*6 for k in (0, 1))


def test_bounded_region_measurement_retains_only_aggregate_statistics(tmp_path):
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    path = tmp_path/'星点.tif'
    pixels = np.random.default_rng(50).integers(0, 65536, (200, 215, 3), dtype=np.uint16)
    tifffile.imwrite(path, pixels, photometric='rgb', iccprofile=profile)
    report = measure_regions(path, [(85, 91)], radius=1, poll_ms=10)
    rows = report['rows']
    assert [r['name'] for r in rows] == ['first', 'reduction', 'changeHalo', 'strength', 'reductionWithGlow']
    for row in rows:
        assert row['doneMs'] > 0
        if 'deliveredMs' in row:
            assert 0 < row['readyMs'] <= row['deliveredMs'] <= row['doneMs']
            assert row['bytes'] == 85*91*8 and row['maxCode'] == 0
    np.testing.assert_array_equal(tifffile.imread(path), pixels)


def test_visual_metric_requires_observed_changes_and_calibration():
    trials, samples = [], []
    for start, spacing, values in [(0, 480, [0, 100, 0, 100, 0]), (3000, 50, [0, 50, 100, 50, 0])]:
        frames = []
        for index, level in enumerate(values):
            stamp = start+index*spacing
            frames.append(dict(input=stamp, value=level))
            for offset in range(0, spacing, 5):
                visible = values[index-1] if index and offset < 25 else level
                samples.append([stamp+offset, stamp+offset+1, 100-visible/100])
        trials.append(dict(kind='current', method='dom', force=True, interval=spacing, frames=frames))
    report = dict(trials=trials)
    assert analyze(report, samples)[1]['transitions'] == 4
    assert analyze(report, samples)[1]['lowerAndUpperMs'] == [[20, 26], [20, 26]]
    for missing in ([], samples[480:], [[a, b, 100] for a, b, _ in samples]):
        assert not analyze(report, missing)[1]['valid']

    # Long redraws from a nominal 50 ms test must count at their actual rate.
    trials[1]['frames'] = [dict(input=4000+160*i, end=4150+160*i, value=v)
                           for i, v in enumerate((0, 50, 100, 50, 0))]
    slow = [[t, t+1, 100-(0, .5, 1, .5, 0)[max(0, (t-4140)//160)]] for t in range(4000, 4880, 5)]
    measured = analyze(report, samples[:480]+slow)[1]
    assert measured['transitions'] == 4 and measured['identifiedPerSecond'] == 6.25
    assert measured['lowerAndUpperMs'] == [[135, 141], [135, 141]]
