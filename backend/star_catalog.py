"""A reusable, pre-reduction SEP catalog for artistic bloom on separated stars."""
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import sep


def _extract(mono, threshold, check, size=512):
    """Label tile interiors only. Match deblended objects by their global peak."""
    h, w = mono.shape
    labels = np.zeros((h, w), 'i4')
    parts, keys = [], []
    pad = 48
    for y in range(0, h, size):
        for x in range(0, w, size):
            check()
            top, left = max(0, y-pad), max(0, x-pad)
            area = np.s_[top:y+size+pad, left:x+size+pad]
            field = np.ascontiguousarray(mono[area])
            if field.max() <= threshold:
                continue
            objects, local = sep.extract(field, threshold, minarea=4, segmentation_map=True)
            if not len(objects):
                continue
            objects['xpeak'] += left
            objects['ypeak'] += top
            xx, yy = objects['xpeak'], objects['ypeak']
            peaks = (yy*w+xx+1).astype('i4')
            take = (xx >= x) & (xx < x+size) & (yy >= y) & (yy < y+size)
            parts.append(objects[take])
            keys.append(peaks[take])
            # Never add the same pixel twice or drop it at a deblending seam.
            interior = local[y-top:y-top+size, x-left:x-left+size]
            labels[y:y+size, x:x+size] = np.r_[np.int32(0), peaks][interior]
    if not parts:
        return [], labels
    ids = np.concatenate(keys)
    order = np.argsort(ids)
    sorted_ids = np.r_[ids[order], np.int32(h*w+1)]
    for y in range(0, h, size):
        check()
        area = labels[y:y+size]
        pos = np.nonzero(area)
        value = area[pos]
        at = np.searchsorted(sorted_ids, value)
        area[pos] = np.where(sorted_ids[at] == value, at+1, 0)
    return np.concatenate(parts)[order], labels


def detect(image, channels, check):
    # Work on visible, positive signal. Never subtract the sky from the photo.
    h, w = image.shape[:2]
    mono = np.empty((h, w), 'f4')
    luma = np.array([.2126, .7152, .0722], 'f4')
    step = max(1, 262144//w)
    for y in range(0, h, step):
        check()
        part = image[y:y+step]
        area = mono[y:y+step]
        area[:] = part[..., 0] if channels == 1 else part[..., :3] @ luma
        if part.shape[2] > channels:
            area *= part[..., channels]
    if not mono.max():
        return None
    background = sep.Background(mono)
    background.subfrom(mono)
    # SEP reports unit RMS on a perfectly black background. Estimate the
    # noise from the lower half of the residuals, excluding stellar peaks.
    sample = mono[::4, ::4]
    low, median = np.quantile(sample, [.16, .5])
    threshold = max(float(mono.max())*.012, 4*float(median-low), 1e-6)
    check()
    # SEP 1.4.1 on MSVC uses the per-thread CRT rand() when deblending.
    # A fresh worker gives both CLI and bridge the same initial sequence.
    with ThreadPoolExecutor(1) as worker:
        objects, labels = worker.submit(_extract, mono, threshold, check).result()
    check()
    count = len(objects)
    if not count:
        return None
    peak = objects['peak']
    # Flux separates clipped stars with equal peaks. Moderately elongated
    # stars survive, but streaks and diffuse patches rank below compact stars.
    shape = np.minimum(1., 2.5*objects['b']/np.maximum(objects['a'], .1))
    keep = (peak > 0) & (objects['flux'] > 0) & (objects['a'] < 32) & (shape > .3) & (objects['flag'] < 8)
    if not keep.any():
        return None
    scores = np.sqrt(peak[keep]*objects['flux'][keep])*shape[keep]
    fraction = np.ones(count, 'f4')
    fraction[keep] = 1-np.searchsorted(np.sort(scores), scores, side='right')/len(scores)
    # Store sparse source pixels and star IDs, discard both full-size maps.
    colors = np.zeros((count, channels), np.float64)
    support = np.zeros(count, np.int32)
    blocks = {}
    for y in range(0, h, step):
        check()
        ids = labels[y:y+step].ravel()
        pos = np.flatnonzero(ids).astype(np.int32)
        group = ids[pos]-1
        light = mono[y:y+step].ravel()[pos]
        good = keep[group] & (light > np.maximum(.06*peak[group], .5*threshold))
        pos, group, light = pos[good], group[good], light[good]
        blocks[y] = (pos, group, light)
        if channels == 3 and len(pos):
            values = image[y:y+step].reshape(-1, image.shape[2])[pos, :3]
            # Sample unsaturated shoulders in the same deblended object.
            clean = (values.max(axis=1) < .985) & (light >= .14*peak[group])
            weights = light[clean]/np.maximum(values[clean] @ luma, 1e-8)
            np.add.at(colors, group[clean], values[clean]*weights[:, None])
            np.add.at(support, group[clean], 1)
    colors[support < 3] = 1
    if channels == 3:
        colors /= np.maximum(colors @ luma, 1e-8)[:, None]
    return dict(fraction=fraction, colors=colors.astype('f4'), blocks=blocks, count=len(scores))


def illuminate(catalog, selection, color, check):
    # A cubic control gives more travel to the most prominent 1% of stars.
    # Smooth the cut in slider space and always keep the brightest group.
    fraction = catalog['fraction']
    t = np.clip((1-np.cbrt(fraction)-selection)/.09+.5, 0, 1)
    t[fraction == 0] = 1
    t[fraction == 1] = 0
    weight = t*t*(3-2*t)
    chroma = catalog['colors']-1
    # Shorten the chroma vector at the gamut boundary, preserving luma.
    gain = np.minimum(color, 1/np.maximum(-chroma.min(axis=1), 1e-6))
    tint = np.maximum(0, 1+chroma*gain[:, None])*weight[:, None]
    blocks = {}
    for y, (pos, group, light) in catalog['blocks'].items():
        check()
        active = weight[group] > 0
        blocks[y] = (pos[active], light[active, None]*tint[group[active]])
    return blocks, int(np.count_nonzero(weight >= .5))
