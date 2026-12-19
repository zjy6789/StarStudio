import json
import zipfile

import pytest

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
        assert "info.version!=='"+version+"'" in js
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
