"""Turn valid P0 desktop samples into one self-contained timing chart. No screen images."""
import argparse
import json
from pathlib import Path

from tools.p0_visible import analyze


def recording(path):
    report = json.loads(path.read_text(encoding='utf8'))
    if not report.get('ok') or report.get('remaining') != 0:
        raise ValueError('Only completed, closed P0 runs can be replayed')
    samples = json.loads(path.with_suffix('.visible.json').read_text(encoding='utf8'))['samples']
    traces = []
    analyze(report, samples, traces=traces)
    if len(traces) != 1 or traces[0]['metrics']['method'] != 'host':
        raise ValueError('Expected one calibrated run of the native host')
    trace = traces[0]
    trace.update(zoom=float(report['zoom']), width=int(report['width']), height=int(report['height']),
                 id=int(report['started']), depth=int(report.get('depthProbe', 16)))
    return trace


def generate(paths, out):
    traces = [recording(path) for path in paths]
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf8')
    data = json.dumps(traces, separators=(',', ':'), allow_nan=False).replace('<', r'\u003c')
    with out.open('x', encoding='utf8') as stream:
        stream.write(template.replace('/* TRACES */[]', data))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path, nargs='+', help='native-*.json with a matching .visible.json')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        generate(args.runs, args.output)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
