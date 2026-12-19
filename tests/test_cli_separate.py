from hashlib import sha256
import json
import os

import numpy as np
import pytest
import tifffile

from backend.algorithms import separate
from backend.star_processing import encode16
from test_cli import cli, source
from test_starnet import make_engine


def command(path, engine, output):
    return ['separate', path, '--engine', engine, '--output', output]


def test_modern_license_is_tied_to_engine_and_dry_run_never_executes(source, tmp_path, capsys, monkeypatch):
    engine = make_engine(tmp_path, True)
    terms = tmp_path/'LICENSE.txt'
    terms.write_bytes(b'test terms')
    args = command(source, engine, tmp_path/'results')
    monkeypatch.setattr('backend.algorithms.subprocess.Popen', lambda *a, **k: pytest.fail('ran engine'))
    dry = cli(capsys, *args, '--dry-run', '--stride', 384)
    assert dry['engine']['licenseSha256'] == sha256(terms.read_bytes()).hexdigest()
    assert not dry['engine']['licenseConfirmed']
    assert not dry['outputs'] and not args[-1].exists()
    assert 'test terms' not in str(dry) and str(tmp_path) not in str(dry)
    missing = cli(capsys, *args, code=3)
    assert '许可' in missing['error']['message']
    args += ['--license-sha256', dry['engine']['licenseSha256']]
    assert cli(capsys, *args, '--dry-run')['engine']['licenseConfirmed']
    terms.write_bytes(b'new test terms')
    cli(capsys, *args, code=3)
    assert not (tmp_path/'results').exists()


@pytest.mark.parametrize('encoding', ['black','gray'])
def test_offline_separation_preserves_profile_reconstructs_and_feeds_workflow(source, tmp_path, capsys, monkeypatch, encoding):
    engine = make_engine(tmp_path)
    output = tmp_path/'星点 候选'
    args = command(source, engine, output)+['--encoding', encoding, '--stride', 128]
    pixels = tifffile.imread(source)
    with tifffile.TiffFile(source) as original:
        icc = original.pages[0].tags.valueof(34675)
    data = pixels.astype('f4')/65535
    model = .8*data+.03
    def fake(image, workdir, exe, stride, progress, license_sha256, report):
        np.testing.assert_array_equal(data, image)
        assert exe == engine and stride == 128
        (workdir/'starless.tif').write_bytes(b'temp')
        report({'engineSeconds':.5})
        progress(1)
        return model
    monkeypatch.setattr('backend.algorithms.starnet', fake)
    dry = cli(capsys, *args, '--dry-run')
    assert not output.exists()
    record = cli(capsys, *args, '--progress')
    assert record['outputs'] == dry['plannedOutputs']
    assert set(record['outputs']) == {f.name for f in output.iterdir()} == {'starless.tif','stars.tif','report.json','workflow.json'}
    assert record['encoding'] == encoding and record['engine']['provider'].startswith('CPU')
    b, s = separate(data, model, preserve_model=encoding=='gray')
    for name, expected in [('starless.tif', b), ('stars.tif', s)]:
        with tifffile.TiffFile(output/name) as saved:
            np.testing.assert_array_equal(saved.asarray(), encode16(expected))
            assert saved.pages[0].tags.valueof(34675) == icc
    workflow = output/'workflow.json'
    assert json.loads(workflow.read_text('utf8'))['encoding'] == encoding
    cli(capsys, 'run', workflow, '--output', tmp_path/'composite', '--dry-run')
    cli(capsys, *args, code=5)
    np.testing.assert_array_equal(tifffile.imread(source), pixels)


def test_cli_rejects_unsupported_stride_and_unavailable_model_before_running(source, tmp_path, capsys):
    engine = make_engine(tmp_path)
    args = command(source, engine, tmp_path/'output')
    cli(capsys, *args, '--stride', 384, code=2)
    (tmp_path/'starnet2_weights.pb').unlink()
    assert 'starnet2_weights.pb' in cli(capsys, *args, '--dry-run', code=3)['error']['message']
    assert not args[-1].exists()


@pytest.mark.parametrize('outcome', ['changed', 'canceled', 'failed'])
def test_never_publish_stale_or_partial_separation(source, tmp_path, capsys, monkeypatch, outcome):
    engine = make_engine(tmp_path)
    args = command(source, engine, tmp_path/'output')
    def interrupt(image, *a):
        if outcome == 'canceled':
            raise KeyboardInterrupt
        if outcome == 'failed':
            raise RuntimeError('secret local engine log')
        os.utime(source, (100,100))
        return image
    monkeypatch.setattr('backend.algorithms.starnet', interrupt)
    r = cli(capsys, *args, code={'changed':3,'canceled':130,'failed':6}[outcome])
    assert not args[-1].exists() and not tuple(tmp_path.glob('.starstudio-*'))
    assert 'secret local engine log' not in str(r)
