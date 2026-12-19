import json
from pathlib import Path
import shutil
import subprocess
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from tools.p0_session import ROOT, panel, session
from tools.p0_trace import summarize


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
    controller = (folder/'star-processing.js').read_text(encoding='utf8')
    assert 'parameterChanged(true);probe.handled(event);' in controller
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
    assert events[1]['input'] == 0 and events[0]['handled'] >= events[0]['t']
    report = summarize(data)
    assert report['inputCount'] == report['callbacks']['inputToQuick']['count'] == 1
    assert report['callbacks']['modalWait']['count'] == 1 and report['failed'] == {'http': 1}
    assert report['displayLatencyMs'] is None and report['visibleFramesPerSecond'] is None


def test_panel_trace_separates_callbacks_from_screen_and_rejects_unfinished_runs():
    data = dict(version=1, start=100000, end=700, truncated=False, events=[
        dict(t=5, stage='input', handled=7),
        dict(t=10, stage='input', name='glow_strength', handled=10),
        dict(t=13, stage='showStarBasis', id=2, input=1),
        dict(t=14, stage='executeAsModal', id=3),
        dict(t=19, stage='modalEntry', parent=3),
        dict(t=25, stage='redrawDocument', id=5),
        dict(t=50, stage='pointerup', name='glow_strength'),
        dict(t=56, stage='end', id=5, ok=True),
        dict(t=58, stage='end', id=3, ok=True),
        dict(t=60, stage='end', id=2, ok=True),
        dict(t=70, stage='showStarRegion', input=1, id=10),
        dict(t=130, stage='end', id=10, ok=True),
        dict(t=160, stage='canvasStarPreview', input=1, effect=True, id=12),
        dict(t=645, stage='end', id=12, ok=True),
        dict(t=646, stage='compare', original=True),
        dict(t=648, stage='canvasStarPreview', effect=False, id=15),
        dict(t=658, stage='end', id=15, ok=True),
    ])
    report = summarize(data)
    assert report['inputCount'] == 2 and report['quickInputs'] == 1
    for name, delay in dict(inputHandler=2, inputToQuick=50, queue=3, modalWait=5, redrawDocument=31,
                            releaseToRegion=80, releaseToFull=595, compareToCanvas=12).items():
        assert report['callbacks'][name]['maxMs'] == delay
    assert report['displayLatencyMs'] is None and report['visibleFramesPerSecond'] is None
    events = data['events']
    other = [*events[:6], dict(events[6], name='reduction_strength'), *events[7:]]
    callbacks = summarize(dict(data, events=other))['callbacks']
    assert not {'releaseToRegion', 'releaseToFull'}.intersection(callbacks)
    for bad in (dict(truncated=True), dict(end=100), dict(events=events[:-1]),
                dict(events=[*events, events[-1]]), dict(events=[*events, dict(t=1, stage='pointerup')])):
        with pytest.raises(ValueError):
            summarize({**data, **bad})


def test_visual_panel_measurement_needs_calibration_and_actual_pixels():
    origin = 1800000000000
    events, samples = [], []
    last = .35
    def change(t, value, hold, release=True):
        nonlocal last
        i = len(events)
        events.append(dict(stage='input', t=t, name='reduction_strength', value=value))
        events.append(dict(stage='showStarBasis', id=i+1, t=t+2, mode='reduction', amount=value, input=i))
        events.append(dict(stage='end', t=t+15, id=i+1, ok=True))
        if release:
            events.append(dict(stage='pointerup', name='reduction_strength', value=value, t=t+30))
        for delay in range(0, hold, 5):
            time = origin+t+delay
            samples.append([time, time+1, 100-(value if delay>=35 else last)])
        last = value

    for i, value in enumerate([0, 1, 0, 1, 0]):
        change(500*i, value, 500)
    for i, value in enumerate([.1, .4, .43, .47, .42, .37, .34, .31]):
        if i == 1:
            events.append(dict(stage='input', t=2550, name='reduction_strength', value=.25))
        change(2500+100*i, value, 100 if i<7 else 350, release=i==7)
    trace = dict(version=1, start=origin, end=3550, truncated=False, events=events)
    summary = summarize(trace, samples)
    assert summary['callbacks']['inputToQuick']['medianMs'] == 15
    assert summary['displayLatencyMs'] == dict(median=[30, 36], p95=None)
    assert summary['display']['inputs'] == 9 and summary['display']['submitted'] == 8
    assert summary['display']['transitions'] == 7 and summary['display']['finalVisible']
    assert summary['visibleFramesPerSecond'] == 10
    for bad in [[], samples[500:], samples[:-100], samples[:200]+samples[300:],
                list(reversed(samples)), [[a,b,100] for a,b,_ in samples],
                [[a,b,110 if a==origin+2900 else value] for a,b,value in samples]]:
        with pytest.raises(ValueError):
            summarize(trace, bad)
    with pytest.raises(ValueError):
        summarize(dict(trace, start=origin-10000), samples)
    events[0]['name'] = 'glow_strength'
    with pytest.raises(ValueError):
        summarize(trace, samples)


def test_panel_sampling_stays_in_one_foreground_test_window(monkeypatch):
    from tools import p0_visible

    class Window:
        title, pid = '星点加工预览 · StarStudio-P0-sky.tif @ 100%', 22

        def GetForegroundWindow(self):
            return 42

        def GetWindowTextW(self, hwnd, name, length):
            name.value = self.title

        def GetWindowThreadProcessId(self, hwnd, owner):
            owner._obj.value = self.pid

        def GetWindowRect(self, hwnd, rect):
            rect._obj.right, rect._obj.bottom = 1400, 820
            return True

    class Meter:
        width, height = 470, 192
        calls = 0

        def read(self, x, y):
            assert (x, y) == (465, 304)
            self.calls += 1
            if self.calls == 2:
                user.title = 'changed @ 100%'
            return [self.calls, self.calls, 100.]

    user, meter = Window(), Meter()
    monkeypatch.setattr(p0_visible.time, 'sleep', lambda _: None)
    monkeypatch.setattr(p0_visible.time, 'monotonic', iter(range(500)).__next__)
    for pid, center in [(21, (700, 400)), (22, (0, 0))]:
        with pytest.raises(ValueError):
            p0_visible.panel_samples(user, pid, meter, center)
        assert not meter.calls
    assert p0_visible.panel_samples(user, 22, meter, (700, 400)) == [[1, 1, 100.]]
    with pytest.raises(ValueError):
        p0_visible.panel_samples(user, 22, meter, (700, 400))
    assert meter.calls == 2
