import json
import subprocess
import sys
import zipfile

import pytest

from tools import candidate_entry
from tools import build_candidate
from tools.build_candidate import panel
from tools.candidate_entry import CCX, PANEL_ID, URL, prepare


@pytest.mark.parametrize('qa, name, port', [(None, 'Star Studio 试用版', 18765), (33, 'Star Studio QA 33', 18766)])
def test_guide_identifies_the_expected_live_version_before_a_trial_upgrade(qa, name, port):
    text = build_candidate.candidate_guide('0.99.42', qa)
    assert text.index('关闭旧') < text.index('安装试用面板.cmd')
    assert name in text and f'共用端口 {port}' in text
    assert '面板与后台 0.99.42' in text and '后台启动中' in text
    assert '两个版本是否一致' not in text


def test_stable_installs_as_daily_panel_and_refuses_trial_identity(tmp_path, monkeypatch):
    daily = tmp_path/'plugin'
    version = panel(daily, stable=True)
    guide = (build_candidate.ROOT/'docs/WINDOWS.md').read_text(encoding='utf8')
    assert f'面板与后台 {version}' in guide
    assert f'StarStudio-{version}-Windows-x64-Setup.exe' in guide
    manifest = json.loads((daily/'manifest.json').read_bytes())
    assert manifest['id'] == 'local.astro.starlayers'
    assert manifest['name'] == manifest['entrypoints'][0]['label']['default'] == 'Star Studio'
    assert manifest['entrypoints'][0]['id'] == 'starLayers'
    assert not (daily/'bridge.json').exists()
    frozen = {}
    def freeze(folder, entry, console):
        assert console
        exec(compile(entry.read_text(encoding='utf8'), str(entry), 'exec'), frozen)
    monkeypatch.setattr(build_candidate, 'freeze', freeze)
    build_candidate.build_runtime(tmp_path, daily, False, stable=True)
    assert frozen['PANEL_ID'] == manifest['id'] != PANEL_ID
    assert frozen['PANEL_NAME'] == 'Star Studio'
    assert frozen['URL'] == 'http://127.0.0.1:8765' != URL
    assert frozen['MUTEX'] == 'Local\\AstroStarLayersBridge'
    assert frozen['CCX'] == 'StarStudio.ccx'
    assert frozen['INSTALLER'] == '安装面板.cmd'
    assert frozen['panel_version'](tmp_path) == version
    with pytest.raises(ValueError, match='身份'):
        prepare(tmp_path)
    with pytest.raises(ValueError, match='正式版'):
        panel(tmp_path/'mixed', qa=33, stable=True)
    with pytest.raises(ValueError, match='--skip-freeze'):
        build_candidate.build_runtime(tmp_path, daily, True)
    for path in ('tools/StarStudioLauncher.exe', 'runtime/StarStudioBridge.exe'):
        file = tmp_path/path
        file.parent.mkdir()
        file.touch()
    frozen['prepare'](tmp_path)
    with zipfile.ZipFile(tmp_path/frozen['CCX']) as z:
        assert json.loads(z.read('manifest.json')) == manifest
        config = json.loads(z.read('bridge.json'))
        assert config['url'] == frozen['URL'] and len(config['token']) == 64
        assert frozen['URL'] in z.read('main.js').decode()
        assert all(z.read(p.name) == p.read_bytes() for p in daily.iterdir())
    assert not (tmp_path/CCX).exists()
    (daily/'main.js').write_bytes(b'wrong panel')
    with pytest.raises(ValueError, match='不匹配'):
        frozen['prepare'](tmp_path)


def test_prepare_is_side_by_side_and_does_not_emit_a_daily_config(tmp_path):
    directory = tmp_path/'plugin'
    version = panel(directory)
    assert not (directory/'bridge.json').exists()
    for path in ('tools/StarStudioLauncher.exe', 'runtime/StarStudioBridge.exe'):
        file = tmp_path/path
        file.parent.mkdir()
        file.touch()
    prepare(tmp_path)
    with zipfile.ZipFile(tmp_path/CCX) as z:
        manifest = json.loads(z.read('manifest.json'))
        config = json.loads(z.read('bridge.json'))
        assert manifest['id'] == PANEL_ID and manifest['version'] == version
        assert manifest['entrypoints'][0]['label']['default'] == 'Star Studio 试用版'
        js = z.read('main.js').decode()
        assert URL in js and '127.0.0.1:8765' not in js
        assert "require('./manifest.json').version" in js and 'if(info.version!==version)' in js
        assert config['url'] == URL and len(config['token']) == 64
        assert str(tmp_path) in config['launcher']
        assert {'star-parameters.json', 'star-processing.js', 'sky-detail.js'} <= set(z.namelist())
    prepare(tmp_path)
    assert json.loads((directory/'bridge.json').read_text(encoding='utf8')) == config


def test_prepare_refuses_another_plugin_without_writing(tmp_path):
    directory = tmp_path/'plugin'
    directory.mkdir()
    (directory/'manifest.json').write_text('{"id":"local.astro.starlayers"}')
    with pytest.raises(ValueError, match='身份'):
        prepare(tmp_path)
    assert not (tmp_path/CCX).exists() and not (directory/'bridge.json').exists()


@pytest.fixture
def trial(tmp_path, monkeypatch):
    root = tmp_path/'试用 A & B'
    root.mkdir()
    panel(root/'plugin')
    monkeypatch.setattr(candidate_entry, 'EXPECTED_PANEL', candidate_entry.panel_digest(root/'plugin'))
    for path in ('tools/StarStudioLauncher.exe', 'runtime/StarStudioBridge.exe'):
        file = root/path
        file.parent.mkdir()
        file.touch()
    monkeypatch.setenv('APPDATA', str(tmp_path/'profile'))
    monkeypatch.setenv('COMMONPROGRAMFILES', str(tmp_path))
    agent = tmp_path/'Adobe/Adobe Desktop Common/RemoteComponents/UPI/UnifiedPluginInstallerAgent/UnifiedPluginInstallerAgent.exe'
    agent.parent.mkdir(parents=True)
    agent.touch()
    monkeypatch.setattr(sys, 'stdin', type('Terminal', (), {'isatty': lambda self: True})())
    return root


@pytest.mark.parametrize('case', ['cancel', 'noninteractive', 'noHost', 'matched', 'different', 'failed', 'stale', 'installed'])
def test_manual_setup_only_installs_own_trial_after_confirmation(trial, monkeypatch, capsys, case):
    import os
    from pathlib import Path
    import shutil

    target = Path(os.environ['APPDATA'])/'Adobe/UXP/Plugins/External'
    installed = target/(PANEL_ID+'_'+candidate_entry.panel_version(trial))
    daily = target/'local.astro.starlayers_0.5.1'
    daily.mkdir(parents=True)
    (daily/'bridge.json').write_bytes(b'daily settings')
    if case == 'matched':
        prepare(trial)
        shutil.copytree(trial/'plugin', installed)
    if case == 'different':
        installed.mkdir(parents=True)
    calls = []
    def upia(args, **kwargs):
        calls.append(args[1])
        assert str(args[0]).endswith('UnifiedPluginInstallerAgent.exe')
        if args[1] == '/list':
            return subprocess.CompletedProcess(args, 0, b'' if case == 'noHost' else b'Photoshop (ver 27.1.0)')
        assert args[1:] == ['/install', str(trial/CCX)]
        with zipfile.ZipFile(trial/CCX) as z:
            assert json.loads(z.read('manifest.json'))['id'] == PANEL_ID
        if case == 'installed':
            shutil.copytree(trial/'plugin', installed)
        return subprocess.CompletedProcess(args, 2**32-456 if case == 'failed' else 0, b'private')

    monkeypatch.setattr(subprocess, 'run', upia)
    monkeypatch.setattr('builtins.input', lambda prompt: '' if case == 'cancel' else 'Y')
    if case == 'noninteractive':
        monkeypatch.setattr(sys, 'stdin', None)
    result = candidate_entry.setup_panel(trial)
    assert calls.count('/install') == int(case in ('failed','stale','installed'))
    assert (result == 0) == (case in ('matched','installed'))
    assert (daily/'bridge.json').read_bytes() == b'daily settings'
    text = capsys.readouterr().out
    assert 'private' not in text and 'daily settings' not in text
    if case == 'failed':
        assert '-456' in text
    if case in ('cancel','noninteractive','noHost','different'):
        assert not (trial/CCX).exists()
    if case == 'installed':
        assert '面板与后台' in text and candidate_entry.panel_version(trial) in text


def test_qa_build_has_a_distinct_menu_socket_mutex_and_pinned_pair(tmp_path, monkeypatch):
    directory = tmp_path/'plugin'
    version = panel(directory, qa=25)
    spec = json.loads((directory/'manifest.json').read_bytes())
    assert spec['id'] == 'local.astro.starstudioqa25'
    assert spec['name'] == spec['entrypoints'][0]['label']['default'] == 'Star Studio QA 25'
    assert spec['entrypoints'][0]['id'] == 'starStudioQA25'
    script = (directory/'main.js').read_text('utf8')
    assert '127.0.0.1:18766' in script and URL not in script and '127.0.0.1:8765' not in script
    with pytest.raises(ValueError, match='身份'):
        prepare(tmp_path)
    frozen = {}
    def freeze(folder, entry, console):
        source = entry.read_text('utf8')
        exec(compile(source, str(entry), 'exec'), frozen)
    monkeypatch.setattr(build_candidate, 'freeze', freeze)
    build_candidate.build_runtime(tmp_path, directory, False, qa=25)
    assert frozen['PANEL_ID'] == spec['id'] and frozen['PORT'] == 18766
    assert frozen['MUTEX'] == 'Local\\StarStudioQABridge' != candidate_entry.MUTEX
    assert frozen['panel_version'](tmp_path) == version
    assert frozen['EXPECTED_PANEL'] == candidate_entry.panel_digest(directory)
    with pytest.raises(ValueError, match='--skip-freeze'):
        build_candidate.build_runtime(tmp_path, directory, True, qa=26)


@pytest.mark.parametrize('change', ['main.js', 'manifest.json', 'star-parameters.json', 'frame-panel.js'])
def test_mixed_candidate_files_are_rejected_before_writing(tmp_path, monkeypatch, change):
    directory = tmp_path/'plugin'
    panel(directory)
    expected = candidate_entry.panel_digest(directory)
    monkeypatch.setattr(candidate_entry, 'EXPECTED_PANEL', expected)
    assert candidate_entry.panel_version(tmp_path)
    with (directory/change).open('ab') as f:
        f.write(b' ')
    with pytest.raises(ValueError, match='不匹配'):
        prepare(tmp_path)
    assert not (tmp_path/CCX).exists() and not (directory/'bridge.json').exists()


def test_frozen_entry_and_reuse_must_match_panel_and_backend(tmp_path, monkeypatch):
    directory = tmp_path/'plugin'
    panel(directory)
    frozen = []
    monkeypatch.setattr(build_candidate, 'freeze', lambda folder, entry, console: frozen.append(entry.read_text(encoding='utf8')))
    build_candidate.build_runtime(tmp_path, directory, False)
    assert candidate_entry.panel_digest(directory) in frozen[0]
    build_candidate.build_runtime(tmp_path, directory, True)
    assert len(frozen) == 1
    (tmp_path/'runtime-source.sha256').write_text('outdated backend')
    with pytest.raises(ValueError, match='--skip-freeze'):
        build_candidate.build_runtime(tmp_path, directory, True)


def test_optional_windows_sep_build_rejects_unverified_source_before_compilation(tmp_path):
    from tools import build_sep

    source = tmp_path/'third-party-sources.zip'
    with zipfile.ZipFile(source, 'w') as archive:
        archive.writestr('sep-1.4.1.tar.gz', b'not the verified sdist')
    with pytest.raises(ValueError, match='SHA-256'):
        build_sep.build(source, tmp_path/'compiled')
    assert not (tmp_path/'compiled').exists()


def test_sep_compiler_is_not_a_runtime_dependency(tmp_path, monkeypatch):
    from tools.build_release import freeze

    command = []
    monkeypatch.setattr(subprocess, 'run', lambda cmd, **kw: command.extend(cmd))
    freeze(tmp_path, tmp_path/'entry.py', console=True)
    excluded = [command[i+1].lower() for i, arg in enumerate(command) if arg == '--exclude-module']
    assert 'cython' in excluded


def test_windows_sep_verification_compares_isolated_catalogs_and_rejects_changes(tmp_path, monkeypatch):
    from tools import build_sep

    calls = []
    def measure(cmd):
        calls.append(cmd)
        return b'other' if cmd[-1] == str(tmp_path) else b'original'

    monkeypatch.setattr(subprocess, 'check_output', measure)
    with pytest.raises(ValueError, match='SEP'):
        build_sep.verify(tmp_path)
    assert len(calls) == 2 and all('-I' in cmd for cmd in calls)


def test_candidate_sep_changes_only_the_packaged_copy_and_tracks_its_hash(tmp_path, monkeypatch):
    import base64
    from hashlib import sha256
    from importlib.machinery import EXTENSION_SUFFIXES

    dest = tmp_path/'runtime/_internal'
    dist = dest/'sep-1.4.1.dist-info'
    dist.mkdir(parents=True)
    module = dest/('sep'+EXTENSION_SUFFIXES[0])
    module.write_bytes(b'original')
    (dist/'RECORD').write_text('other,,\n'+module.name+',sha256=abc,8\n')
    folder = tmp_path/'licenses'
    folder.mkdir()
    (folder/'components.json').write_text('[{"name":"sep","version":"1.4.1"}]')

    def compile_sep(cmd, check):
        assert check and cmd[-2] == str(folder/'third-party-sources.zip')
        from pathlib import Path
        output = Path(cmd[-1])
        output.mkdir()
        (output/module.name).write_bytes(b'compiled')

    monkeypatch.setattr(subprocess, 'run', compile_sep)
    build_candidate.optimized_sep(tmp_path)
    assert module.read_bytes() == b'compiled'
    digest = sha256(b'compiled')
    text = base64.urlsafe_b64encode(digest.digest()).decode().rstrip('=')
    assert (dist/'RECORD').read_text() == 'other,,\n'+module.name+',sha256='+text+',8\n'
    assert json.loads((folder/'components.json').read_bytes())[0]['sha256'] == digest.hexdigest()
    assert (folder/'build_sep.py').is_file()
    assert not list(tmp_path.glob('sep-build-*'))
