"""Offline star quality checks at fixed source positions. No photo or PS writes."""
import argparse
from pathlib import Path
import json

import numpy as np
import sep
from scipy.spatial import cKDTree
import tifffile

from backend.algorithms import combine
from backend.cli_files import staging, star_input
from backend.stack_quality import file_sha256
from backend.star_parameters import normalize_settings
from backend.star_processing import (encode16, joint_basis, luminance, process_stars, region_bounds,
                                     star_basis, star_basis_band)


def catalog(stars):
    """Select once, including dim sources even if a candidate suppresses them."""
    mono = np.ascontiguousarray(luminance(stars))
    objects = sep.extract(mono, .012, minarea=4)
    xy = np.column_stack((objects['x'], objects['y']))
    h, w = mono.shape
    ok = ((objects['a'] < 12) & (objects['b'] > .45) & (objects['a'] < 2*objects['b'])
          & (objects['flag'] == 0) & (xy[:, 0] > 14) & (xy[:, 0] < w-14)
          & (xy[:, 1] > 14) & (xy[:, 1] < h-14))
    isolated = cKDTree(xy).query(xy, 2)[0][:, 1] > 16
    return objects[ok], isolated[ok]


def metrics(stars, objects, isolated):
    if not len(objects):
        return {}
    x, y = objects['x'], objects['y']
    mono = np.ascontiguousarray(luminance(stars))
    r = np.full(len(objects), 6.)
    radii, flags = sep.flux_radius(mono, x, y, r, .5)
    flux, _, bad = sep.sum_circle(mono, x, y, r, bkgann=(8., 12.))
    channels = np.array([sep.sum_circle(np.ascontiguousarray(c), x, y, r, bkgann=(8., 12.))[0]
                         for c in np.moveaxis(stars, 2, 0)]).T
    rgb = np.maximum(0, channels)
    color = rgb/np.maximum(1e-10, rgb.sum(axis=1, keepdims=True))
    return dict(peak=mono[objects['ypeak'], objects['xpeak']], flux=flux, color=color, radius=radii,
                valid=isolated & (flags == 0) & (bad == 0) & (flux > 0) & np.isfinite(radii))


def summarize(objects, before, after):
    out = {}
    for name, lo, hi in [('weak', 0, .04), ('mid', .04, .4), ('bright', .4, np.inf)]:
        select = (objects['peak'] >= lo) & (objects['peak'] < hi)
        if not np.any(select):
            continue
        a, b = before['peak'][select], after['peak'][select]
        ratios = b[a > 0]/a[a > 0]
        valid = select & before['valid'] & after['valid']
        row = dict(count=len(a), peakBelowHalf=int((b < a*.5).sum()), lostPeaks=int((b <= 0).sum()),
                   medianPeakRatio=float(np.median(ratios)) if len(ratios) else None, isolatedPairs=int(valid.sum()))
        if np.any(valid):
            row.update(medianFluxRatio=float(np.median(after['flux'][valid]/before['flux'][valid])),
                       medianR50ChangePx=float(np.median(after['radius'][valid]-before['radius'][valid])),
                       medianRGBFractionChange=float(np.median(np.abs(after['color'][valid]-before['color'][valid]).max(axis=1))))
        out[name] = row
    return out


def shared_basis(stars, settings, folder):
    # The brightest halo may lie outside every crop. Fit the PS interval
    # and the stale-light guard on the same full source as the controller.
    if 'glow' not in settings or stars.shape[0]*stars.shape[1]*12 > 300*1024**2:
        raise ValueError('Use glow and a fixture within the joint endpoint budget')
    source = np.ones((*stars.shape[:2], 4), np.float32)
    np.divide(stars, 65535., out=source[..., :3])
    cache = {}
    process_stars(source, settings, folder, cache=cache)
    light = star_basis(source, settings, cache, 'glow', curved=True)
    basis = light and joint_basis(source, settings, cache, light['interval'], lambda: False)
    if not basis:
        raise ValueError('The controller would not offer a joint interval at this strength')
    return dict(basis, curve=light['curve'])


def assess(stars, sky, box, setup, strength, folder, shared=None):
    x, y, right, bottom = region_bounds(stars.shape, box, setup)
    left, top, r, b = box
    source = np.ones((bottom-y, right-x, 4), dtype=np.float32)
    source[..., :3] = stars[y:bottom, x:right].astype(np.float32)/65535
    crop = np.s_[top-y:b-y, left-x:r-x, :3]
    cache = {}
    previous, _ = process_stars(source, setup, folder, cache=cache)
    basis = shared or star_basis(source, setup, cache)
    low, high = [star_basis_band(source, cache, basis, end, slice(None))[crop].astype(np.float32)/65535
                 for end in (0, 1)]
    opacity = int(strength*255+.5)/255
    original = source[crop]
    delta = abs(strength-setup['reduction']['strength'])
    if shared:
        # Endpoints are the unlit maximum reduction and a Screen layer.
        u = setup['glow']['strength']/basis['width']
        light = int((u+basis['curve']*u*(1-u))*255+.5)/255
        fast = combine(original+(low-original)*opacity, high*light)
        gate = dict(lightOpacity=light, allowedByFullGuard=delta*u <= basis['maxDelta'])
    else:
        fast = low+(high-low)*opacity
        gate = dict(cropReuseLimit=basis['maxDelta'], allowedOnCrop=delta <= basis['maxDelta'])
    target = {**setup, 'reduction': {**setup['reduction'], 'strength': strength}}
    exact, _ = process_stars(source, target, folder)
    objects, isolated = catalog(original)
    reference = metrics(original, objects, isolated)
    formal = metrics(exact[crop], objects, isolated)
    quick = metrics(fast, objects, isolated)
    background = sky[top:b, left:r].astype(np.float32)/65535
    panels = [encode16(combine(background, s)) for s in (original, previous[crop], fast, exact[crop])]
    error = np.abs(panels[2].astype(np.int32)-panels[3])
    result = dict(box=box, detected=len(objects), isolated=int(isolated.sum()), target=target,
                  opacity=opacity, **gate,
                  exactVsInput=summarize(objects, reference, formal),
                  fastVsExact=summarize(objects, formal, quick),
                  compositeDifference16=dict(max=int(error.max()), mean=float(error.mean()),
                                             p999=float(np.percentile(error, 99.9)),
                                             over257=int(np.count_nonzero(error > 257)), channels=error.size))
    return np.concatenate(panels, axis=1), result


def measure(folder, output, boxes, start=.35, end=.70, glow=1., radius=12, *, joint=False):
    settings = normalize_settings(dict(reduction=dict(enabled=True, strength=start),
                                       glow=dict(enabled=glow > 0, strength=glow, radius=radius)))
    if not 0 <= end <= 1 or not 0 <= glow <= 5 or not 1 <= len(boxes) <= 12:
        raise ValueError('Invalid sweep')
    stars_file, sky_file = folder/'stars.tif', folder/'StarStudio-P0-sky.tif'
    with star_input(stars_file) as (stars, icc, _), star_input(sky_file) as (sky, other, _), staging(output) as out:
        if sky.shape != stars.shape or icc != other:
            raise ValueError('Incompatible fixture')
        report = dict(inputSha256=file_sha256(stars_file), skySha256=file_sha256(sky_file),
                      coreSha256=file_sha256(Path(__file__).resolve().parents[1]/'backend/star_processing.py'),
                      start=settings, columns=['source', 'previous', 'fastModel', 'exact'], rows=[])
        shared = shared_basis(stars, settings, out) if joint else None
        if shared:
            report['joint'] = shared
        for i, (l, t, w, h) in enumerate(boxes):
            if not (32 <= w <= 1536 and 32 <= h <= 1536):
                raise ValueError('Use 32..1536 pixel crops')
            data, row = assess(stars, sky, (l, t, l+w, t+h), settings, end, out, shared)
            row['file'] = f'view-{i+1:02}.tif'
            tifffile.imwrite(out/row['file'], data, photometric='rgb', metadata=None, iccprofile=icc)
            report['rows'].append(row)
        (out/'quality.json').write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf8')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fixture', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--crop', type=int, nargs=4, action='append', metavar=('X', 'Y', 'W', 'H'), required=True)
    parser.add_argument('--start', type=float, default=.35)
    parser.add_argument('--end', type=float, default=.70)
    parser.add_argument('--glow', type=float, default=1.)
    parser.add_argument('--radius', type=float, default=12)
    parser.add_argument('--joint', action='store_true', help='Fit the three-layer preview on the full fixture')
    args = parser.parse_args()
    for view in measure(args.fixture, args.output, args.crop, args.start, args.end, args.glow, args.radius,
                        joint=args.joint)['rows']:
        print(view['file'], view['detected'], view['isolated'], view['compositeDifference16'])
