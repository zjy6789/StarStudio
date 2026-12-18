import json
from pathlib import Path
import shutil
import subprocess
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from tools.p0_session import ROOT, panel, session


def request(config, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    with urlopen(Request(config['url']+path, headers={'X-Star-Token': config['token']}, data=data), timeout=3) as r:
        return json.load(r)


def test_session_isolates_manifests_pixels_credentials_and_routes(tmp_path):
    production = json.loads((ROOT/'plugin/manifest.json').read_text(encoding='utf8'))
    with session(tmp_path) as path, session(tmp_path) as other:
        config, second = [json.loads(p.with_name('bridge.json').read_text()) for p in (path, other)]
        a, b = [json.loads(p.read_text()) for p in (path, other)]
        assert len({a['id'], b['id'], production['id']}) == 3
        assert a['entrypoints'][0]['id'] != production['entrypoints'][0]['id']
        assert a['requiredPermissions'] == dict(network=dict(domains=[config['url']]), localFileSystem='request')
        assert set(config) == {'token', 'url'}
        assert config['token'] != second['token'] and config['url'] != second['url']
        assert config['url'].startswith('http://127.0.0.1:') and not config['url'].endswith(':8765')
        assert request(config, '/health')['session'] != request(second, '/health')['session']
        with pytest.raises(HTTPError) as error:
            request(dict(config, token=second['token']), '/health')
        assert error.value.code == 403
        for route, body, status in [('/starnet-discover', {}, 405),
                                    ('/jobs', dict(op='stack'), 400),
                                    ('/jobs', dict(op='processStars', settings={'coma': {'enabled': True}}), 400)]:
            with pytest.raises(HTTPError) as error:
                request(config, route, body)
            assert error.value.code == status
        assert request(config, '/images', dict(width=24, height=32, components=4, upload16=True))['upload16']
        assert len(list(path.parent.parent.rglob('*.npy'))) == 1
        assert not list(other.parent.parent.rglob('*.npy'))
        script = path.with_name('main.js').read_text(encoding='utf8')
        assert 'shell.openPath' not in script and 'await restoreModelSettings()' not in script
        assert '127.0.0.1:8765' not in script and config['url'] in script
        assert "doc.title.startsWith('StarStudio-P0-')" in script
        assert "showPage('process')" in script and 'probe.watch(host,api)' in script
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(not shutil.which('node'), reason='UXP source checks require Node.js')
def test_generated_panel_starts_with_only_its_own_development_server(tmp_path):
    with session(tmp_path) as path:
        subprocess.run(['node', str(Path(__file__).with_name('p0_bootstrap.js').resolve()), str(path.parent)],
                       check=True, timeout=15)
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(not shutil.which('node'), reason='UXP source checks require Node.js')
def test_probe_measures_host_callbacks_without_recording_content_or_protocol_secrets(tmp_path):
    with pytest.raises(ValueError):
        panel(tmp_path/'daily', 8765, 'invalid')
    assert not (tmp_path/'daily').exists()
    folder = tmp_path/'new'
    panel(folder, 53212, 'not-a-real-token')
    with pytest.raises(FileExistsError):
        panel(folder, 53213, 'second')
    for name in ['main.js', 'star-processing.js', 'p0_probe.js', 'host.js']:
        subprocess.run(['node', '--check', name], cwd=folder, check=True, timeout=15)
    run = subprocess.run(['node', str(Path(__file__).with_name('p0_probe.js').resolve()), str(folder)],
                         capture_output=True, check=True, text=True, timeout=15)
    assert 'sensitive' not in run.stdout
    data = json.loads(run.stdout)
    assert not data['truncated']
    events = data['events']
    assert [e['stage'] for e in events] == ['input', 'showStarBasis', 'end', 'pointerup',
                                             'http', 'end', 'http', 'end', 'compare',
                                             'executeAsModal', 'modalEntry', 'getPixels', 'end', 'putPixels',
                                             'end', 'redrawDocument', 'end', 'end']
    assert events[0]['name'] == 'reduction_strength' and events[0]['value'] == .58
    assert events[1]['amount'] == .58 and events[1]['id'] == events[2]['id'] and events[2]['ok']
    assert events[4]['route'] == 'images' and events[4]['method'] == 'POST' and not events[5]['ok']
    assert events[6]['route'] == 'region' and events[7]['ok'] and events[8]['original']
