"""Measure PS canvas changes on Windows, never store screen pixels.

Use the folder containing the generated measure.psjs for script tests, or
--panel-at X Y on the named foreground test preview for one reduction drag.
"""
import argparse
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import time

import numpy as np


class RegionMeter:
    """Read just a narrow star field, never copy an entire desktop."""
    width, height = 470, 192

    def __init__(self, user):
        self.user = user
        gdi = self.gdi = ctypes.windll.gdi32
        for fn in (user.GetDC, gdi.CreateCompatibleDC, gdi.CreateCompatibleBitmap, gdi.SelectObject):
            fn.restype = wintypes.HANDLE
        self.src = wintypes.HDC(user.GetDC(None))
        self.dst = wintypes.HDC(gdi.CreateCompatibleDC(self.src))
        self.bitmap = wintypes.HBITMAP(gdi.CreateCompatibleBitmap(self.src, self.width, self.height))
        self.previous = wintypes.HANDLE(gdi.SelectObject(self.dst, self.bitmap))
        self.buffer = np.empty((self.height, self.width, 4), dtype=np.uint8)
        self.info = (ctypes.c_uint32*10)(40, self.width, self.height, 1+32*65536)

    def read(self, x, y):
        gdi = self.gdi
        t0 = time.time_ns()
        if not gdi.BitBlt(self.dst, 0, 0, self.width, self.height, self.src, x, y, 0x00CC0020):
            raise RuntimeError('No display capture')
        gdi.SelectObject(self.dst, self.previous)
        count = gdi.GetDIBits(self.dst, self.bitmap, 0, self.height,
                              ctypes.c_void_p(self.buffer.ctypes.data), self.info, 0)
        gdi.SelectObject(self.dst, self.bitmap)
        t1 = time.time_ns()
        if count != self.height:
            raise RuntimeError('Incomplete sample')
        return [t0/1e6, t1/1e6, float(self.buffer[..., :3].mean())]

    def close(self):
        self.gdi.SelectObject(self.dst, self.previous)
        self.gdi.DeleteObject(self.bitmap)
        self.gdi.DeleteDC(self.dst)
        self.user.ReleaseDC(None, self.src)


def visible_trial(user, pid, title, hwnd=None):
    if hwnd is None:
        hwnd = user.GetForegroundWindow()
    owner = ctypes.c_ulong()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    if owner.value != pid:
        return False
    name = ctypes.create_unicode_buffer(512)
    user.GetWindowTextW(hwnd, name, len(name))
    return name.value.startswith(title+' @')


def panel_samples(user, pid, meter, center):
    """Opt-in, 45 s maximum. Keep scalar samples only on the named test tab."""
    expected = '星点加工预览 · StarStudio-P0-sky.tif'
    x, y = center[0]-meter.width//2, center[1]-meter.height//2
    rect = wintypes.RECT()

    def visible():
        hwnd = user.GetForegroundWindow()
        return (visible_trial(user, pid, expected, hwnd)
                and user.GetWindowRect(hwnd, ctypes.byref(rect))
                and rect.left <= x and rect.top <= y
                and x+meter.width <= rect.right and y+meter.height <= rect.bottom)

    samples = []
    until = time.monotonic()+45
    while time.monotonic() < until:
        if not visible():
            if samples:
                break
            time.sleep(.02)
            continue
        row = meter.read(x, y)
        if visible():
            samples.append(row)
        time.sleep(.001)
    if not samples:
        raise ValueError('未采到前台 StarStudio-P0-sky.tif 测试预览。')
    return samples


def sample(path, user, pid, meter):
    last = 0
    title = rect = None
    samples = []
    last_time = time.monotonic()
    while time.monotonic()-last_time < 45:
        updated = path.stat().st_mtime_ns
        if updated != last:
            try:
                state = json.loads(path.read_text(encoding='utf8'))
            except (PermissionError, json.JSONDecodeError):
                time.sleep(.01)
                continue
            if 'ended' in state:
                break
            last = updated
            last_time = time.monotonic()
            view = state.get('view')
            title = state.get('activeTitle')
            rect = None
            if view and title in ('StarStudio-P0-sky.tif', 'StarStudio-P0-duplicate') and state['step'].split('-')[0] in ('current', 'duplicate'):
                cx = int((view['left']+view['right'])/2)
                cy = int((view['top']+view['bottom'])/2)
                if view['right']-view['left'] >= 800 and view['bottom']-view['top'] >= 600:
                    rect = (cx-235, cy-256)
        if not rect or not visible_trial(user, pid, title):
            time.sleep(.015)
            continue
        row = meter.read(*rect)
        if visible_trial(user, pid, title):
            # The scalar measures the mean light from many stars. Reject runs
            # without a matching two-state calibration; never save the crop.
            samples.append(row)
        time.sleep(.001)
    return samples


def analyze(report, samples, *, traces=None):
    data = np.array(samples).reshape(-1, 3)
    refs = {}
    results = []
    for trial in report['trials']:
        kind = trial['kind']
        frames = trial['frames']
        events = trial.get('events', frames)
        if 'events' in trial:
            frames = [f for f in frames if f['shown']]
        if not frames:
            results.append(dict(kind=kind, valid=False, requests=len(events)))
            continue
        ts = np.array([f['input'] for f in frames])
        v = np.array([f['value'] for f in frames])
        until = max(ts[-1]+trial['interval'], frames[-1].get('end', ts[-1])+220)
        rows = data[(data[:, 0] >= ts[0]) & (data[:, 0] < until)]
        result = {k: trial[k] for k in ('kind', 'method', 'force', 'interval')}
        result.update(samples=len(rows), requests=len(events), elapsedMs=int(events[-1]['input']-events[0]['input']))
        start = events[0]['input']
        if 'events' in trial and 'planned' in events[0]:
            def stats(delay):
                return np.percentile(delay, [50, 95, 100]).tolist()
            result.update(submitted=len(frames), jobs=trial['jobs'],
                          dispatchMs=stats([e['input']-e['planned'] for e in events]),
                          handlerMs=stats([e['handled']-e['input'] for e in events]),
                          queueMs=stats([f['start']-f['input'] for f in frames]),
                          hostMs=stats([f['end']-f['start'] for f in frames]))
        results.append(result)
        if trial['interval'] > 200:
            levels = []
            refs.pop(kind, None)
            for i, t in enumerate(ts):
                # At high zoom a redraw can take over 250 ms. Use only the
                # settled end of each hold, never the following request.
                end = t+trial['interval']
                if i+1 < len(ts):
                    end = min(end, ts[i+1])
                first = max(t+.65*(end-t), frames[i].get('end', t))
                m = rows[(rows[:, 0] >= first) & (rows[:, 1] < end-15), 2]
                if len(m) < 4:
                    break
                levels.append(float(np.median(m)))
            if len(levels) == len(v) and 0 in v and 100 in v:
                vals = np.asarray(levels)
                zero, full = vals[v==0], vals[v==100]
                span = zero.mean()-full.mean()
                if span > .03 and max(np.ptp(zero), np.ptp(full)) < span*(.01 if kind == 'panel' else .04):
                    refs[kind] = (zero.mean(), span)
            result['calibration'] = levels
            continue
        if kind not in refs or len(rows) < 2 or not len(frames):
            result['valid'] = False
            continue
        zero, span = refs[kind]
        measured = (zero-rows[:, 2])*100/span
        # Real 1% input ticks can be too close to distinguish. The panel
        # protocol checks repeatability to 1% and needs disjoint matches.
        tolerance = 1.25 if kind == 'panel' else 4.5
        latency = []
        changes_at = []
        for i in range(1, len(v)):
            # A redraw may take longer than the requested cadence. Associate
            # one unique change with an actual request, never a later cycle.
            if abs(v[i]-v[i-1]) < 2*tolerance:
                continue
            before = np.abs(measured-v[i-1]) < tolerance
            match = np.abs(measured-v[i]) < tolerance
            deadline = frames[i+1].get('start', ts[i+1]) if i+1 < len(ts) else frames[i].get('end', ts[i])+trial['interval']
            changes = np.where(before[:-1] & match[1:] & (rows[1:, 1]>=frames[i].get('start', ts[i]))
                               & (rows[1:, 0]<deadline))[0]
            if changes.size:
                a = rows[changes[0]]
                b = rows[changes[0]+1]
                if b[1]-a[0] <= 45:
                    latency.append([max(0., a[0]-ts[i]), b[1]-ts[i]])
                    changes_at.append(b[1])
        valid = bool(len(latency) and ts[-1]>ts[0] and rows[0, 0] < ts[0]+100 and rows[-1, 1] >= ts[-1] and
                     np.max(np.diff(rows[:, 0])) < 100 and
                     np.min(measured) > -7 and np.max(measured) < 107)
        result.update(valid=valid, transitions=len(latency),
                      sampleMs=np.percentile(np.diff(rows[:, 0]), [50, 95]).tolist())
        if 'events' in trial:
            final = rows[(rows[:, 0] > frames[-1]['end']+40), 2]
            result['finalVisible'] = bool(frames[-1]['seq'] == events[-1]['seq'] and len(final) >= 3 and
                                          np.max(abs((zero-final[-3:])*100/span-v[-1])) < tolerance)
            if valid:
                result['longestGapMs'] = float(np.diff([start, *changes_at, max(changes_at[-1], ts[-1])]).max())
        if valid:
            result.update(lowerAndUpperMs=np.percentile(latency, [50, 95], axis=0).tolist(),
                          identifiedPerSecond=1000*len(latency)/result['elapsedMs'])
            if traces is not None:
                traces.append(dict(metrics=result, requests=[[e['input']-start, e['value']] for e in events],
                                   display=np.column_stack((rows[:, 1]-start, measured)).round(2).tolist()))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('pid', type=int)
    parser.add_argument('--panel-at', nargs=2, type=int, metavar=('X', 'Y'),
                        help='Sample this screen point inside the disposable PS preview, not a script')
    args = parser.parse_args()
    user = ctypes.windll.user32
    user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    if args.panel_at:
        path = args.folder/f'panel-{time.time_ns()//1_000_000}.visible.json'
        meter = RegionMeter(user)
        try:
            samples = panel_samples(user, args.pid, meter, args.panel_at)
        finally:
            meter.close()
        with path.open('x', encoding='utf8') as out:
            json.dump(dict(samples=samples), out)
        print(path)
        return
    existing = set(args.folder.glob('native-*.json'))
    deadline = time.monotonic()+60
    print('Waiting for a new P0 run.', flush=True)
    while time.monotonic() < deadline:
        paths = {p for p in args.folder.glob('native-*.json') if p.stem[7:].isdigit()}-existing
        if paths:
            path, = paths
            meter = RegionMeter(user)
            try:
                samples = sample(path, user, args.pid, meter)
            finally:
                meter.close()
            report = json.loads(path.read_text(encoding='utf8'))
            if not report.get('ok'):
                raise RuntimeError(report.get('error', 'Incomplete PS run'))
            result = analyze(report, samples)
            with path.with_suffix('.visible.json').open('x', encoding='utf8') as out:
                json.dump(dict(samples=samples, analysis=result), out)
            print(json.dumps(result))
            return
        time.sleep(.05)
    raise TimeoutError('No new P0 run')


if __name__ == '__main__':
    main()
