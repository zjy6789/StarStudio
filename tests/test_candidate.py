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
