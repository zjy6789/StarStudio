"""Summarize one isolated P0 panel trace. Only paired desktop samples count as visible."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

import numpy as np


def _screen(run, samples, released, frames):
    """A fixed viewport and a single, warm reduction gesture after five holds."""
    from tools.p0_visible import analyze

    events = run['events']
    data = np.array(samples, dtype=float)
    if (data.ndim != 2 or data.shape[1] != 3 or len(data) < 2 or not np.isfinite(data).all()
            or np.any(data[:, 0] > data[:, 1]) or np.any(data[1:, 0] < data[:-1, 1])):
        raise ValueError('画布采样不足或时间戳无效。')
    data[:, :2] -= run['start']
    if len(released) != 6 or any(e['stage'] == 'compare' for e in events):
        raise ValueError('需要五次标定和一次缩星拖动。')
    calibration, inputs = [], []
    for key, value in zip(released, (0, 1, 0, 1, 0)):
        if events[key]['value'] != value:
            raise ValueError('请按 0、100、0、100、0% 松手并停留。')
        calibration.append(dict(input=released[key], value=value*100))
    start = calibration[-1]['input']
    by_key = {}
    for i, event in enumerate(events):
        if event['stage'] != 'input':
            continue
        if event['name'] != 'reduction_strength' or not 0 <= event['value'] <= 1:
            raise ValueError('只支持固定视野的单独缩星强度手势。')
        if event['t'] > start:
            by_key[i] = dict(seq=len(inputs), input=event['t'], value=100*event['value'])
            inputs.append(by_key[i])
    if (len(inputs) < 2 or next(reversed(by_key)) != next(reversed(released))
            or inputs[-1]['input'] <= inputs[0]['input']
            or min(np.diff([f['input'] for f in calibration]+[inputs[0]['input']])) < 400):
        raise ValueError('标定停留时间或拖动样本不足。')
    submitted = []
    for begin, end in frames:
        if begin['input'] not in by_key:
            continue
        event = by_key[begin['input']]
        if (begin['mode'] != 'reduction' or event['value'] != 100*begin['amount']
                or submitted and event['seq'] <= submitted[-1]['seq']):
            raise ValueError('画布提交与缩星参数不匹配。')
        submitted.append(dict(**event, start=begin['t'], end=end, shown=True))
    trials = [dict(kind='panel', method='host', force=True, interval=400, frames=calibration),
              dict(kind='panel', method='host', force=True, interval=50, frames=submitted, events=inputs)]
    data = data[data[:, 1] <= run['end']]
    active = data[(data[:, 0] >= calibration[0]['input']) & (data[:, 0] <= inputs[-1]['input'])]
    if len(active) < 2 or np.max(np.diff(active[:, 0])) >= 100:
        raise ValueError('采样中断，请在固定视野重新记录。')
    result = analyze(dict(trials=trials), data)[1]
    if not result['valid']:
        raise ValueError('无法把标定后的画布变化与本次输入配对。')
    if not result['finalVisible']:
        raise ValueError('未确认最后一次输入已显示在画布。')
    n = result['transitions']
    median, tail = result['lowerAndUpperMs']
    return dict(display=dict(inputs=len(inputs), submitted=len(submitted), transitions=n, finalVisible=True,
                             sampleMs=result['sampleMs'], longestGapMs=result['longestGapMs']),
                displayLatencyMs=dict(median=median, p95=tail if n >= 20 else None),
                visibleFramesPerSecond=result['identifiedPerSecond'])


def summarize(run, samples=None):
    events = run['events']
    if run['version'] != 1 or run['truncated'] or not 0 < len(events) <= 20_000:
        raise ValueError('需要完整的 P0 面板计时文件。')
    callbacks, opened, released, quick = defaultdict(list), {}, {}, set()
    frames = []
    failed = Counter()
    previous = inputs = 0
    latest = comparison = None
    for index, event in enumerate(events):
        t, stage = event['t'], event['stage']
        if not previous <= t <= run['end']:
            raise ValueError('计时不连续，请重新记录。')
        previous = t
        if stage == 'input':
            inputs += 1
            latest, comparison = index, None
            if 'handled' in event:
                if not t <= event['handled'] <= run['end']:
                    raise ValueError('输入处理时间无效。')
                callbacks['inputHandler'].append(event['handled']-t)
        elif stage == 'pointerup':
            if latest is not None and event.get('name') == events[latest].get('name'):
                released.setdefault(latest, t)
        elif stage == 'compare':
            latest, comparison = None, event
        elif stage == 'modalEntry':
            parent = opened.get(event.get('parent'))
            if parent and parent['stage'] == 'executeAsModal':
                callbacks['modalWait'].append(t-parent['t'])
        elif stage == 'end':
            begin = opened.pop(event['id'], None)
            if not begin:
                raise ValueError('结束事件找不到对应的开始。')
            name, start = begin['stage'], begin['t']
            if not event['ok']:
                failed[name] += 1
                continue
            callbacks[name].append(t-start)
            key = begin.get('input')
            if key is not None:
                if not 0 <= key < event['id'] or events[key]['stage'] != 'input':
                    raise ValueError('输入编号无效。')
                if name == 'showStarBasis':
                    quick.add(key)
                    frames.append((begin, t))
                    callbacks['queue'].append(start-events[key]['t'])
                    callbacks['inputToQuick'].append(t-events[key]['t'])
                if key == latest and key in released and released[key] <= start:
                    if name == 'showStarRegion':
                        callbacks['releaseToRegion'].append(t-released[key])
                    if name == 'canvasStarPreview' and begin.get('effect'):
                        callbacks['releaseToFull'].append(t-released[key])
            if comparison and name == 'canvasStarPreview' and comparison['t'] <= start:
                if begin.get('effect') == (not comparison['original']):
                    callbacks['compareToCanvas'].append(t-comparison['t'])
                    comparison = None
        elif event.get('id') == index:
            opened[index] = event
        else:
            raise ValueError('事件编号无效。')
    if opened:
        raise ValueError('导出时仍有操作未结束，请等待本次画面更新后重新导出。')

    def stats(values):
        return dict(count=len(values), medianMs=float(np.median(values)), maxMs=max(values),
                    p95Ms=float(np.percentile(values, 95)) if len(values) >= 20 else None)

    screen = (_screen(run, samples, released, frames) if samples is not None
              else dict(displayLatencyMs=None, visibleFramesPerSecond=None))
    return dict(inputCount=inputs, quickInputs=len(quick), failed=dict(failed),
                callbacks={k: stats(v) for k, v in callbacks.items()}, **screen)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace', type=Path, help='StarStudio-P0-*.json exported by the diagnostic panel')
    parser.add_argument('--samples', type=Path, help='Matched P0 panel desktop samples, reduction only')
    args = parser.parse_args()
    try:
        samples = json.loads(args.samples.read_text(encoding='utf8'))['samples'] if args.samples else None
        print(json.dumps(summarize(json.loads(args.trace.read_text(encoding='utf8')), samples),
                         indent=2, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
