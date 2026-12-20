import json
from pathlib import Path
import platform
import plistlib
import shutil
import sys
from zipfile import ZipFile

import pytest

from backend.paths import rename_new
from backend.starnet_install import starnet_info
from tools.prepare_mac import APP_ID, PORT, ROOT, prepare


def test_local_mac_panel_is_private_reusable_and_distinct(tmp_path):
    root = tmp_path/"摄影师's Mac"
    shutil.copytree(ROOT/'plugin', root/'plugin', ignore=shutil.ignore_patterns('bridge.json'))
    (root/'plugin/bridge.json').write_text('unrelated', encoding='utf8')
    python = root/'.venv/bin/python'
    ccx = prepare(root, python)
    expected = f'http://127.0.0.1:{PORT}'
    with ZipFile(ccx) as archive:
        assert archive.testzip() is None
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['id'] == APP_ID and manifest['version'] == json.loads((ROOT/'plugin/manifest.json').read_bytes())['version']
        assert manifest['requiredPermissions']['launchProcess']['extensions'] == ['.app']
        script = archive.read('main.js').decode()
        assert expected in script and '127.0.0.1:8765' not in script and "types:['exe']" not in script
        config = json.loads(archive.read('bridge.json'))
        assert config['url'] == expected and len(config['token']) == 64
    contents = Path(config['launcher'])/'Contents'
    plist = plistlib.loads((contents/'Info.plist').read_bytes())
    launcher = contents/'MacOS'/plist['CFBundleExecutable']
    assert launcher.is_file() and plist['LSBackgroundOnly']
    assert plist['LSArchitecturePriority'] == [platform.machine()]
    for executable in (launcher, ccx.parent/'starstudio'):
        assert '/usr/bin/arch -'+platform.machine() in executable.read_text(encoding='utf8')
    assert config['token'] not in launcher.read_text(encoding='utf8')
    with ZipFile(prepare(root, python)) as rebuilt:
        assert json.loads(rebuilt.read('bridge.json')) == config
    assert (root/'plugin/bridge.json').read_text(encoding='utf8') == 'unrelated'
    assert json.loads((ccx.parent/'bridge.json').read_bytes()) == config
    if sys.platform == 'darwin':
        assert ccx.stat().st_mode & 0o077 == 0
        assert (ccx.parent/'bridge.json').stat().st_mode & 0o077 == 0


def test_mac_starnet_native_layout_requires_actual_terms_and_weights(tmp_path):
    engine = tmp_path/'bin/starnet2'
    engine.parent.mkdir()
    engine.write_bytes(b'fixture')
    engine.chmod(0o700)
    model = tmp_path/'lib/starnet2/StarNet2_weights.onnx'
    model.parent.mkdir(parents=True)
    model.write_bytes(b'fixture')
    assert not starnet_info(engine)['installation']['ready']
    terms = tmp_path/'share/doc/starnet2/LICENSE.txt'
    terms.parent.mkdir(parents=True)
    terms.write_bytes(b'fixture terms')
    info = starnet_info(engine)
    assert info['installation']['ready'] and info['license'] == 'fixture terms'
    assert info['installation']['modelPath'] == str(model.resolve())


@pytest.mark.skipif(sys.platform not in ('darwin', 'win32'), reason='exclusive publish platforms')
@pytest.mark.parametrize('directory', [True, False])
def test_publish_refuses_even_an_empty_competing_target(tmp_path, directory):
    first, second = tmp_path/'新结果', tmp_path/'已占用'
    if directory:
        first.mkdir()
        second.mkdir()
    else:
        first.write_bytes(b'one')
        second.write_bytes(b'two')
    with pytest.raises(FileExistsError):
        rename_new(first, second)
    assert first.exists() and second.exists()
    if not directory:
        assert second.read_bytes() == b'two'
    rename_new(first, tmp_path/'可用')
    assert not first.exists() and (tmp_path/'可用').exists()
