import json
from hashlib import sha256
import shutil

import numpy as np
import pytest
import tifffile
from PIL import ImageCms

from backend.algorithms import separate
from backend.star_processing import encode16, process_stars
from tools.p0_flow import measure as measure_flow
from tools.p0_fixture import prepare, read_rgb16, script_source
from tools.p0_depth import compare as compare_depth
from tools.p0_host import prepare_host
from tools import p0_host_compare
from tools.p0_regions import measure as measure_regions
from tools.p0_replay import generate as generate_replay
from tools.p0_visible import analyze


@pytest.mark.skipif(not shutil.which('node'), reason='Panel flow requires Node.js')
@pytest.mark.parametrize('glow', [True, False])
def test_panel_to_bridge_preserves_final_pixels_through_gesture_and_apply(tmp_path, glow):
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    pixels = np.zeros((521, 245, 3), np.uint16)
    pixels[13::20, 12::20] = [59000, 61600, 43000]
    path = tmp_path/'星点 桥接.tif'
    tifffile.imwrite(path, pixels, iccprofile=icc, photometric='rgb')
    report = measure_flow(path, glow, verify=True, switch_tools=glow)
    if glow:
        assert report['joint']
        stars, first, final = report['endpointHashes']
        # Adaptive glow follows the original catalog, independent of shrink strength.
        assert first == final and stars != first
        assert first != sha256(bytes(pixels.nbytes)).hexdigest()
        assert report['counts']['posted'] == 2
    raw = np.ones((*pixels.shape[:2], 4), np.float32)
    raw[..., :3] = pixels.astype(np.float32)/65535
    exact, _ = process_stars(raw, dict(reduction=dict(enabled=True, strength=.38, dim=.6, bright=.75),
                                       glow=dict(enabled=glow, adaptive=1)), tmp_path)
    assert report['lastHash'] == sha256(encode16(exact)).hexdigest()
    assert report['writtenRGB16'] == sha256(encode16(exact[..., :3])).hexdigest()
    assert report['counts']['fullBytes'] == 2*pixels.nbytes
    assert report['frames'] == (7 if glow else 5) and report['counts']['full'] == 2
    assert report['counts']['sourceBytes'] == pixels.nbytes
    assert report['photoshop'] is False


@pytest.mark.skipif(not shutil.which('node'), reason='Panel flow requires Node.js')
@pytest.mark.parametrize('immediate', [True, False])
def test_radius_flow_uses_the_last_setting_and_compares_exact_rgb16(tmp_path, immediate):
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    pixels = np.zeros((704, 968, 3), np.uint16)
    pixels[13::20, 12::20] = [59000, 61600, 43000]
    path = tmp_path/'星点 半径.tif'
    tifffile.imwrite(path, pixels, iccprofile=icc, photometric='rgb')
    report = measure_flow(path, True, verify=True, radius_ms=145, region_delay_ms=4,
                          release_ms=54, immediate_full=immediate)
    drag = report['radius']
    assert drag['inputs'][-1]['value'] == report['settings']['glow']['radius'] == 18
    assert len(drag['inputs']) == 9 and drag['inputs'][-1]['ms'] <= drag['release']
    assert report['photoshop'] is False and report['counts']['uploads'] == 1
    assert len(drag['jobs']) == report['counts']['posted']
    assert drag['jobs'][-1]['value'] == 18 and drag['jobs'][-1]['state'] == 'done'
    assert drag['beforeRelease'] <= len(drag['patches'])
    if immediate:
        assert not drag['finish'] and not any(job['deferred'] for job in drag['jobs'])
    assert all(patch['latency'] >= 0 and 10 <= patch['value'] <= 18 for patch in drag['patches'])
    assert report['counts']['posted'] == report['jobs']['done'] + report['jobs'].get('canceled', 0)
    assert report['immediateFull'] == immediate
    raw = np.ones((*pixels.shape[:2], 4), np.float32)
    raw[..., :3] = pixels.astype(np.float32)/65535
    exact, _ = process_stars(raw, dict(reduction=dict(enabled=True, strength=.35, dim=.6, bright=.75),
                                       glow=dict(enabled=True, adaptive=1, radius=18)), tmp_path)
    assert report['lastHash'] == sha256(encode16(exact)).hexdigest()


@pytest.mark.parametrize('kwargs', [dict(radius_ms=10, glow=False), dict(radius_ms=1, switch_tools=True),
                                    dict(radius_ms=-1), dict(release_ms=1), dict(immediate_full=True)])
def test_radius_flow_rejects_conflicting_modes_before_opening_a_file(kwargs):
    with pytest.raises(ValueError):
        measure_flow(None, **dict({'glow': True}, **kwargs))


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
    zoomed = script_source(out, timing_only=True, zoom=200)
    assert 'async function showStarBasis' in zoomed and 'const testZoom = 200;' in zoomed
    drag = script_source(out, gesture=True, zoom=100)
    assert 'function quickPreview' in drag and 'slider.listeners.input()' in drag
    assert '/* PARAMETERS */' not in drag and '/* PROCESSING */' not in drag
    assert 'bridge.json' not in drag and 'fetch(' not in drag


def test_probe_rejects_untagged_sources(tmp_path):
    path = tmp_path/'untagged.tif'
    tifffile.imwrite(path, np.zeros((16, 17, 3), np.uint16), photometric='rgb')
    with pytest.raises(ValueError, match='ICC'):
        prepare(path, path, tmp_path/'bad')
    assert not (tmp_path/'bad').exists()


def test_depth_probe_separates_background_quantization_from_star_signal(tmp_path):
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    stars = np.zeros((80, 80, 3), dtype='<u2')
    stars[38:42, 39:43] = 2400
    tifffile.imwrite(tmp_path/'stars.tif', stars, iccprofile=profile, photometric='rgb')
    records = []
    for depth in [16, 8]:
        script = script_source(tmp_path, depth_probe=depth)
        assert f'const depthProbe = {depth};' in script and 'async function showStarBasis' in script
        data = dict(started=depth, box=dict(left=0, top=0, right=80, bottom=80),
                    height=80, width=80, profile='sRGB', depthProbe=depth, remaining=0,
                    ok=True, restoredDifferences=[dict(count=0), dict(count=0)])
        path = tmp_path/f'probe-{depth}.json'
        path.write_text(json.dumps(data), encoding='utf8')
        records.append(path)
        bg = depth*1000
        for value in ['sky', 0, 50, 100]:
            a = np.full_like(stars, bg)
            if value != 'sky':
                a += stars//2 if value == 100 and depth == 8 else stars
            a.tofile(tmp_path/f'depth-{depth}-{value}.u16')
    out = tmp_path/'report'
    result = compare_depth(*records, out)
    assert result['weak'] == 1
    assert [row['weakOver20'] for row in result['rows']] == [0, 0, 1]
    assert result['rows'][0]['mean'] == 8000
    assert read_rgb16(out/'preview.tif')[1] == profile
    with pytest.raises(ValueError, match='closed, restored'):
        compare_depth(*reversed(records), tmp_path/'bad')


@pytest.mark.parametrize('variant', ['legacy', 'dev'])
def test_compare_host_preloads_matched_native_bands(tmp_path, monkeypatch, variant):
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    pixels = np.random.default_rng(32).integers(0, 65536, (137, 67, 3), dtype=np.uint16)
    for name in ('stars', 'StarStudio-P0-sky', 'reduced-50', 'reduced-100'):
        tifffile.imwrite(tmp_path/(name+'.tif'), pixels, iccprofile=icc, photometric='rgb')

    def legacy(cmd, **kwargs):
        assert cmd == ['git', 'show', p0_host_compare.BASELINE+':plugin/host.js']
        return b'// legacy module'

    monkeypatch.setattr(p0_host_compare.subprocess, 'check_output', legacy)
    out = tmp_path/'同图 对照'
    p0_host_compare.generate(tmp_path, out, variant)
    script = (out/'host.psjs').read_text(encoding='utf8')
    assert ('// legacy module' in script) == (variant == 'legacy')
    assert '/* HOST_MODULE */' not in script and 'P0_FIXTURE' not in script
    assert 'app.documents.length===0' in script and '同图 对照' in script
    rgba = np.fromfile(out/'reduced-50.bin', '<f4' if variant == 'legacy' else '<u2').reshape(137, 67, 4)
    expected = pixels.astype('<f4')/65535 if variant == 'legacy' else pixels
    np.testing.assert_array_equal(rgba[..., :3], expected)
    assert np.all(rgba[..., 3] == (1 if variant == 'legacy' else 65535))
    if variant == 'dev':
        np.testing.assert_array_equal(np.fromfile(out/'reduced-100.bin', '<u2'), pixels.ravel())
    else:
        assert not (out/'reduced-100.bin').exists()
    tifffile.imwrite(tmp_path/'reduced-50.tif', pixels[:63], photometric='rgb', iccprofile=icc)
    with pytest.raises(ValueError, match='Incompatible reference'):
        p0_host_compare.generate(tmp_path, tmp_path/'bad', variant)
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
    assert (out/'changes-0.bin').read_bytes() == b'\xff'*4  # Dense fixture.
    assert 'Changed pixels fetched' in script


def test_joint_host_exercise_refreshes_only_light_while_preserving_the_unlit_target(tmp_path):
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    stars = np.zeros((128, 128, 3), np.uint16)
    stars[5::13, 9::15] = (54000, 50000, 41000)
    for name in ('StarStudio-P0-sky.tif', 'stars.tif'):
        tifffile.imwrite(tmp_path/name, stars, photometric='rgb', iccprofile=icc)
    out = tmp_path/'joint'
    prepare_host(tmp_path, out, 128, joint=True)
    pixels = np.fromfile(out/'input.f32', '<f4').reshape(128, 128, 4)
    expected, _ = process_stars(pixels, dict(reduction=dict(enabled=True, strength=1)), tmp_path)
    np.testing.assert_array_equal(np.fromfile(out/'end-0.u16', '<u2'),
                                  np.floor(expected[..., :3].astype(np.float64)*65535+.5).ravel())
    assert (out/'end-1.u16').read_bytes() != (out/'refresh.u16').read_bytes()
    assert not (out/'changes-0.bin').exists()
    script = (out/'host.psjs').read_text(encoding='utf8')
    assert '/* JOINT */' not in script and 'Shared layers reused' in script


def test_signed_host_exercise_retains_negative_corrections(tmp_path):
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    stars = np.random.default_rng(5).integers(0, 65536, (64, 64, 3), dtype=np.uint16)
    for name in ('StarStudio-P0-sky.tif', 'stars.tif'):
        tifffile.imwrite(tmp_path/name, stars, photometric='rgb', iccprofile=profile)
    out = tmp_path/'float'
    prepare_host(tmp_path, out, 64, signed=True)
    assert not list(out.glob('*.u16'))
    pixels = np.fromfile(out/'input.f32', '<f4').reshape(64, 64, 4)
    assert np.count_nonzero(pixels < 0) == 16*16*3
    for amount in (35, 70):
        expected, _ = process_stars(pixels, dict(reduction=dict(enabled=True, strength=amount/100)),
                                    tmp_path, encoding='signed')
        actual = np.fromfile(out/f'exact-{amount}.f32', '<f4').reshape(pixels.shape)
        np.testing.assert_array_equal(actual, expected)
        np.testing.assert_array_equal(actual[pixels < 0], pixels[pixels < 0])
    with pytest.raises(ValueError, match='independently'):
        prepare_host(tmp_path, tmp_path/'unsupported', 64, signed=True, region=True)


def test_bounded_region_measurement_retains_only_aggregate_statistics(tmp_path):
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    path = tmp_path/'星点.tif'
    pixels = np.random.default_rng(50).integers(0, 65536, (200, 215, 3), dtype=np.uint16)
    tifffile.imwrite(path, pixels, photometric='rgb', iccprofile=profile)
    report = measure_regions(path, [(85, 91)], radius=1, poll_ms=10, next_radius=2)
    rows = report['rows']
    assert [r['name'] for r in rows] == ['first', 'reduction', 'changeHalo', 'strength', 'reductionWithGlow', 'radius']
    assert rows[-1]['settings'] == {**rows[-2]['settings'], 'glow': {**rows[-2]['settings']['glow'], 'radius': 2}}
    for row in rows:
        assert row['doneMs'] > 0 and row['polls'] >= 1
        if 'deliveredMs' in row:
            assert 0 < row['readyMs'] <= row['deliveredMs'] <= row['doneMs']
            assert row['bytes'] == 85*91*8
            assert row['maxCode'] <= (1 if 'glow' in row['settings'] else 0)
    np.testing.assert_array_equal(tifffile.imread(path), pixels)


def test_visual_metric_requires_observed_changes_and_calibration(tmp_path):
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
    # Calibration itself can take 300 ms at 200% zoom. Recompute from
    # samples, not a possibly stale summary supplied alongside them.
    for idx, f in enumerate(trials[0]['frames']):
        f['end'] = f['input']+300
        if idx:
            for row in samples[idx*96:idx*96+60]:
                row[2] = 100-trials[0]['frames'][idx-1]['value']/100
    for trial in trials:
        trial['method'] = 'host'
    path, out = tmp_path/'run.json', tmp_path/'实测回放.html'
    report.update(width=6064, height=4040, zoom=200, started=7, remaining=0, ok=True, private='PRIVATE')
    path.write_text(json.dumps(report), encoding='utf8')
    source = path.with_suffix('.visible.json')
    source.write_text(json.dumps(dict(samples=samples[:480]+slow, analysis=['PRIVATE'])), encoding='utf8')
    generate_replay([path], out)
    text = out.read_text(encoding='utf8')
    assert 'PRIVATE' not in text and '/* TRACES */' not in text
    [trace] = json.loads(text.split('const runs=')[1].split(';')[0])
    assert trace['requests'][1] == [160, 50] and trace['display'][0] == [1, 0]
    assert trace['metrics']['identifiedPerSecond'] == 6.25
    with pytest.raises(FileExistsError):
        generate_replay([path], out)
    source.write_text('{"samples":[]}', encoding='utf8')
    with pytest.raises(ValueError, match='calibrated'):
        generate_replay([path], tmp_path/'wrong.html')
    assert not (tmp_path/'wrong.html').exists()


def test_scheduled_latency_includes_queue_and_reports_skipped_requests():
    trials = [dict(kind='duplicate', method='host', force=True, interval=480,
                   frames=[dict(input=i*480, value=v) for i, v in enumerate((0, 100, 0))])]
    samples = [[t, t+1, 99 if 480 <= t < 960 else 100] for t in range(0, 1440, 5)]
    events = [dict(seq=i, value=v, planned=1999+50*i, input=2000+50*i, handled=2002+50*i)
              for i, v in enumerate([0, 30, 50, 70, 100])]
    frames = [dict(**e, start=e['input']+20, end=e['input']+90, shown=True) for e in events[::2]]
    samples += [[t, t+1, 100 if t < 2180 else 99.5 if t < 2280 else 99] for t in range(2000, 2490, 5)]
    trials.append(dict(kind='duplicate', method='host', force=True, interval=50, jobs=1, events=events, frames=frames))
    traces = []
    row = analyze(dict(trials=trials), samples, traces=traces)[1]
    assert [row[k] for k in ['requests', 'submitted', 'transitions']] == [5, 3, 2]
    assert row['dispatchMs'] == [1, 1, 1] and row['handlerMs'] == [2, 2, 2]
    assert row['queueMs'] == [20, 20, 20] and row['hostMs'] == [70, 70, 70]
    assert row['lowerAndUpperMs'] == [[75, 81], [75, 81]]
    assert row['finalVisible'] and traces[0]['requests'][3] == [150, 70]
    frames.pop()
    assert not analyze(dict(trials=trials), samples)[1]['finalVisible']
