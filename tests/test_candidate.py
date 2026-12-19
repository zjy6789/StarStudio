import json
import zipfile

import pytest

from tools import candidate_entry
from tools import build_candidate
from tools.build_candidate import panel
from tools.candidate_entry import CCX, PANEL_ID, URL, prepare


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
