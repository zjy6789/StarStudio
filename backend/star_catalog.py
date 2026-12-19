"""A reusable, pre-reduction SEP catalog for artistic bloom on separated stars."""
from collections import deque
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
import multiprocessing
import os
from pathlib import Path
import sys

import numpy as np
import sep


def _worker_count(pixels, sample, threshold):
    # Windows spawn imports the caller's main file. Never re-run an arbitrary
    # script when Star Studio is used as a library.
    if (sys.platform != 'win32' or pixels < 8_000_000 or (os.cpu_count() or 1) < 6
            or multiprocessing.current_process().daemon or np.mean(sample > threshold) < .04):
        return 1
    if getattr(sys, 'frozen', False):
        return 4 if Path(sys.executable).name.lower() == 'starstudiobridge.exe' else 1
    entry = getattr(sys.modules['__main__'], '__file__', None)
    root = Path(__file__).resolve().parents[1]
    guarded = ('backend/cli.py', 'backend/server.py', 'tools/starstudio.py', 'tools/start_bridge.py', 'tools/p0_flow.py')
    return 4 if entry and Path(entry).resolve() in (root/path for path in guarded) else 1


def _tile(field, threshold, crowded=False):
    options = {}
    if crowded:
        import cv2
        # Approximate SEP's 3x3 filter. Where stellar wings merge, raise the
        # detection floor towards the local mean. The 41px support fits the
        # 48px overlap. Convolution keeps the original signal and flux units.
        filtered = cv2.GaussianBlur(field, (3, 3), 0)
        coverage = cv2.blur((filtered > threshold).astype('f4'), (81, 81))
        if coverage.max() > .35:
            blend = np.clip((coverage-.35)/.30, 0, 1)
            local = cv2.blur(np.maximum(field, 0), (81, 81))
            level = threshold+blend*np.maximum(local-threshold, 0)
            options = dict(err=level, filter_type='conv')
            threshold = 1.

    # On Windows SEP 1.4.1 uses the thread-local CRT rand() to deblend
    # overlapping stars. Each tile starts with the same fresh thread state.
    with ThreadPoolExecutor(1) as thread:
        return thread.submit(sep.extract, field, threshold, minarea=4, segmentation_map=True, **options).result()


def _tiles(mono, threshold, size, workers, check, crowded):
    h, w = mono.shape
    pool = None
    pending = deque()
    try:
        if workers > 1:
            pool = ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context('spawn'))
        # Try the likeliest overflowing tile first. Sampling affects only the
        # work order, never which peaks or pixels enter the sorted catalog.
        areas = []
        for y in range(0, h, size):
            check()
            for x in range(0, w, size):
                top, left = max(0, y-48), max(0, x-48)
                sample = mono[top:y+size+48:4, left:x+size+48:4]
                areas.append((-np.count_nonzero(sample > threshold), (y, x, top, left)))
        for _, bounds in sorted(areas):
            check()
            y, x, top, left = bounds
            field = np.ascontiguousarray(mono[top:y+size+48, left:x+size+48])
            if field.max() <= threshold:
                yield bounds, ((), None)
                continue
            if pool is None:
                yield bounds, _tile(field, threshold, crowded)
                continue
            pending.append((bounds, pool.submit(_tile, field, threshold, crowded)))
            if len(pending) >= workers+1:
                area, future = pending.popleft()
                yield area, future.result()
        for area, future in pending:
            check()
            yield area, future.result()
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)


def _extract(mono, threshold, check, size=512, *, workers=1, progress=None):
    try:
        return _catalog_tiles(mono, threshold, check, size, workers, crowded=False, progress=progress)
    except Exception as error:
        # SEP 1.4.1 exposes both limits as plain Exception. Retry the whole
        # field once so neighbouring tiles use the same detection rule, with
        # no changes to SEP's process-wide limits or to ordinary photographs.
        if not str(error).startswith(('object deblending overflow:', 'internal pixel buffer full:')):
            raise
    check()
    return _catalog_tiles(mono, threshold, check, size, workers, crowded=True, progress=progress)


def _catalog_tiles(mono, threshold, check, size, workers, crowded, progress):
    """Label tile interiors only. Match deblended objects by their global peak."""
    h, w = mono.shape
    labels = np.zeros((h, w), 'i4')
    parts, keys = [], []
    tiles = _tiles(mono, threshold, size, workers, check, crowded)
    total = len(range(0, h, size))*len(range(0, w, size))
    if progress:
        progress(0, total, crowded)
    for done, ((y, x, top, left), (objects, local)) in enumerate(tiles, 1):
        if progress:
            progress(done, total, crowded)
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


def detect(image, channels, check, progress=None):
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
    # SEP holds the GIL. Only start workers for large, populated fields.
    workers = _worker_count(mono.size, sample, threshold)
    if workers > 1:
        try:
            objects, labels = _extract(mono, threshold, check, workers=workers, progress=progress)
        except InterruptedError:
            raise
        except (BrokenProcessPool, OSError):
            # A restricted host can deny creation of child processes.
            check()
            workers = 1
    if workers == 1:
        objects, labels = _extract(mono, threshold, check, progress=progress)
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
