from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.request

import numpy as np
from PIL import ImageCms
import pytest
import tifffile

from backend.cli import main
from backend.cli_files import star_input
from backend.server import Handler, Store
from backend.star_processing import process_stars


@pytest.fixture
def source(tmp_path):
    path = tmp_path/'带 空格的星点.tif'
    data = np.random.default_rng(5).integers(0, 65536, (539, 273, 3), dtype=np.uint16)
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    tifffile.imwrite(path, data, photometric='rgb', metadata=None, iccprofile=icc)
    return path


def cli(cap, *args, code=0):
    actual = main([str(a) for a in args]+['--json'])
    out, err = cap.readouterr()
    assert actual == code, (out[-500:], err[-500:])
    assert len(out.splitlines()) == 1
    record = json.loads(out)
    assert record['ok'] == (code == 0)
    assert record['schemaVersion'] == 1 and record['requestId']
    if code:
        assert record['error']['code'] and record['nextActions']
        assert record['outputs'] == []
    return record


def compare(source, path):
    return 'compare', source, '--encoding', 'black', '--output', path


def test_process_stars_uses_the_panel_defaults_one_tiff_and_no_overwrite(tmp_path, capsys):
    source = tmp_path/'实拍 星点.tif'
    out = tmp_path/'加工 结果'
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    pixels = np.zeros((242, 181, 3), 'u2')
    pixels[30:41, 30:41] = [65535, 56000, 48800]
    pixels[111:115, 120:124] = [8300, 9800, 10500]
    tifffile.imwrite(source, pixels, photometric='rgb', metadata=None, iccprofile=icc)
    args = ['process', source, '--encoding', 'black', '--output', out, '--glow', .8,
            '--glow-radius', 8, '--selection', .8, '--glow-color', 1.5]
    dry = cli(capsys, *args, '--dry-run')
    assert dry['plannedOutputs'] == ['stars.tif', 'report.json'] and not out.exists()
    r = cli(capsys, *args)
    assert set(r['outputs']) == {p.name for p in out.iterdir()} == {'stars.tif', 'report.json'}
    row = r['runs'][0]
    settings = row['settings']
    assert settings['reduction']['dim'] == .6 and settings['reduction']['bright'] == .75
    assert settings['glow']['adaptive'] == 1 and settings['glow']['color'] == 1.5
    assert row['selectedStars'] == 1
    expected = process_stars(pixels.astype('f4')/65535, settings, tmp_path)[0]
    with star_input(out/'stars.tif') as (target, actual, _):
        assert icc == actual
        np.testing.assert_array_equal(target, np.floor(expected.astype('f8')*65535+.5).astype('u2'))
    cli(capsys, *args, code=5)
    np.testing.assert_array_equal(tifffile.imread(source), pixels)


def test_cli_offline_discovery_is_independent_of_workdir_and_does_not_start_a_service(tmp_path):
    root = Path(__file__).resolve().parents[1]
    for op in ('info', 'doctor'):
        proc = subprocess.run([sys.executable, '-B', str(root/'tools/starstudio.py'), '--json', op, '--dry-run'],
                              cwd=tmp_path, capture_output=True, timeout=15)
        assert proc.returncode == 0, proc.stderr
        data = json.loads(proc.stdout)
        assert data['ok'] and data['dryRun'] and len(data['starCoreSha256']) == 64
        assert 'token' not in proc.stdout.decode().lower()
        assert str(root) not in proc.stdout.decode()
        if op == 'doctor':
            assert data['optional']['starNet']['consent'] == 'notChecked'
    assert list(tmp_path.iterdir()) == []


def test_photoshop_doctor_only_lists_and_reports_the_matching_panel(capsys, tmp_path, monkeypatch):
    from backend import cli as commands
    monkeypatch.setenv('COMMONPROGRAMFILES', str(tmp_path))
    monkeypatch.setenv('APPDATA', str(tmp_path))
    agent = tmp_path/'Adobe/Adobe Desktop Common/RemoteComponents/UPI/UnifiedPluginInstallerAgent/UnifiedPluginInstallerAgent.exe'
    agent.parent.mkdir(parents=True)
    agent.touch()
    invoked = []

    def listing(args, **options):
        invoked.append(args)
        assert options['timeout'] <= 10
        return subprocess.CompletedProcess(args, 0, b'3 extensions installed for Photoshop 2026 64 (ver 27.1.0)\n Enabled  Star Studio  0.5.1\n unrelated private plugin')

    monkeypatch.setattr(subprocess, 'run', listing)
    assert 'photoshop' not in cli(capsys, 'doctor')
    assert not invoked
    report = cli(capsys, 'doctor', '--photoshop')
    assert [list(map(str, args)) for args in invoked] == [[str(agent), '/list', 'all']]
    assert 'private' not in str(report) and tmp_path.name not in str(report)
    info = report['photoshop']
    assert info['hostCheck'] == 'meetsMinimum' and info['listedVersions'] == ['27.1.0']
    assert info['panelMatch'] == 'notFound'
    assert info['installedVersions'] == [] and info['loadedPanel'] == 'unverified'
    plugin = commands.ROOT/'plugin'
    spec = json.loads((plugin/'manifest.json').read_bytes())
    installed = tmp_path/'Adobe/UXP/Plugins/External'/(spec['id']+'_'+spec['version'])
    installed.mkdir(parents=True)
    (installed/'manifest.json').write_bytes((plugin/'manifest.json').read_bytes())
    assert cli(capsys, 'doctor', '--photoshop')['photoshop']['panelMatch'] == 'different'
    local = tmp_path/'副本'/'plugin'
    local.mkdir(parents=True)
    launcher = local.parent/'tools/StarStudioLauncher.exe'
    launcher.parent.mkdir()
    launcher.touch()
    for folder in (installed, local):
        (folder/'manifest.json').write_bytes((plugin/'manifest.json').read_bytes())
        (folder/'bridge.json').write_text(json.dumps(dict(launcher=str(launcher), token='private')), encoding='utf8')
    report = commands.photoshop_doctor(local.parent)
    assert report['panelMatch'] == 'same' and 'private' not in str(report)
    (installed.parent/(spec['id']+'_0.0.1')).mkdir()
    (installed.parent/(spec['id']+'_private')).mkdir()
    report = commands.photoshop_doctor(local.parent)
    assert set(report['installedVersions']) == {'0.0.1', spec['version']}
    assert report['loadedPanel'] == 'unverified' and 'private' not in str(report)
    (installed/'bridge.json').write_text('{}', encoding='utf8')
    assert commands.photoshop_doctor(local.parent)['panelMatch'] == 'different'
    (local/'bridge.json').write_text('{}', encoding='utf8')
    assert commands.photoshop_doctor(local.parent)['panelMatch'] == 'different'


@pytest.mark.parametrize('mode, status', [('absent','missingUPIA'),('timeout','timeout'),('error','listFailed'),
                                          ('empty','unconfirmed'),('old','belowMinimum')])
def test_photoshop_host_uncertainty_does_not_block_offline_processing(capsys, tmp_path, monkeypatch, mode, status):
    monkeypatch.setenv('COMMONPROGRAMFILES', str(tmp_path))
    monkeypatch.setenv('APPDATA', str(tmp_path))
    if mode != 'absent':
        agent = tmp_path/'Adobe/Adobe Desktop Common/RemoteComponents/UPI/UnifiedPluginInstallerAgent/UnifiedPluginInstallerAgent.exe'
        agent.parent.mkdir(parents=True)
        agent.touch()
    def listing(args, **options):
        if mode == 'timeout':
            raise subprocess.TimeoutExpired(args, 10)
        return subprocess.CompletedProcess(args, int(mode == 'error'), b'Photoshop 2023 64 (ver 24.4.1)' if mode == 'old' else b'')
    monkeypatch.setattr(subprocess, 'run', listing)
    result = cli(capsys, 'doctor', '--photoshop')
    assert result['photoshop']['hostCheck'] == status and result['warnings']


@pytest.mark.parametrize('encoding', ['black', 'gray'])
def test_explicit_untagged_editable_stars_keep_encoding_and_require_opt_in(capsys, tmp_path, encoding):
    src, out = tmp_path/'原素材.tif', tmp_path/'另存'
    pixels = np.full((150, 220, 3), 32768 if encoding == 'gray' else 0, 'u2')
    pixels[60:74, 80:95] = [58000, 61000, 50000]
    if encoding == 'gray':
        pixels[74:78, 80:95] = 25000
    tifffile.imwrite(src, pixels, photometric='rgb', metadata=None)
    args = ['process', src, '--output', out, '--encoding', encoding]
    cli(capsys, *args, code=3)
    args.append('--allow-untagged')
    cli(capsys, *args, '--split-glow', code=2)
    result = cli(capsys, *args, '--split-glow', '--glow', 1)
    assert result['encoding'] == encoding and result['warnings']
    assert result['glowBlend'] == ('linearDodge' if encoding=='gray' else 'screen')
    assert set(result['outputs']) == {'stars.tif', 'glow.tif', 'report.json'}
    stars, light = [tifffile.imread(out/name).astype('f4')/65535 for name in ['stars.tif', 'glow.tif']]
    with tifffile.TiffFile(out/'stars.tif') as file:
        assert file.pages[0].tags.get(34675) is None
    alone = cli(capsys, 'process', src, '--encoding', encoding, '--glow', 1, '--allow-untagged',
                '--output', tmp_path/'组合')
    assert alone['outputs'] == ['stars.tif', 'report.json']
    combined = tifffile.imread(tmp_path/'组合'/'stars.tif').astype('f4')/65535
    assert light.max() > 0
    mix = stars+light if encoding=='gray' else stars+(1-stars)*light
    np.testing.assert_allclose(mix, combined, atol=1.1/65535)
    np.testing.assert_array_equal(tifffile.imread(src), pixels)


def test_info_includes_default_units_and_inspection_shares_the_input_check(capsys, source, tmp_path):
    spec = cli(capsys, 'info', '--parameters')
    assert spec['parameters']['reduction']['parameters']['strength']['default'] == .35
    assert spec['parameters']['glow']['parameters']['radius']['unit'] == 'px'
    row = cli(capsys, 'inspect', source)['files'][0]
    assert row['width'] == 273 and row['bits'] == 16 and not row['starInputIssues']
    assert row['capture']['captured'] is None
    with star_input(source) as (pixels, profile, header):
        assert not pixels.flags.writeable
        assert header['icc']['sha256'] == sha256(profile).hexdigest()
    (tmp_path/'broken.tif').write_bytes(b'not a photo')
    results = cli(capsys, 'inspect', tmp_path, code=3)
    assert results['count'] == 2 and 'unreadable_or_unsupported' in results['compatibilityIssues']
    assert str(tmp_path) not in json.dumps(results, ensure_ascii=False)


def test_inspect_float_dng_reads_stored_metadata_without_libraw_conversion(capsys,tmp_path,monkeypatch):
    from backend.stack_io import write_result
    path=tmp_path/'天空 母版.dng'
    write_result(path,np.linspace(-.1,1.4,120*92*3,dtype='f4').reshape(92,120,3),{'space':'prophoto'},'dng')
    monkeypatch.setattr(tifffile.TiffPage,'asarray',lambda *args,**kw:pytest.fail('decoded pixels'))
    row=cli(capsys,'inspect',path)['files'][0]
    assert row['format']=='RAW' and row['linearDng'] is True
    assert [row[k] for k in ('bits','dtype','channels','whiteLevel')]==[32,'float32',3,1]
    assert row['activeArea']==[0,0,120,92] and row['orientation']==1
    assert row['starInputIssues']==['raw_requires_development_and_separation']


def test_inspect_linear_dng_uses_full_resolution_subifd_and_per_channel_levels(capsys,tmp_path):
    path=tmp_path/'stack.dng'
    with tifffile.TiffWriter(path) as out:
        out.write(np.zeros((4,5,3),'u1'),photometric='rgb',subfiletype=1,subifds=1,
                  extratags=[(274,'H',1,6,False),(50706,'B',4,(1,4,0,0),False)])
        out.write(np.zeros((32,42,3),'u2'),photometric=34892,planarconfig='contig',extrasamples=False,
                  extratags=[(50717,'I',3,(63000,64000,65000),False),(50829,'I',4,(2,3,31,40),False)])
    row=cli(capsys,'inspect',path)['files'][0]
    assert (row['width'],row['height'],row['bits'])==(42,32,16)
    assert row['whiteLevel']==[63000,64000,65000]
    assert row['orientation']==6 and row['activeArea']==[3,2,37,29]


@pytest.mark.parametrize('problem', ['untagged', 'rgba', 'gray', 'multi', 'rotated', 'float', 'compressed'])
def test_star_input_cannot_be_silently_converted(capsys, source, problem, tmp_path):
    with tifffile.TiffFile(source) as f:
        profile = f.pages[0].tags.valueof(34675)
    photo = tmp_path/'other.tif'
    shape = (4, 8, 4 if problem == 'rgba' else 3)
    pixels = np.ones(shape if problem != 'gray' else (4, 8), dtype=np.float32 if problem=='float' else np.uint16)
    tifffile.imwrite(photo, pixels, iccprofile=None if problem=='untagged' else profile,
                     photometric='minisblack' if problem=='gray' else 'rgb', metadata=None,
                     compression='deflate' if problem=='compressed' else None,
                     extratags=[(274, 'H', 1, 3, False)] if problem=='rotated' else [])
    if problem == 'multi':
        tifffile.imwrite(photo, pixels, photometric='rgb', append=True)
    row = cli(capsys, 'inspect', photo)['files'][0]
    assert row['starInputIssues']
    failure = cli(capsys, *compare(photo, tmp_path/'dest'), '--dry-run', code=3)
    assert row['starInputIssues'][0] in failure['error']['message']
    assert not (tmp_path/'dest').exists()


def test_offline_dry_run_and_cancellation_never_publish_or_overwrite(capsys, source, tmp_path, monkeypatch):
    from backend import cli_stars
    before = source.read_bytes()
    out = tmp_path/'候选 1'
    args = compare(source, out)
    def canceled(*args, **kwargs):
        raise KeyboardInterrupt()
    monkeypatch.setattr(cli_stars, 'process_stars', canceled)
    dry = cli(capsys, *args, '--dry-run')
    assert dry['outputs'] == [] and dry['pixelBytes'] > 0 and not out.exists()
    cli(capsys, *args, code=130)
    assert list(tmp_path.iterdir()) == [source]
    out.mkdir()
    (out/'v01.tif').write_bytes(b'personal')
    for dest in [out, source, tmp_path, tmp_path/'missing'/'other']:
        cli(capsys, *compare(source, dest), code=5)
    assert (out/'v01.tif').read_bytes() == b'personal' and source.read_bytes() == before


def test_rejects_output_claimed_by_another_writer_before_publish(capsys, source, tmp_path, monkeypatch):
    from backend import cli_stars
    out = tmp_path/'new'
    render = cli_stars._render
    def competing(*args, **kwargs):
        render(*args, **kwargs)
        out.mkdir()
        (out/'v01.tif').write_bytes(b'owned')
    monkeypatch.setattr(cli_stars, '_render', competing)
    cli(capsys, *compare(source, out), code=5)
    assert (out/'v01.tif').read_bytes() == b'owned'
    assert not list(tmp_path.glob('.starstudio-*'))


def test_staging_permission_error_is_not_retried_as_a_name_collision(capsys, source, tmp_path, monkeypatch):
    import os
    mkdir = os.mkdir
    attempts = []
    def deny(path, *args, **kwargs):
        if Path(path).name.startswith('.starstudio-'):
            attempts.append(path)
            assert len(attempts) == 1
            raise PermissionError('denied')
        return mkdir(path, *args, **kwargs)
    monkeypatch.setattr(os, 'mkdir', deny)
    result = cli(capsys, *compare(source, tmp_path/'new'), code=5)
    assert result['error']['code'] == 'IO'
    assert len(attempts) == 1 and list(tmp_path.iterdir()) == [source]


def test_bad_arguments_have_stable_exit_codes(capsys, source, tmp_path):
    out = tmp_path/'output'
    cli(capsys, 'compare', source, '--output', out, code=2)
    cli(capsys, 'benchmark', source, '--encoding', 'black', '--full', '--crop', 0, 0, 10, 10, code=2)
    for args in [('--strengths', 'nan'), ('--glow-radius', 2), ('--radius', 8.2), ('--crop', 273, 0, 3, 2)]:
        cli(capsys, *compare(source, out), *args, code=2)
    assert not out.exists()


def test_compare_handles_deep_unicode_paths_and_progress_on_stderr(capsys, source, tmp_path):
    directory = tmp_path.joinpath(*(['深层 带空格照片目录 0123456789']*12))
    directory.mkdir(parents=True)
    photo = directory/source.name
    photo.write_bytes(source.read_bytes())
    out = directory/'星点 候选'
    assert len(str(photo.resolve())) > 260
    assert main(['--json', *map(str, compare(photo, out)), '--strengths', '.32', '--progress']) == 0
    stdout, stderr = capsys.readouterr()
    result = json.loads(stdout)
    assert result['outputs'] and (out/'comparison.tif').exists()
    events = [json.loads(s) for s in stderr.splitlines()]
    assert all(x['requestId'] == result['requestId'] for x in events)
    assert events[-1]['done'] == events[-1]['total'] == 539


def test_benchmark_reports_actual_stage_reuse_and_invalidation(capsys, source):
    result = cli(capsys, 'benchmark', source, '--encoding', 'black', '--crop', 16, 210, 100, 71, '--glow', .75)
    assert result['timingScope'] == 'offline-region'
    assert any('FFT' in warning for warning in result['warnings'])
    assert result['runs'][0]['channelSum'] == result['runs'][1]['channelSum']
    assert [tuple(x['hits'].values()) for x in result['runs']] == [(0,0), (1,1), (1,0), (0,0), (0,0)]
    assert result['outputs'] == []


def test_frame_scan_reports_per_candidate_progress_and_bands_oversized_inputs(capsys, tmp_path, source):
    args = ['benchmark', str(source), '--encoding', 'black', '--glow', '1', '--full', '--progress', '--json']
    assert main(args) == 0
    raw, progress = capsys.readouterr()
    report = json.loads(raw)
    assert report['timingScope'] == 'offline-frame'
    assert [row['bands'] for row in report['runs']] == [1]*5
    assert [list(v.values()) for v in report['cache'].values()] == [[0,0],[1,1],[1,0],[0,0],[0,0]]
    events = [json.loads(line) for line in progress.splitlines()]
    assert [event['done'] for event in events] == [539*i for i in range(1, 6)]
    assert events[-1]['total'] == events[-1]['done']
    with tifffile.TiffFile(source) as file:
        icc = file.pages[0].tags.valueof(34675)
    big = tmp_path/'large.tif'
    # Reserve a sparse TIFF for the header-only dry run, never read a pixel.
    tifffile.imwrite(big, shape=(5001, 5000, 3), dtype=np.uint16, photometric='rgb', metadata=None, iccprofile=icc)
    plan = cli(capsys, *compare(big, tmp_path/'out'), '--glow', 1, '--dry-run')
    assert plan['timingScope'] == 'offline-banded'
    assert any('FFT' in warning for warning in plan['warnings'])
    assert not (tmp_path/'out').exists()


def test_version_compare_verifies_full_images_then_recrops_at_same_coordinates(capsys, source, tmp_path):
    old, new = tmp_path/'旧版本', tmp_path/'新版本'
    cli(capsys, *compare(source, old), '--crop', 0, 0, 22, 77)
    baseline = json.loads((old/'report.json').read_text(encoding='utf8'))
    baseline['starCoreSha256'] = 'a'*64
    changed = tifffile.memmap(old/'v02.tif', mode='r+')
    before = int(changed[136, 28, 1])
    changed[136, 28, 1] = before+25 if before < 65510 else before-25
    changed[0, 0, 2] = 65535 if changed[0, 0, 2] == 0 else 0
    changed.flush()
    changed._mmap.close()
    baseline['hashes']['v02.tif'] = sha256((old/'v02.tif').read_bytes()).hexdigest()
    (old/'report.json').write_text(json.dumps(baseline), encoding='utf8')
    initial = {p.name: sha256(p.read_bytes()).hexdigest() for p in old.iterdir()}
    args = [*compare(source, new), '--baseline', old, '--crop', 10, 132, 50, 120]
    dry = cli(capsys, *args, '--dry-run')
    assert not new.exists() and 'version-comparison.tif' in dry['plannedOutputs']
    r = cli(capsys, *args)
    assert set(r['outputs']) == {p.name for p in new.iterdir()}
    assert r['baseline']['starCoreSha256'] == 'a'*64
    assert r['baseline']['layout'] == ['baseline', 'current']
    assert [x['difference16']['changedChannels'] for x in r['runs']] == [0, 2, 0]
    prev = tifffile.imread(old/'v02.tif').astype(np.int32)
    current = tifffile.imread(new/'v02.tif').astype(np.int32)
    diff = np.abs(prev-current)
    assert r['runs'][1]['difference16'] == dict(changedChannels=2, max=diff.max(), mean=diff.mean(), channels=diff.size)
    with star_input(new/'version-comparison.tif') as (pixels, _, meta):
        assert meta['icc'] == r['input']['icc']
        np.testing.assert_array_equal(pixels[:120, 50:100], prev[132:252, 10:60])
        np.testing.assert_array_equal(pixels[120:, 50:100], current[132:252, 10:60])
    assert initial == {p.name: sha256(p.read_bytes()).hexdigest() for p in old.iterdir()}


@pytest.mark.parametrize('problem', ['source', 'settings', 'hash', 'missing', 'report', 'unsafe-id'])
def test_incompatible_reference_never_publishes(capsys, source, tmp_path, problem):
    old, new = tmp_path/'old', tmp_path/'new'
    cli(capsys, *compare(source, old))
    args = [*compare(source, new), '--baseline', old]
    if problem == 'source':
        with source.open('ab') as f:
            f.write(b'changed')
    if problem == 'settings':
        args += ['--radius', 2]
    if problem == 'hash':
        (old/'v02.tif').write_bytes(b'edited')
    if problem == 'missing':
        (old/'v01.tif').unlink()
    if problem == 'report':
        (old/'report.json').write_bytes(b'{')
    if problem == 'unsafe-id':
        data = json.loads((old/'report.json').read_text(encoding='utf8'))
        data['runs'][0]['id'] = '../outside'
        (old/'report.json').write_text(json.dumps(data), encoding='utf8')
    for extra in [[], ['--dry-run']]:
        row = cli(capsys, *args, *extra, code=3)
        assert row['outputs'] == [] and not new.exists()
    assert not list(tmp_path.glob('.starstudio-*'))


@pytest.mark.parametrize('glow', [False, True])
def test_full_cli_candidates_match_direct_calculation_across_bands(capsys, source, tmp_path, glow):
    before = source.read_bytes()
    out = tmp_path/'三个 对照'
    args = ['--glow', .6, '--glow-radius', 2] if glow else []
    r = cli(capsys, *compare(source, out), '--crop', 10, 180, 210, 190, *args)
    assert set(p.name for p in out.iterdir()) == set(r['outputs'])
    assert len(r['runs']) == 3 and r['runs'][0]['bands'] == 3
    assert json.loads((out/'report.json').read_text(encoding='utf8'))['hashes'] == r['hashes']
    assert r['inputHashes'] == [sha256(before).hexdigest()]
    reference = tifffile.imread(source).astype(np.float32)/65535
    crops = [tifffile.imread(source)[180:370, 10:220]]
    for row in r['runs']:
        generated = out/(row['id']+'.tif')
        assert sha256(generated.read_bytes()).hexdigest() == r['hashes'][generated.name]
        expected, _ = process_stars(reference, row['settings'], tmp_path)
        raw = np.floor(expected.astype(np.float64)*65535+.5).astype(np.uint16)
        with tifffile.TiffFile(generated) as f:
            assert r['input']['icc']['sha256'] == sha256(f.pages[0].tags.valueof(34675)).hexdigest()
            np.testing.assert_array_equal(f.asarray(), raw)
        crops.append(tifffile.imread(out/(row['id']+'-crop.tif')))
        np.testing.assert_array_equal(crops[-1], raw[180:370, 10:220])
    np.testing.assert_array_equal(tifffile.imread(out/'comparison.tif'), np.concatenate(crops, axis=1))
    assert source.read_bytes() == before


@pytest.mark.parametrize('upload16', [False, True])
@pytest.mark.parametrize('glow', [False, True])
def test_http_formal_job_matches_cli_at_ps16_precision(capsys, tmp_path, source, upload16, glow):
    out = tmp_path/'compare'
    extra = ['--glow', 1, '--glow-radius', 12] if glow else []
    result = cli(capsys, *compare(source, out), '--strengths', .39, '--radius', 1.6, *extra)
    input_pixels = tifffile.imread(source).astype(np.float32)/65535
    h, w, _ = input_pixels.shape
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.store, server.token = Store(tmp_path/'separate-runtime'), 'test-only'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def request(path, payload=None, binary=False):
        body = json.dumps(payload).encode() if isinstance(payload, dict) else payload
        req = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/'+path, body,
                                     headers={'X-Star-Token': server.token})
        with client.open(req, timeout=10) as response:
            return response.read() if binary else json.load(response)
    try:
        setup = request('images', dict(width=w, height=h, components=4, upload16=upload16))
        key = setup['id']
        assert setup.get('upload16', False) is upload16
        rgba = np.ones((h, w, 4), dtype='<f4')
        rgba[..., :3] = input_pixels
        if upload16:
            codes = np.rint(rgba*65535).astype('<u2')
            for top in range(0, h, 180):
                rows = min(180, h-top)
                reply = request(f'images/{key}?y={top}&rows={rows}&format=u16', codes[top:top+rows].tobytes())
                assert reply['ready'] == (top+rows == h)
            np.testing.assert_array_equal(server.store.get(key), rgba)
        else:
            request(f'images/{key}?y=0&rows={h}', rgba.tobytes())
        job = request('jobs', dict(op='processStars', image=key, settings=result['runs'][0]['settings'],
                                   reductionBasis=True, packed16=True, scale=1, starEncoding='black'))['id']
        deadline = time.monotonic()+10
        while (data := request('jobs/'+job))['state'] in ('queued', 'running') and time.monotonic()<deadline:
            time.sleep(.015)
        assert data['state'] == 'done' and data['result']['reductionBasis'] and data['result']['packed16']
        raw = request(f"images/{data['result']['image']}?y=0&rows={h}", binary=True)
        processed = np.frombuffer(raw, dtype='<f4').reshape(h, w, 4)
        expected = np.floor(processed[..., :3].astype(np.float64)*65535+.5).astype(np.uint16)
        np.testing.assert_array_equal(tifffile.imread(out/'v01.tif'), expected)
        packed = request(f"images/{data['result']['image']}?y=0&rows={h}&format=u16", binary=True)
        rgba16 = np.frombuffer(packed, dtype='<u2').reshape(h, w, 4)
        np.testing.assert_array_equal(rgba16[..., :3], expected)
        assert np.all(rgba16[..., 3] == 65535)
        assert data['result'].get('rgb16', False) is upload16
        if upload16:
            rgb = request(f"images/{data['result']['image']}?y=0&rows={h}&format=rgb16", binary=True)
            assert rgb == expected.astype('<u2', copy=False).tobytes()
        assert result['timingScope'] == ('offline-frame' if glow else 'offline-banded')
        assert result['warnings'] == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)
