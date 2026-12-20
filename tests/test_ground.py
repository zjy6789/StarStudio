from pathlib import Path

import cv2
import numpy as np
import pytest
import tifffile

from backend.ground_alignment import prepare_ground, register_ground
from backend.stack_io import write_result
from backend.stacking import stack
from test_stack_layers import sequence


def frames(tmp_path):
    paths = []
    rng = np.random.default_rng(384)
    for index in range(5):
        data = rng.normal(.10, .005, (144, 232, 3)).astype('f4')
        data[:, :2] = (-.005, 1.3, .5)
        if index == 0:
            data[50:56, 90:95] += .75
        path = tmp_path/f'无星地景 {index}.tif'
        write_result(path, data, {'space': 'prophoto'}, 'tiff32')
        paths.append(str(path))
    return paths


def ground(tmp_path, paths, **options):
    return stack(dict(paths=paths, format='tiff32', target='ground',
                      output=str(tmp_path/'地景.tif'), **options), tmp_path, lambda _: None, lambda _: None)


def test_fixed_tripod_releases_each_input_before_the_next_decode(tmp_path, monkeypatch):
    import weakref
    from backend import stacking

    paths = frames(tmp_path)
    read = stacking.read_frame
    previous = []

    def track(path):
        assert not previous or previous[-1]() is None
        pixels, meta = read(path)
        previous.append(weakref.ref(pixels))
        return pixels, meta

    monkeypatch.setattr(stacking, 'read_frame', track)
    ground(tmp_path, paths)
    assert len(previous) == len(paths)


def test_save_does_not_hold_finished_accumulator_or_unused_reference(tmp_path, monkeypatch):
    from backend import stacking

    paths = frames(tmp_path)
    save, allocate = stacking.save_single, np.lib.format.open_memmap
    scratch = []

    def track(path, *args, **kwargs):
        array = allocate(path, *args, **kwargs)
        if Path(path).name in ('reference.npy', 'accumulator.npy'):
            scratch.append(array._mmap)
        return array

    def verify(*args, **kwargs):
        assert all(mapping.closed for mapping in scratch)
        return save(*args, **kwargs)

    monkeypatch.setattr(np.lib.format, 'open_memmap', track)
    monkeypatch.setattr(stacking, 'save_single', verify)
    ground(tmp_path, paths)


def test_ground_combines_mixed_storage_orientations_in_display_coordinates(tmp_path):
    view = np.arange(80*52*3,dtype='f4').reshape(80,52,3)/8192
    paths = [tmp_path/'one.tif', tmp_path/'two.tif']
    tifffile.imwrite(paths[0],view,photometric='rgb')
    tifffile.imwrite(paths[1],np.rot90(view),photometric='rgb',extratags=[(274,'H',1,6,False)])
    result = ground(tmp_path,paths,mode='mean')
    assert result['resampledFrames'] == 0
    np.testing.assert_array_equal(tifffile.imread(result['output']),view)


@pytest.mark.parametrize('mode', ['mean', 'median', 'sigma', 'maximum', 'minimum'])
def test_fixed_tripod_uses_original_pixels(tmp_path, mode, monkeypatch):
    paths = frames(tmp_path)
    monkeypatch.setattr('backend.stacking.star_catalog', lambda *_: pytest.fail('sky detector must be skipped'))
    result = ground(tmp_path, paths[::-1], mode=mode, qualityReport=True)
    assert result['frames'] == 5 and result['reference'] == paths[2]
    assert result['resampling'] == 'none' and result['coverageMin'] == result['coverageMax'] == 5
    data = np.stack([tifffile.imread(path) for path in paths])
    image = tifffile.imread(result['output'])
    assert image.dtype == np.float32 and image.min() < 0 and image.max() > 1
    if mode == 'sigma':
        assert image[52, 92, 1] < .12 and np.std(image[:, 10:80]) < np.std(data[0, :, 10:80])
    else:
        expected = {'mean': lambda a: a.mean(axis=0, dtype='f8').astype('f4'),
                    'median': lambda a: np.median(a, axis=0),
                    'minimum': lambda a: a.min(axis=0), 'maximum': lambda a: a.max(axis=0)}[mode](data)
        np.testing.assert_array_equal(image, expected)


def test_motion_follows_terrain_not_sky(tmp_path):
    rng = np.random.default_rng(4)
    frame = cv2.GaussianBlur(rng.normal(.3, .1, (400, 600, 3)).astype('f4'), (5, 5), .95)
    current = np.roll(frame, (3, -5), axis=(0, 1))
    current[:250] = np.roll(frame[:250], 9, axis=1)
    ref = prepare_ground(frame, .67)
    matrix, info = register_ground(current, ref)
    np.testing.assert_allclose(matrix[:2, 2], [5, -3], atol=.15)
    assert info['rms'] < .5
    np.testing.assert_array_equal(register_ground(frame, ref)[0], np.eye(3))
    files = []
    for i, pixels in enumerate([current, frame]):
        path = tmp_path/f'f{i}.tif'
        write_result(path, pixels, {'space': 'prophoto'}, 'tiff32')
        files.append(str(path))
    result = ground(tmp_path, files, alignGround=True, groundStart=.67)
    out = tifffile.imread(result['output'])
    assert result['coverageMin'] == 1 and result['coverageMax'] == 2
    assert np.abs(out[280:370, 60:540]-frame[280:370, 60:540]).mean() < .001
    assert np.abs(out[50:200, 60:540]-frame[50:200, 60:540]).mean() > .003


def test_motion_rejects_empty_band_and_large_displacement():
    blank = np.zeros((400,600,3), 'f4')
    with pytest.raises(ValueError, match='地景'):
        prepare_ground(blank, .7)
    texture = np.random.default_rng(9).normal(.1, .04, blank.shape).astype('f4')
    reference = prepare_ground(texture, .55)
    with pytest.raises(ValueError, match='地景|偏移'):
        register_ground(np.roll(texture, 41, axis=1), reference)


@pytest.mark.parametrize('option', [dict(groundStart=1.),dict(alignGround=1),dict(referenceGround=True)])
def test_bad_options_do_not_write(tmp_path, option):
    paths = frames(tmp_path)
    with pytest.raises(ValueError, match='地景|位移'):
        ground(tmp_path, paths, **option)
    assert not (tmp_path/'地景.tif').exists()


def test_changed_source_does_not_publish(tmp_path):
    paths = frames(tmp_path)
    def message(text):
        if '保存' in text:
            Path(paths[0]).write_bytes(b'replaced fixture')
    with pytest.raises(ValueError, match='变化'):
        stack(dict(target='ground', paths=paths, format='tiff32', output=str(tmp_path/'changed.tif')),
              tmp_path, lambda _: None, message)
    assert not (tmp_path/'changed.tif').exists()


@pytest.mark.parametrize('independent',[False,True])
def test_layered_uses_independent_frame_counts_and_unmodified_values(tmp_path,sequence,independent):
    import json
    paths = sequence['paths']
    selected = paths[:2] if independent else paths
    options = dict(paths=selected,mode='mean') if independent else {}
    out = tmp_path/'sky.dng'
    result = stack(dict(sequence,target='both',output=str(out),ground=options,qualityReport=True),
                   tmp_path,lambda _: None,lambda _: None)
    layers = result['layers']
    assert result['target'] == 'both' and result['frames'] == 3 and layers['referenceFrames'] == len(selected)
    assert result['ground']['reference'] == selected[len(selected)//2]
    assert layers['referenceResampled'] is False and layers['referenceVisible'] is False
    assert Path(layers['reference']).name == 'StarStudio_ground_PS.tif'
    expected = np.mean([tifffile.imread(path) for path in selected], axis=0, dtype='f8').astype('f4')
    np.testing.assert_array_equal(tifffile.imread(layers['reference']),expected)
    assert out.exists() and Path(layers['sky']).is_file()
    assert json.loads((tmp_path/'sky.dng.json').read_text('utf8'))['ground'] == result['ground']
    assert not list(tmp_path.glob('.starstudio-*'))


def test_pair_different_sizes_or_cancellation_leave_no_output(tmp_path,sequence):
    paths = frames(tmp_path)
    out = tmp_path/'sky.tif'
    request = dict(sequence,target='both',ground=dict(paths=paths),format='tiff32',output=str(out))
    with pytest.raises(ValueError,match='尺寸不一致'):
        stack(request,tmp_path,lambda _:None,lambda _:None)
    canceled = []
    with pytest.raises(InterruptedError,match='取消'):
        stack(request,tmp_path,lambda _:None,lambda s:canceled.append(s) if s.startswith('天空') else None,
              lambda: bool(canceled))
    assert not out.exists() and not list(tmp_path.glob('StarStudio*'))
    assert not list(tmp_path.glob('.starstudio-*'))


def test_new_file_at_save_and_similarly_named_scratch_are_safe(tmp_path,monkeypatch):
    from backend import stack_layers
    paths = frames(tmp_path)
    old = tmp_path/'地景.tif.part'
    old.write_bytes(b'not staging')
    out = tmp_path/'地景.tif'
    write = stack_layers.write_result
    def collision(*args, **kwargs):
        out.write_bytes(b'other app')
        return write(*args, **kwargs)
    monkeypatch.setattr(stack_layers, 'write_result', collision)
    with pytest.raises(ValueError, match='已存在'):
        ground(tmp_path,paths)
    assert old.read_bytes() == b'not staging' and out.read_bytes() == b'other app'
    assert not (tmp_path/'地景.tif.json').exists() and not list(tmp_path.glob('.starstudio-*'))
