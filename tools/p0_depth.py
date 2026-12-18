"""Compare the actual Photoshop composites of two throwaway depth probes."""
import argparse
import json
from pathlib import Path

import numpy as np
import tifffile

from backend.cli_files import staging, star_input
from backend.star_processing import luminance
from tools.p0_quality import catalog, metrics, summarize


def read_probe(path, depth):
    r = json.loads(path.read_text(encoding='utf8'))
    if (not r.get('ok') or r.get('remaining') != 0 or r.get('depthProbe') != depth
            or any(d['count'] for d in r['restoredDifferences'])):
        raise ValueError('Expected a closed, restored depth probe')
    x, y, right, bottom = (r['box'][k] for k in ('left', 'top', 'right', 'bottom'))
    shape = (bottom-y, right-x, 3)

    def band(name):
        file = path.parent/f"depth-{int(r['started'])}-{name}.u16"
        if file.stat().st_size != 2*np.prod(shape):
            raise ValueError('Invalid probe size')
        return np.memmap(file, dtype='<u2', mode='r', shape=shape)
    return r, np.s_[y:bottom, x:right], band


def compare(reference, candidate, output):
    ref, crop, read16 = read_probe(reference, 16)
    new, _, read8 = read_probe(candidate, 8)
    if reference.parent != candidate.parent or any(ref[k] != new[k] for k in ('width', 'height', 'profile', 'box')):
        raise ValueError('Use the same fixture, profile and test region')
    sky16 = read16('sky').astype(np.float32)
    sky8 = read8('sky').astype(np.float32)
    report = dict(runs=[ref['started'], new['started']], box=ref['box'], profile=ref['profile'],
                  columns=['16-bit', '8-bit', 'absolute composite error x32'], rows=[])
    with star_input(reference.parent/'stars.tif') as (stars, icc, _), staging(output) as out:
        if stars.shape[:2] != (ref['height'], ref['width']):
            raise ValueError('Invalid star map')
        objects, isolated = catalog(stars[crop].astype(np.float32)/65535)
        peaks = (objects['ypeak'], objects['xpeak'])
        weak = objects['peak'] < .04
        report.update(stars=len(objects), weak=int(weak.sum()))
        for amount in (0, 50, 100):
            baseline, fast = read16(amount), read8(amount)
            diff = np.abs(fast.astype(np.float32)-baseline)
            # Subtract each rendered background to isolate the contribution
            # of the stars, including the actual Screen blending in Photoshop.
            a = (baseline-sky16)/65535
            b = (fast-sky8)/65535
            peak = luminance(a)[peaks]
            valid = weak & (peak > 0)
            signed = luminance(b-a)[peaks][valid]/peak[valid]
            row = dict(strength=amount, max=int(diff.max()), mean=float(diff.mean()),
                       over257=int(np.sum(diff > 257)), channels=diff.size, weakWithSignal=len(signed),
                       weakOver10=int(np.sum(abs(signed) > .10)), weakOver20=int(np.sum(abs(signed) > .20)),
                       weakP95=float(np.percentile(abs(signed), 95)) if len(signed) else None,
                       fixed=summarize(objects, metrics(a, objects, isolated), metrics(b, objects, isolated)))
            report['rows'].append(row)
            if amount == 50:
                h, w = diff.shape[:2]
                y, x = max(0, h//2-384), max(0, w//2-384)
                box = np.s_[y:y+768, x:x+768]
                view = np.concatenate([baseline[box], fast[box], (32*diff[box]).clip(0, 65535).astype('<u2')], axis=1)
                tifffile.imwrite(out/'preview.tif', view, photometric='rgb', metadata=None, iccprofile=icc)
        (out/'depth.json').write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf8')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    for row in compare(args.reference, args.candidate, args.output)['rows']:
        print({k: v for k, v in row.items() if k != 'fixed'})
