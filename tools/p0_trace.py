"""Summarize one isolated P0 panel trace. No screen timings are inferred."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

import numpy as np


def summarize(run):
    events = run['events']
    if run['version'] != 1 or run['truncated'] or not 0 < len(events) <= 20_000:
        raise ValueError('需要完整的 P0 面板计时文件。')
    callbacks, opened, released, quick = defaultdict(list), {}, {}, set()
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

    return dict(inputCount=inputs, quickInputs=len(quick), failed=dict(failed),
                callbacks={k: stats(v) for k, v in callbacks.items()},
                displayLatencyMs=None, visibleFramesPerSecond=None)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace', type=Path, help='StarStudio-P0-*.json exported by the diagnostic panel')
    args = parser.parse_args()
    try:
        print(json.dumps(summarize(json.loads(args.trace.read_text(encoding='utf8'))), indent=2, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
