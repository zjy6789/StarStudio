"""Star-layer edits using Siril synthesis, SciPy curves and OpenCV morphology.

Bloom's quadratic soft knee is adapted from Keijiro Takahashi's MIT KinoBloom;
see vendor/KINOBLOOM-LICENSE.txt. Images and cached stages use float32.
"""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
import os
import subprocess
import sys
import tempfile
import re
import json

import cv2
import numpy as np
import tifffile

from .algorithms import color_count, validate_image

from .paths import siril_path
from .star_parameters import normalize_settings, normalize_tool

SIRIL = siril_path()


def validate_star_source(image):
    from .protection_masks import validate_source
    validate_source(image)
    colors = image[..., :color_count(image)]
    if colors.min() < -1 or colors.max() > 1:
        raise ValueError('浮点星点差值需要在 -1..1 内；不裁切负值或高光，请保留原图并核对星点来源。')


def check_cancel(canceled):
    if canceled():
        raise InterruptedError('星点加工已取消')


def processing_source(cache, source_id, scale=1., encoding='black'):
    """Bind transient stages to one immutable upload or file revision."""
    source = (source_id, scale, encoding)
    if cache.get('source') != source:
        cache.clear()
        cache['source'] = source
    return cache


def number(options, key, default, low, high):
    value = float(options.get(key, default))
    if not np.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{key} 必须在 {low}..{high} 之间。')
    return value


def luminance(rgb):
    return rgb[..., 0] if rgb.shape[2] == 1 else rgb @ np.array([.2126, .7152, .0722], dtype=np.float32)


def smooth(t):
    t = np.clip(t, 0, 1)
    return t*t*(3-2*t)


def bounded_color(rgb):
    # Per-pixel common scale protects hue when an edit exceeds the ordinary range.
    return np.maximum(rgb, 0)/np.maximum(1, np.max(rgb, axis=2, keepdims=True))


def adjust_color(rgb, saturation, protect):
    """Existing working-RGB chroma edit, shared by stars and protected photo edits."""
    lum = luminance(rgb)[..., None]
    sat = 1+(saturation-1)*(1-smooth((lum-protect)/max(1-protect, .001)))
    delta = (rgb-lum)*sat
    allowance = np.where(delta >= 0, (1-lum)/np.maximum(delta, 1e-12), lum/np.maximum(-delta, 1e-12))
    return lum+delta*np.minimum(1, np.min(allowance, axis=2, keepdims=True))


def _curve_transform(curve):
    from scipy.interpolate import PchipInterpolator
    curve = normalize_tool('curve', curve)
    anchors = [0, curve['shadows'], curve['midtones'], curve['highlights'], 1]
    exposure = 2**curve['exposure']
    mapping = PchipInterpolator([0, .25, .5, .75, 1], anchors)
    return lambda values: mapping(np.clip(values*exposure, 0, 1)).astype(np.float32)


def curve_values(values, curve):
    return _curve_transform(curve)(values) if curve.get('enabled') else values


def round_stars(rgb, options, workdir, scale, cache=None, canceled=lambda: False):
    """Use the installed GPL Siril, changing only detected elongated-star regions."""
    check_cancel(canceled)
    if not SIRIL.is_file():
        raise ValueError('彗差减少需要 Siril 1.4 或以上；本机未找到 siril-cli.exe。')
    options = normalize_tool('coma', dict(options, enabled=True))
    radius = max(3, round(options['radius']*scale))
    sigma, roundness, strength = options['sigma'], options['roundness'], options['strength']
    key = (radius, sigma, roundness)
    cached = cache.get('coma') if cache is not None else None
    if cached and cached['key'] == key:
        return rgb+cached['correction']*strength, cached['count']
    if cache is not None:
        cache.pop('coma', None)
    cached = None
    with tempfile.TemporaryDirectory(prefix='star-shape-', dir=workdir) as folder:
        folder = Path(folder)
        a = rgb[..., 0] if rgb.shape[2] == 1 else rgb
        tifffile.imwrite(folder/'input.tif', a, photometric='minisblack' if a.ndim == 2 else 'rgb', metadata=None)
        # Siril rejects setcpu above its own available processor count.
        # Let it choose within the user's limits, including single-core jobs.
        commands = ('requires 1.4.0\nload input.tif\n'
                    f'setfindstar reset -radius={radius} -sigma={sigma:g} -roundness=0.05 '
                    f'-maxR={roundness:g} -convergence=3 -gaussian -relax=on\n'
                    'findstar -out=stars.tsv\nsynthstar\nsavetif32 output\nclose\n')
        (folder/'process.ssf').write_text(commands, encoding='utf-8')
        check_cancel(canceled)
        command = [str(SIRIL), '-o', '-d', str(folder), '-s', str(folder/'process.ssf')]
        env = os.environ.copy()
        env.setdefault('OMP_THREAD_LIMIT', '8')
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        deadline = monotonic()+600
        try:
            while True:
                check_cancel(canceled)
                remaining = deadline-monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, 600)
                try:
                    stdout, _ = process.communicate(timeout=min(.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    pass
        except BaseException:
            if process.poll() is None:
                process.kill()
            process.communicate()
            raise
        check_cancel(canceled)
        log = stdout.decode('utf-8', errors='replace')
        if process.returncode or not (folder/'output.tif').exists():
            detail = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', log)[-1200:]
            raise ValueError('Siril 未能重建星形；请降低检测阈值或调整搜索半径。\n'+detail)
        model = tifffile.imread(folder/'output.tif')
        if model.ndim == 2:
            model = model[..., None]
        if model.shape != rgb.shape or model.dtype != np.float32 or not np.isfinite(model).all():
            raise ValueError('Siril 星形输出不是对应尺寸的 32 位浮点图像。')
        # Siril exports top-left image coordinates (verified against an asymmetric fixture).
        stars = []
        for line in (folder/'stars.tsv').read_text(encoding='utf-8').splitlines():
            check_cancel(canceled)
            if not line or line.startswith('#'):
                continue
            columns = line.split('\t')
            stars.append([float(columns[k]) for k in (5, 6, 7, 8)])
        if not stars:
            raise ValueError('未检测到符合圆度条件的星点；请调整圆度上限或检测阈值。')
        mask = np.zeros(rgb.shape[:2], dtype=np.float32)
        h, w = mask.shape
        for x, y, fx, fy in stars:
            check_cancel(canceled)
            radius = max(3., 2*max(fx, fy))
            x0, x1 = max(0, int(x-radius)), min(w, int(x+radius)+1)
            y0, y1 = max(0, int(y-radius)), min(h, int(y+radius)+1)
            yy, xx = np.mgrid[y0:y1, x0:x1]
            distance = np.hypot(xx-x, yy-y)/radius
            mask[y0:y1, x0:x1] = np.maximum(mask[y0:y1, x0:x1], 1-smooth((distance-.6)/.4))
        correction = (model-rgb)*mask[..., None]
        check_cancel(canceled)
        if cache is not None:
            cache['coma'] = {'key': key, 'correction': correction, 'count': len(stars)}
        return rgb+correction*strength, len(stars)


def gaussian_halo(source, sigma, canceled=lambda: False, *, overwrite=False):
    """Same finite reflected Gaussian, with bounded independent CPU batches."""
    check_cancel(canceled)
    if sigma <= 1e-15:
        return source.copy()
    # Import only the filter used by the requested pass, before starting workers.
    if sigma >= 32:
        from scipy.signal import oaconvolve
        radius = int(4*sigma+.5)
        x = np.arange(-radius, radius+1, dtype=np.float64)
        kernel = np.exp(-.5*x*x/(sigma*sigma))
        kernel = (kernel/kernel.sum()).astype(np.float32)
    else:
        from scipy.ndimage import gaussian_filter1d
    result = source
    output = source if overwrite else np.empty_like(source)
    pixels, cpus = source.shape[0]*source.shape[1], os.cpu_count() or 1
    workers = min(4, cpus) if pixels >= 1_000_000 else 1
    # Share the same 512 lines per batch. Leave room for Photoshop on the host.
    workers, step = (8, 64) if pixels >= 8_000_000 and cpus >= 12 else (workers, 128)
    executor = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
    try:
        # Keep the axis order and float32 intermediates. Each block owns distinct
        # rows/columns perpendicular to the filter axis, including in-place passes.
        for axis in (0, 1):
            other = 1-axis
            if sigma >= 32:
                padding = [(0, 0)]*3
                padding[axis] = (radius, radius)
                shape = [1]*3
                shape[axis] = len(kernel)
            def filter_block(start):
                check_cancel(canceled)
                block = [slice(None)]*3
                block[other] = slice(start, start+step)
                block = tuple(block)
                if sigma < 32:
                    gaussian_filter1d(result[block], sigma, axis=axis, output=output[block], mode='reflect')
                else:
                    output[block] = oaconvolve(np.pad(result[block], padding, mode='symmetric'),
                                              kernel.reshape(shape), mode='valid', axes=(axis,))
            for start in range(0, result.shape[other], step*workers):
                check_cancel(canceled)
                if executor:
                    futures = [executor.submit(filter_block, offset)
                               for offset in range(start, min(start+step*workers, result.shape[other]), step)]
                    for future in futures:
                        future.result()
                else:
                    filter_block(start)
            result = output
    finally:
        if executor:
            executor.shutdown(wait=True, cancel_futures=True)
    check_cancel(canceled)
    return result


def eroded_luminance(lum, radius):
    """Contract wings while keeping a soft core, even on a subpixel star."""
    if radius == 0:
        return lum

    def erode(r):
        if r == 0:
            return lum
        y, x = np.mgrid[-r:r+1, -r:r+1]
        kernel = (x*x+y*y <= r*r).astype(np.uint8)
        return cv2.erode(lum, kernel, borderType=cv2.BORDER_REFLECT_101)
    low = int(np.floor(radius))
    target = erode(low)
    if radius != low:
        target = target*(1-(radius-low))+erode(low+1)*(radius-low)
    # A fixed one-pixel neighborhood protects the inner half of each local
    # profile. It fits the existing ROI padding and keeps strength linear.
    neighbors = np.ones((3, 3), np.uint8)
    neighbors[1, 1] = 0
    # Overlap rows to avoid seams without caching a third full-size plane.
    for y in range(0, len(lum), 256):
        start = max(0, y-1)
        src, dst = lum[y:y+256], target[y:y+256]
        peak = cv2.dilate(lum[start:y+257], neighbors, borderType=cv2.BORDER_REFLECT_101)
        peak = peak[y-start:y-start+len(src)]
        ratio = src/np.maximum(peak, 1e-12)
        core = smooth(2*ratio-1)
        # Taper protection at peaks far above their neighbors only when
        # there are visible wings to shrink. Preserve faint single pixels.
        core *= 1-.8*smooth((ratio-1.4)/.4)*np.clip((peak-.04)/.05, 0, 1)
        dst += (src-dst)*(.7*core)
    return target


def _reduction_gain(lum, eroded, amount, threshold, protect, dim=0., bright=0.):
    weight = smooth((lum-threshold)/.03)*(1-smooth((lum-protect)/max(1-protect, .001)))
    if dim or bright:
        # Retain a soft luminance floor even for stars smaller than the
        # structuring element. Keep the target independent of opacity/radius.
        weight *= (1-.12*max(dim, bright))*(1-dim*.09/(.09+lum))
        weight *= 1-bright*smooth((lum-.24)/.56)
    target = lum+(eroded-lum)*weight*amount
    return np.divide(target, lum, out=np.ones_like(lum), where=lum > 1e-12)


def _pixel_blocks(shape, block_pixels, block, canceled, *, parallel_at=1_000_000):
    """Disjoint rows bound the temporary arrays and cancellation latency."""
    height, width = shape[:2]
    step = max(1, block_pixels//width)
    starts = range(0, height, step)
    workers = min(4, os.cpu_count() or 1)
    if height*width < parallel_at or workers == 1:
        for y in starts:
            check_cancel(canceled)
            block(slice(y, y+step))
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            for i in range(0, len(starts), workers):
                check_cancel(canceled)
                list(executor.map(block, (slice(y, y+step) for y in starts[i:i+workers])))


def _packed_rows(pixels):
    # Flattening the two spatial axes must remain a view. RGB channels of
    # packed RGBA still qualify although the alpha gaps prevent C continuity.
    return pixels.strides[0] == pixels.shape[1]*pixels.strides[1]


def reduce_rgb(rgb, lum, eroded, amount, threshold, protect, canceled=lambda: False, *, dim=0., bright=0.):
    """Skip only exact identity gains. Keep dense fields on the vector path."""
    if not amount:
        return

    def block(area):
        luma, target, pixels = lum[area], eroded[area], rgb[area]
        active = (luma > threshold) & (target != luma)
        if _packed_rows(pixels) and np.count_nonzero(active) < .2*luma.size:
            idx = np.flatnonzero(active)
            gain = _reduction_gain(luma.ravel()[idx], target.ravel()[idx], amount, threshold, protect, dim, bright)
            pixels.reshape(-1, pixels.shape[-1])[idx] *= gain[:, None]
        else:
            pixels *= _reduction_gain(luma, target, amount, threshold, protect, dim, bright)[..., None]

    _pixel_blocks(rgb.shape, 262144, block, canceled)


def glow_source(rgb, lower, upper, softness, alpha=None, canceled=lambda: False, *, selected_blocks=None):
    """KinoBloom quadratic soft knee in document values, before diffusion."""
    def weights(peak):
        rq = np.clip(peak-lower+softness, 0, 2*softness)
        selected = np.maximum(rq*rq/(4*softness), peak-lower)/np.maximum(peak, 1e-5)
        if upper < 1:
            selected *= 1-smooth((peak-upper)/softness)
        return selected

    source = np.empty_like(rgb, order='C')

    def block(area):
        pixels = rgb[area]
        peak = (np.maximum(np.maximum(pixels[..., 0], pixels[..., 1]), pixels[..., 2])
                if pixels.shape[2] == 3 else pixels[..., 0])
        # Match the order of the soft-knee operations at the float32 boundary.
        active = peak-lower+softness > 0
        if _packed_rows(pixels) and np.count_nonzero(active) < .2*peak.size:
            ids = np.flatnonzero(active)
            flat = pixels.reshape(-1, pixels.shape[-1])
            selected = flat[ids]*weights(peak.ravel()[ids])[:, None]
            if alpha is not None:
                selected *= alpha[area].reshape(-1, 1)[ids]
            source[area].fill(0)
            source[area].reshape(flat.shape)[ids] = selected
            if selected_blocks is not None and ids.size*25 <= peak.size:
                selected_blocks[area.start] = (ids.astype(np.int32), selected)
                return
        else:
            np.multiply(pixels, weights(peak)[..., None], out=source[area])
            if alpha is not None:
                source[area] *= alpha[area]
        if selected_blocks is not None:
            selected_blocks[area.start] = None

    _pixel_blocks(rgb.shape, 262144, block, canceled)
    return source


def _restore_glow_source(rgb, blocks, canceled):
    source = np.empty_like(rgb, order='C')

    def block(area):
        ids, values = blocks[area.start]
        out = source[area].reshape(-1, source.shape[-1])
        out.fill(0)
        out[ids] = values

    _pixel_blocks(rgb.shape, 262144, block, canceled)
    return source


def apply_glow(rgb, halo, strength, canceled=lambda: False):
    # Soft screen-like blend avoids hard clipping original bright star cores.
    def block(area):
        pixels = rgb[area]
        pixels += (1-pixels)*(-np.expm1(-strength*halo[area]))
    _pixel_blocks(rgb.shape, 49152, block, canceled)


def _peak_blur_bound(change, sigma):
    """Bound a nonnegative blur by assigning every block its nearest kernel weight."""
    radius = int(4*sigma+.5)
    step = max(1, int(sigma/4))
    if step == 1:
        return float(cv2.GaussianBlur(change, (2*radius+1,)*2, sigma, borderType=cv2.BORDER_REFLECT).max())
    cells = (radius+step-1)//step
    pad = cells*step
    h, w = change.shape
    border = cv2.copyMakeBorder(change, pad, pad+(-h)%step, pad, pad+(-w)%step, cv2.BORDER_REFLECT)
    grid = cv2.resize(border, (border.shape[1]//step, border.shape[0]//step), interpolation=cv2.INTER_AREA)
    distance = np.maximum((np.abs(np.arange(-cells, cells+1))-1)*step+1, 0)
    mass = np.exp(-.5*(np.arange(-radius, radius+1)/sigma)**2).sum()
    kernel = np.exp(-.5*(distance/sigma)**2)*step/mass
    blurred = cv2.sepFilter2D(grid, -1, kernel, kernel, borderType=cv2.BORDER_CONSTANT)
    return float(blurred[cells:-cells, cells:-cells].max())


def _halo_reuse_limit(image, reduction, glow, stage, canceled):
    """Limit stale-light error, independently of the strength used to warm up."""
    if not glow.get('strength') or glow.get('adaptive'):
        return 1.
    key = (reduction['threshold'], reduction['protect'], reduction['dim'], reduction['bright'], glow['lower'], glow['upper'],
           glow['softness'], glow['radius'], glow['spread'])
    if stage.get('sensitivityKey') != key:
        # Reduction scales all channels together. Bound the rate of change
        # of each selected channel by the largest original channel's slope.
        change = np.zeros_like(stage['lum'])
        knee = glow['lower']-glow['softness']
        def block(area):
            rgb = image[area]
            peak = np.maximum(np.maximum(rgb[..., 0], rgb[..., 1]), rgb[..., 2])
            luma = stage['lum'][area]
            ids = np.flatnonzero((peak > knee) & (luma > reduction['threshold']))
            gain = _reduction_gain(luma.ravel()[ids], stage['eroded'][area].ravel()[ids],
                                   1., reduction['threshold'], reduction['protect'], reduction['dim'], reduction['bright'])
            change[area].reshape(-1)[ids] = peak.ravel()[ids]*np.maximum(0, 1-gain)
        _pixel_blocks(image.shape, 262144, block, canceled)
        spread, radius = glow['spread'], glow['radius']
        check_cancel(canceled)
        rate = (1-spread)*_peak_blur_bound(change, radius)
        if spread:
            check_cancel(canceled)
            rate += spread*_peak_blur_bound(change, 3*radius)
        # Include the low-end division guard and the optional upper smoothstep.
        slope = max(1., (max(-knee, 0)+2e-5)**2/(4*glow['softness']*1e-5))
        if glow['upper'] < 1:
            slope += 1.5/glow['softness']
        check_cancel(canceled)
        stage.update(sensitivityKey=key, sensitivity=rate*slope)
    # Display-only tolerance in working RGB. Opacity quantization is separate.
    return min(1., .015/max(1e-12, stage['sensitivity']*glow['strength']))


def _verified_opaque(image, cache):
    return cache is not None and cache.get('opaque16') is image and not image.flags.writeable


def star_basis(image, settings, cache, mode='reduction', canceled=lambda: False, *, curved=False):
    """Describe one pair of preview endpoints without retaining extra images."""
    settings = normalize_settings(settings)
    active = settings.keys()
    if (mode not in ('glow', 'reduction') or mode not in active or not active <= {'reduction', 'glow'}
            or not active <= cache.keys() or image.shape[2] != 4
            or (not _verified_opaque(image, cache) and not np.all(image[..., 3] == 1))):
        return None
    if mode == 'glow':
        # Old clients use a chord. New ones compensate its curvature with
        # u + .42*D*u*(1-u), where D = peak * width. See P0_ALGORITHM_SOURCES.
        halo = cache['glow']['halo']
        peak = float(np.max(halo))
        if not np.isfinite(peak) or peak < 0 or np.min(halo) < -1e-5:
            return None
        width = min(5., (.14 if curved else .08)/max(peak, 1e-8))
        if width < .1:
            return None
        low = min(5.-width, max(0., settings['glow']['strength']-width/2))
        basis = dict(mode=mode, reduction=settings.get('reduction'), interval=[low, low+width])
        if curved:
            basis['curve'] = .42*peak*width
        return basis
    glow = settings.get('glow', {})
    limit = _halo_reuse_limit(image, settings['reduction'], glow, cache['reduction'], canceled)
    return dict(mode=mode, reduction=settings['reduction'], glow=glow.get('strength'), maxDelta=limit)


def joint_basis(image, settings, cache, interval, canceled):
    """Share the unlit reduction target and a Screen layer, with a native zero endpoint."""
    active = normalize_settings(settings)
    glow, reduction = active['glow'], active['reduction']
    width = interval[1]-interval[0]
    # A single Screen layer can start at zero only. Fall back to the
    # centered pair for brighter cores and larger glow strengths.
    if glow['strength'] > width or (width < 5 and glow['strength'] > .8*width):
        return None
    limit = _halo_reuse_limit(image, reduction, dict(glow, strength=width), cache['reduction'], canceled)
    return dict(mode='joint', reduction=reduction, glow=None, width=width, maxDelta=limit)


def star_basis_band(image, cache, basis, end, rows):
    """Freeze the exact halo while one of the two strengths varies."""
    source = image[rows]
    output = np.empty((*source.shape[:2], 3), dtype='<u2')
    mode, reduction = basis['mode'], basis['reduction']
    light_only = mode == 'joint' and end
    glow = basis['interval'][end] if mode == 'glow' else basis['glow']

    def block(area):
        # Finish each small RGB block all the way through packing before
        # moving on. Never use a view of the cached halo as scratch.
        if light_only:
            rgb = -basis['width']*cache['glow']['halo'][rows][area]
            np.expm1(rgb, out=rgb)
            np.negative(rgb, out=rgb)
        else:
            rgb = cv2.cvtColor(source[area], cv2.COLOR_RGBA2RGB)
            if basis.get('gray'):
                signed = rgb*2-1
                correction = np.minimum(signed, 0)
                np.maximum(signed, 0, out=rgb)
            if reduction and (end or mode != 'reduction'):
                stage = cache['reduction']
                amount = reduction['strength'] if mode == 'glow' else 1.
                reduce_rgb(rgb, stage['lum'][rows][area], stage['eroded'][rows][area], amount,
                           reduction['threshold'], reduction['protect'], dim=reduction.get('dim', 0),
                           bright=reduction.get('bright', 0))
            if glow is not None:
                apply_glow(rgb, cache['glow']['halo'][rows][area], glow)
            if basis.get('gray'):
                rgb = (rgb+correction+1)*.5
        np.clip(rgb, 0, 1, out=rgb)
        output[area] = encode16(rgb)

    _pixel_blocks(source.shape, 131072, block, lambda: False)
    return output


def star_basis_changes(image, cache, basis, rows):
    """Both endpoints at pixels changed by reduction, relative to the same exact halo."""
    if basis['mode'] != 'reduction':
        return None
    stage, reduction = cache['reduction'], basis['reduction']
    lum, eroded = stage['lum'][rows], stage['eroded'][rows]
    active = (lum > reduction['threshold']) & (lum != eroded)
    if np.count_nonzero(active) > .2*active.size:
        return None  # Use ordinary bands for dense fields.
    ids = np.flatnonzero(active)
    # Little endian uint32 index followed by two RGB16 triples per pixel.
    changes = np.empty((len(ids), 8), '<u2')
    if len(ids):
        changes[:, :2] = ids.astype('<u4').view('<u2').reshape(-1, 2)
        low = image[rows].reshape(-1, 4)[ids, :3]
        gain = _reduction_gain(lum.ravel()[ids], eroded.ravel()[ids], 1.,
                               reduction['threshold'], reduction['protect'], reduction.get('dim', 0), reduction.get('bright', 0))
        high = low*gain[:, None]
        halo = cache['glow']['halo'][rows].reshape(-1, 3)[ids] if basis['glow'] else None
        for start, rgb in [(2, low), (5, high)]:
            if halo is not None:
                apply_glow(rgb[:, None, :], halo[:, None, :], basis['glow'])
            changes[:, start:start+3] = encode16(np.clip(rgb, 0, 1))
    return changes


def encode16(image):
    """Match Math.round(float32 * 65535) on normalized star pixels, including ties."""
    source = np.ascontiguousarray(image).reshape(-1)
    target = np.empty(source.size, dtype='<u2')
    # Keep the float64 intermediates in a small buffer even for a 32 MiB stripe.
    chunk = 65536
    work = np.empty(min(chunk, source.size), np.float64)
    for index in range(0, source.size, chunk):
        block = source[index:index+chunk]
        values = work[:block.size]
        np.multiply(block, 65535, dtype=np.float64, out=values)
        values += .5
        target[index:index+chunk] = values
    return target.reshape(image.shape)


def region_bounds(shape, box, settings):
    """Required original pixels for a half-open left, top, right, bottom box.

    None means a stage depends on the whole frame, e.g. Siril's star model.
    """
    h, w = shape[:2]
    if len(box) != 4 or any(isinstance(v, bool) or not isinstance(v, int) for v in box):
        raise ValueError('原像素区域需要四个整数坐标。')
    left, top, right, bottom = box
    if not (0 <= left < right <= w and 0 <= top < bottom <= h):
        raise ValueError('原像素区域必须位于图像内。')
    active = normalize_settings(settings)
    if active.get('coma', {}).get('strength', 0) > 0:
        return None
    pad = int(np.ceil(active.get('reduction', {}).get('radius', 0)))
    if 'glow' in active:
        glow = active['glow']
        sigma = glow['radius']*(3 if glow['spread'] else 1)
        pad += int(4*sigma+.5)  # same finite support as gaussian_halo
    return (max(0, left-pad), max(0, top-pad), min(w, right+pad), min(h, bottom+pad))


def _display_halo(source, sigma, canceled):
    # Only bounded RGB16 display patches. Same support and half-sample
    # reflection as SciPy, but OpenCV's float accumulation rounds differently.
    check_cancel(canceled)
    size = 2*int(4*sigma+.5)+1
    height, width = source.shape[:2]
    pixels, workers = height*width, min(6, os.cpu_count() or 1)
    if workers < 4 or pixels < 256_000 or sigma < 8 or (pixels > 1_300_000 and sigma < 24):
        return cv2.GaussianBlur(source, (size, size), sigma, borderType=cv2.BORDER_REFLECT)

    # Partition *across* the filtering direction. Every pass sees complete
    # lines, even at strip boundaries. Only the second pass writes in place.
    kernel = cv2.getGaussianKernel(size, sigma, cv2.CV_32F)
    identity = np.ones(1, np.float32)
    dest = np.empty_like(source)

    def rows(y):
        check_cancel(canceled)
        cv2.sepFilter2D(source[y:y+128], -1, kernel, identity,
                        dst=dest[y:y+128], borderType=cv2.BORDER_REFLECT)

    def columns(x):
        check_cancel(canceled)
        strip = dest[:, x:x+128]
        cv2.sepFilter2D(strip, -1, identity, kernel, dst=strip, borderType=cv2.BORDER_REFLECT)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        list(executor.map(rows, range(0, height, 128)))
        check_cancel(canceled)
        list(executor.map(columns, range(0, width, 128)))
    check_cancel(canceled)
    return dest


def _use_cosine(shape, radius, spread, *, can_expand=False):
    # Keep common radii on OpenCV until full-frame work has imported SciPy.
    sigma = 3*radius if spread else radius
    if 'scipy.ndimage' not in sys.modules and 'scipy.fft' not in sys.modules:
        return sigma > 72
    if sigma > 36:
        return True
    if not spread or radius < 6 or shape[0]*shape[1] < 256_000:
        return False
    if radius >= 12 or can_expand:
        return True
    # At smaller radii, the direct filter wins on awkward transform lengths.
    from scipy.fft import next_fast_len
    return all(next_fast_len(n, real=True) == n for n in shape[:2])


def _display_bounds(shape, bounds, limit=4_500_000):
    """Add real samples outside the full kernel support, never cuts or rescaling."""
    from scipy.fft import next_fast_len

    h, w = shape[:2]
    x, y, right, bottom = bounds
    width = next_fast_len(right-x, real=True)
    height = next_fast_len(bottom-y, real=True)
    if width > w or height > h or width*height > min(limit, w*h//2):
        return bounds
    x, y = min(x, w-width), min(y, h-height)
    return x, y, x+width, y+height


def _cosine_glow(source, radius, spread, canceled, *, overwrite=False):
    """Both finite reflected kernels in one transform, at the input precision."""
    check_cancel(canceled)
    from scipy import fft

    height, width = source.shape[:2]

    def response(n, sigma):
        # DCT-II mirrors about half samples. Fold the exact 4-sigma taps
        # modulo 2N even when the kernel is wider than the image itself.
        half = int(4*sigma+.5)
        t = np.arange(-half, half+1)
        weights = np.exp(-.5*t*t/(sigma*sigma))
        folded = np.bincount(t % (2*n), weights/weights.sum(), minlength=2*n)
        return fft.rfft(folded).real[:n].astype(source.dtype)

    inner = response(height, radius)[:, None]*(1-spread), response(width, radius)
    if spread:
        outer = response(height, 3*radius)[:, None]*spread, response(width, 3*radius)
    result = source if overwrite else np.empty_like(source)

    def rows(y):
        check_cancel(canceled)
        result[y:y+128] = fft.dct(source[y:y+128], axis=1, workers=1, overwrite_x=overwrite)

    def columns(x):
        check_cancel(canceled)
        band = result[:, x:x+128]
        spectrum = fft.dct(band, axis=0, overwrite_x=True, workers=1)
        kernel = inner[0]*inner[1][x:x+128]
        if spread:
            kernel += outer[0]*outer[1][x:x+128]
        spectrum *= kernel[..., None]
        band[:] = fft.idct(spectrum, axis=0, overwrite_x=True, workers=1)

    def inverse(y):
        check_cancel(canceled)
        band = result[y:y+128]
        band[:] = fft.idct(band, axis=1, overwrite_x=True, workers=1)

    with ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 1)) as executor:
        for transform, length in ((rows, height), (columns, width), (inverse, height)):
            check_cancel(canceled)
            list(executor.map(transform, range(0, length, 128)))
    check_cancel(canceled)
    return result


def _diffuse(source, radius, spread, canceled, display):
    # Only called with private scratch. Reuse it on the last required pass.
    if display and _use_cosine(source.shape, radius, spread):
        return _cosine_glow(source, radius, spread, canceled, overwrite=True)

    def blur(sigma, *, last):
        if display:
            return _display_halo(source, sigma, canceled)
        return gaussian_halo(source, sigma, canceled=canceled, overwrite=last)

    if spread == 1:
        return blur(3*radius, last=True)
    halo = blur(radius, last=not spread)
    if not spread:
        return halo
    halo *= 1-spread
    outer = blur(3*radius, last=True)
    outer *= spread
    halo += outer
    return halo


def _selected_tile(blocks, width, bounds, canceled, channels=3):
    """Recover pre-blur RGB, including every selected neighbour in the kernel margin."""
    left, top, right, bottom = bounds
    source = np.zeros((bottom-top, right-left, channels), np.float32)
    for row, (indices, values) in blocks.items():
        check_cancel(canceled)
        if row >= bottom or not indices.size or indices[-1] < (top-row)*width:
            continue
        start, stop = np.searchsorted(indices, [(top-row)*width, (bottom-row)*width])
        y, x = np.divmod(indices[start:stop], width)
        inside = (x >= left) & (x < right)
        source[y[inside]+(row-top), x[inside]-left] = values[start:stop][inside]
    return source


def process_region(image, box, settings, workdir, *, encoding='black', cache=None, canceled=lambda: False,
                   _display=False):
    """Return original-scale preview pixels only. A region never seeds a full-frame cache."""
    check_cancel(canceled)
    bounds = region_bounds(image.shape, box, settings)
    if bounds is None:
        raise ValueError('拉长星点修整需要全图分析，请使用全图精算。')
    active = normalize_settings(settings)
    if active.get('glow', {}).get('adaptive'):
        raise ValueError('自适应辉光需要全图星表，请使用全图精算。')
    glow = None
    if _display:
        glow = active.get('glow')
        size = bounds[3]-bounds[1], bounds[2]-bounds[0]
        if glow and _use_cosine(size, glow['radius'], glow['spread'], can_expand=True):
            bounds = _display_bounds(image.shape, bounds)
    x, y, end_x, end_y = bounds
    left, top, right, bottom = box
    # The caller binds its cache to an immutable source. Include padding
    # geometry so that panning or a different blur cannot leak a prior tile.
    stages = None
    if cache is not None:
        if 'source' not in cache:
            raise ValueError('请先绑定缓存的输入版本。')
        stages = processing_source(cache.setdefault('region', {}), (cache['source'], bounds), encoding=encoding)
    area = np.s_[y:end_y, x:end_x]
    # Borrow full-image slices only for this call. Never pin their parent arrays.
    stored = stages
    if _display and cache is not None and encoding == 'black':
        reduction = cache.get('reduction')
        radius = active.get('reduction', {}).get('radius')
        if reduction and reduction['key'] == (radius, None):
            stages = dict(stages, reduction=dict(key=reduction['key'], lum=reduction['lum'][area],
                                                 eroded=reduction['eroded'][area]))
    tile = image[area]
    crop = np.s_[top-y:bottom-y, left-x:right-x]
    verified = _display and encoding == 'black' and image.shape[2] == 4 and _verified_opaque(image, cache)
    blend_box = crop if verified and glow else None
    if verified:
        stages['opaque16'] = tile
    try:
        pixels, _ = process_stars(tile, settings, workdir, encoding=encoding, cache=stages,
                                  canceled=canceled, _display=_display, _blend_box=blend_box)
    finally:
        if verified:
            stages.pop('opaque16', None)
    check_cancel(canceled)
    if stages is not stored and 'glow' in stages:
        stored.pop('reduction', None)
        stored['glow'] = stages['glow']
    return pixels if blend_box is not None else pixels[crop].copy()


def _glow_key(settings, scale=1.):
    glow = settings['glow']
    if glow['adaptive']:
        # Never reclassify an original star because its edited core got dimmer.
        return (('catalog', scale, glow['selection'], glow['color']), glow['radius']*scale, glow['spread'])
    upstream = json.dumps({name: settings.get(name, {}) for name in ('coma', 'reduction', 'curve', 'color')}, sort_keys=True)
    selection = (upstream, scale, glow['lower'], glow['upper'], glow['softness'])
    return (selection, glow['radius']*scale, glow['spread'])


def _adaptive_selection(image, glow, key, cache, canceled, cataloging=None):
    from .star_catalog import detect, illuminate
    if cache.get('glow_selection', {}).get('key') == key:
        return cache['glow_selection']
    def check():
        check_cancel(canceled)
    if 'catalog' not in cache:
        if cataloging:
            cataloging(0)
        try:
            cache['catalog'] = detect(image, color_count(image), check, progress=cataloging)
        finally:
            if cataloging:
                cataloging()
    catalog = cache['catalog']
    if catalog is None:
        step = max(1, 262144//image.shape[1])
        empty = (np.empty(0, 'i4'), np.empty((0, color_count(image)), 'f4'))
        blocks = dict.fromkeys(range(0, image.shape[0], step), empty)
        count = 0
    else:
        blocks, count = illuminate(catalog, glow['selection'], glow['color'], check)
    selection = dict(key=key, blocks=blocks, count=count)
    cache['glow_selection'] = selection
    return selection


def _adaptive_halo(image, glow, key, cache, canceled, cataloging=None):
    """Diffuse a single global selection before allocating the RGB edit buffer."""
    if cache.get('glow', {}).get('key') == key:
        # A viewport stripe only owns its halo, never a global catalog.
        if 'catalog' in cache:
            _adaptive_selection(image, glow, key[0], cache, canceled)
        return
    cache.pop('glow', None)
    selection = _adaptive_selection(image, glow, key[0], cache, canceled, cataloging)
    h, w = image.shape[:2]
    channels = color_count(image)
    _, radius, spread = key
    halo = np.empty((h, w, channels), 'f4')
    # The full image has no seam or repeated kernel margins. Only one
    # float64 plane (<=256 MiB) is live, even for the widest halo.
    if radius >= 4 and h*w*8 <= 256*1024**2 and max(h,w) <= 16384:
        plane = np.empty((h, w, 1), 'f8')
        for channel in range(channels):
            check_cancel(canceled)
            plane.fill(0)
            for y, (indices, values) in selection['blocks'].items():
                plane[y:].reshape(-1)[indices] = values[:,channel]
            if np.any(plane):
                _cosine_glow(plane, radius, spread, canceled, overwrite=True)
            # Floating point roundoff must not subtract light from the sky.
            np.maximum(plane[..., 0], 0, out=halo[..., channel])
        check_cancel(canceled)
        cache['glow'] = dict(key=key, halo=halo)
        return
    # Small kernels and very large images use bounded strips with full support.
    margin = int(4*(3*radius if spread else radius)+.5)
    step = max(1, 2_000_000//w)
    for start in range(0, h, step):
        stop = min(h, start+step)
        top, bottom = max(0, start-margin), min(h, stop+margin)
        source = _selected_tile(selection['blocks'], w, (0, top, w, bottom), canceled, channels)
        if np.any(source):
            halo[start:stop] = _diffuse(source, radius, spread, canceled, False)[start-top:stop-top]
        else:
            halo[start:stop] = 0
        del source
        check_cancel(canceled)
    cache['glow'] = dict(key=key, halo=halo)


def _selection_preview(image, box, bounds, key, cache, canceled):
    """Rebuild a changed halo from the exact, sparse pre-blur selection."""
    x, y, right, bottom = bounds
    radius, spread = key[1:]
    size = bottom-y, right-x
    cosine = _use_cosine(size, radius, spread, can_expand=True)
    # For radius >=12 a positive decision no longer depends on fast
    # transform lengths. Only this in-place RGB path gets the extra margin.
    limit = 6_750_000 if cosine and radius >= 12 else 4_500_000
    if size[0]*size[1] > min(limit, image.shape[0]*image.shape[1]//2):
        return None
    view = processing_source(cache.setdefault('region', {}), (cache['source'], 'selected', tuple(box)))
    if view.get('glow', {}).get('key') != ('display', key):
        view.pop('glow', None)
        if cosine:
            bounds = _display_bounds(image.shape, bounds, limit)
        source = _selected_tile(cache['glow_selection']['blocks'], image.shape[1], bounds, canceled)
        padded = _diffuse(source, radius, spread, canceled, True)
        check_cancel(canceled)
        left, top, r, b = box
        x, y = bounds[:2]
        view['glow'] = dict(key=('display', key), halo=padded[top-y:b-y, left-x:r-x].copy())
    return view['glow']


def _pack_region(pixels, box, shape, row=0):
    """Fade only the patch perimeter, including strips split across blocks."""
    left, top, right, bottom = box
    for axis, begin, end, offset in [(0, top, bottom, row), (1, left, right, 0)]:
        alpha = np.moveaxis(pixels[..., 3], axis, 0)
        t = np.arange(min(32, end-begin), dtype=np.float32)[:, None]/32
        fade = t*t*(3-2*t)
        if begin > 0 and offset < len(t):
            alpha[:len(t)-offset] *= fade[offset:offset+len(alpha)]
        tail = end-begin-offset-len(alpha)
        if end < shape[axis] and tail < len(t):
            alpha[tail-len(t):] *= fade[tail:tail+len(alpha)][::-1]
    return encode16(pixels)


def preview_region(image, box, settings, workdir, cache, canceled, encoding='black'):
    """Transient PS16 overlay. Its inner rectangle is at native scale.

    Leave a 32 px blend outside the view if a pan exposes the old boundary.
    This alpha is for display only and never enters the full-frame cache.
    """
    if image.shape[2] != 4 or not isinstance(box, list) or encoding not in ('black','gray'):
        return None
    bounds = region_bounds(image.shape, box, settings)
    if bounds is None:
        return None
    h, w = image.shape[:2]
    x, y, right, bottom = bounds
    left, top, r, b = box
    if (r-left)*(b-top) > min(3_500_000, w*h//2):
        return None
    area = np.s_[top:b, left:r]
    tile = image[area]
    verified = _verified_opaque(image, cache)
    if encoding == 'gray' and not verified:
        return None
    if not verified and not np.all(tile[..., 3] == 1):
        return None
    # A change in strength can use exact slices of the full stages. Pass
    # them in a throwaway dict so a subarray can never evict a full stage.
    active = normalize_settings(settings)
    spatial = active.keys() - {'color', 'curve'}
    tone = len(spatial) != len(active)
    if not active or not spatial <= {'reduction', 'glow'} or (tone and not verified):
        return None
    sliced = {}
    if 'reduction' in active and 'reduction' in cache:
        stage = cache['reduction']
        if stage['key'] == (active['reduction']['radius'], None):
            sliced['reduction'] = dict(key=stage['key'], lum=stage['lum'][area], eroded=stage['eroded'][area])
    display = False
    if 'glow' in active and ('reduction' not in active or 'reduction' in sliced):
        stage = cache.get('glow')
        key = _glow_key(active)
        if (not tone and active['glow']['adaptive'] and 'catalog' in cache and
                cache.get('glow_selection', {}).get('key') != key[0]):
            _adaptive_selection(image, active['glow'], key[0], cache, canceled)
        if stage and stage['key'] == key:
            sliced['glow'] = dict(key=key, halo=stage['halo'][area])
        elif not tone and cache.get('glow_selection', {}).get('key') == key[0]:
            sliced['glow'] = _selection_preview(image, box, bounds, key, cache, canceled)
            if sliced['glow'] is None:
                return None
            display = True
    # Color and curve are pointwise, but only after their exact spatial
    # inputs are available. Never estimate them from a different halo.
    if tone and spatial != sliced.keys():
        return None
    if spatial == sliced.keys():
        if verified:
            # All spatial operations are finished. Composite and pack each
            # stripe before starting another, without caching another image.
            packed = np.empty(tile.shape, dtype='<u2')

            def render(rows):
                part = tile[rows]
                stages = {'opaque16': part}
                if 'reduction' in sliced:
                    stage = sliced['reduction']
                    stages['reduction'] = dict(key=stage['key'], lum=stage['lum'][rows], eroded=stage['eroded'][rows])
                if 'glow' in sliced:
                    stage = sliced['glow']
                    stages['glow'] = dict(key=stage['key'], halo=stage['halo'][rows])
                pixels, _ = process_stars(part, active, workdir, cache=stages, encoding=encoding,
                                          canceled=canceled, _display=display)
                packed[rows] = _pack_region(pixels, box, image.shape, rows.start)

            _pixel_blocks(tile.shape, 131072, render, canceled, parallel_at=500_000)
            check_cancel(canceled)
            return packed
        out, _ = process_stars(tile, active, workdir, cache=sliced, canceled=canceled, _display=display)
    elif active.get('glow', {}).get('adaptive'):
        return None  # A tile cannot define the field's brightness distribution.
    elif (right-x)*(bottom-y) <= min(4_500_000, w*h//2):
        out = process_region(image, box, settings, workdir, cache=cache, encoding=encoding, canceled=canceled, _display=True)
    else:
        return None
    return _pack_region(out, box, image.shape)


def process_stars(image, settings, workdir, scale=1., progress=lambda x: None, cache=None, encoding="black",
                  canceled=lambda: False, *, _display=False, _blend_box=None, glow_output=None, selection_only=False,
                  cataloging=None):
    check_cancel(canceled)
    settings = normalize_settings(settings)
    if selection_only and (not settings.get('glow', {}).get('adaptive') or glow_output is not None):
        raise ValueError('查看筛选结果需要启用自适应亮星辉光。')
    if encoding not in ('black', 'gray', 'signed'):
        raise ValueError('未知星点编码。')
    original = image
    # Only internal region calls inherit the exact immutable upload's
    # verification. A client flag or matching shape cannot substitute for it.
    verified = encoding in ('black', 'gray') and _verified_opaque(image, cache)
    if encoding == 'signed':
        validate_star_source(image)
    elif not verified:
        validate_image(image)
    if encoding != 'black' and not any(p.get('enabled') for p in settings.values()):
        progress(1)
        check_cancel(canceled)
        return original.copy(), {'reconstructedStars': 0}
    if not np.isfinite(scale) or not 0 < scale <= 1:
        raise ValueError('无效预览比例。')
    n = color_count(image)
    if encoding != 'black':
        # Decode in bounded stripes. The immutable source already holds the
        # correction, so don't keep separate signed and negative full frames.
        image = original.copy()
        def decode(area):
            src = original[area, :, :n]
            np.maximum(src*2-1 if encoding == 'gray' else src, 0, out=image[area, :, :n])
        _pixel_blocks(image.shape, 131072, decode, canceled)
    glow = settings.get('glow', {})
    if glow_output is not None and not glow:
        raise ValueError('请先启用亮星辉光，再输出独立辉光图层。')
    if glow.get('adaptive') and not _display:
        if cache is None:
            cache = {}
        if selection_only:
            key = _glow_key(settings, scale)[0]
            selection = _adaptive_selection(image, glow, key, cache, canceled, cataloging)
            output = np.ones_like(image, order='C')
            output[..., :n] = _restore_glow_source(image[..., :n], selection['blocks'], canceled)
            np.clip(output, 0, 1, out=output)
            return output, dict(selectionOnly=True, selectedStars=selection['count'],
                                detectedStars=(cache['catalog'] or {}).get('count', 0))
        _adaptive_halo(image, glow, _glow_key(settings, scale), cache, canceled, cataloging)
    alpha = image[..., n:] if image.shape[2] != n else None
    rgba = image.shape[2] == 4 and image.dtype == np.float32
    if encoding != 'black':
        # The correction is already decoded into our private output frame.
        # Keep its alpha intact and restore the signed part from original.
        rgb = image[..., :n]
    else:
        rgb = cv2.cvtColor(image, cv2.COLOR_RGBA2RGB) if rgba else image[..., :n].copy()
    opaque = verified or alpha is None or np.all(alpha == 1)
    if not opaque:
        visible = alpha[..., 0] > 0
        rgb[~visible] = 0  # Invisible RGB must not bleed into neighboring star halos.
    details = {'reconstructedStars': 0}
    coma = settings.get('coma', {})
    if coma.get('enabled') and coma['strength'] > 0:
        rgb, details['reconstructedStars'] = round_stars(rgb, coma, workdir, scale, cache, canceled)
    progress(.25)
    check_cancel(canceled)
    reduction = settings.get('reduction', {})
    if reduction.get('enabled'):
        amount, radius = reduction['strength'], reduction['radius']*scale
        threshold, protect = reduction['threshold'], reduction['protect']
        # One immutable source per cache (see processing_source). Only the
        # preceding shape correction and radius affect the erosion target.
        key = (radius, json.dumps(coma, sort_keys=True) if coma.get('enabled') else None)
        cached = cache.get('reduction') if cache is not None else None
        if cached and cached['key'] == key:
            lum, eroded = cached['lum'], cached['eroded']
        else:
            # A radius change invalidates erosion and its halo bound, not
            # the pre-erosion luminance of the same corrected source.
            lum = cached['lum'] if cached and cached['key'][1] == key[1] else None
            if cache is not None:
                cache.pop('reduction', None)
            cached = None
            if lum is None:
                lum = luminance(rgb)
                if n == 1:
                    # luminance(gray) aliases the RGB workspace mutated below.
                    lum = lum.copy()
            eroded = eroded_luminance(lum, radius)
            check_cancel(canceled)
            if cache is not None and lum.nbytes+eroded.nbytes <= 256*1024**2:
                cache['reduction'] = dict(key=key, lum=lum, eroded=eroded)
        reduce_rgb(rgb, lum, eroded, amount, threshold, protect, canceled, dim=reduction['dim'], bright=reduction['bright'])
        del lum, eroded, cached
    progress(.4)
    check_cancel(canceled)
    curve = settings.get('curve', {})
    if curve.get('enabled'):
        transform = _curve_transform(curve)
        def apply_curve(area):
            lum = luminance(rgb[area])
            gain = np.divide(transform(lum), lum, out=np.ones_like(lum), where=lum > 1e-12)
            rgb[area] = bounded_color(rgb[area]*gain[..., None])
        _pixel_blocks(rgb.shape, 131072, apply_curve, canceled)
    progress(.55)
    check_cancel(canceled)
    color = settings.get('color', {})
    if color.get('enabled') and n == 3:
        def apply_color(area):
            rgb[area] = adjust_color(rgb[area], color['saturation'], color['protect'])
        _pixel_blocks(rgb.shape, 131072, apply_color, canceled)
    progress(.7)
    check_cancel(canceled)
    if glow.get('enabled'):
        strength, radius = glow['strength'], glow['radius']*scale
        lower, upper = glow['lower'], glow['upper']
        softness, spread = glow['softness'], glow['spread']
        key = _glow_key(settings, scale)
        if _display:
            key = ('display', key)
        cached = cache.get('glow') if cache is not None else None
        if cached and cached['key'] == key:
            halo = cached['halo']
        else:
            if cache is not None:
                cache.pop('glow', None)
            cached = None
            # A canceled blur invalidates the halo, not the completed selection.
            # Independent blocks keep at most 4% of 25M pixels, 16 bytes each.
            selection = cache.get('glow_selection') if cache is not None and not _display else None
            if selection and selection['key'] == key[0]:
                source = _restore_glow_source(rgb, selection['blocks'], canceled)
            else:
                selected = None
                if cache is not None and not _display and rgba and rgb.shape[0]*rgb.shape[1] <= 25_000_000:
                    cache.pop('glow_selection', None)
                    selection = None
                    selected = {}
                source = glow_source(rgb, lower, upper, softness, None if opaque else alpha, canceled,
                                     selected_blocks=selected)
                if selected and all(value is not None for value in selected.values()):
                    cache['glow_selection'] = dict(key=key[0], blocks=selected)
                del selected
            halo = _diffuse(source, radius, spread, canceled, _display)
            del source
            check_cancel(canceled)
            if cache is not None:
                cache['glow'] = {'key': key, 'halo': halo}
        if _blend_box is not None and _display and verified:
            # The margin contributed to diffusion. Leave it out of the
            # pointwise blend and RGBA assembly, retaining the padded cache.
            rgb, halo = rgb[_blend_box].copy(), halo[_blend_box]
        if glow['adaptive'] and cache is not None and 'catalog' in cache:
            details['detectedStars'] = (cache['catalog'] or {}).get('count', 0)
            if cache.get('glow_selection', {}).get('key') == key[0]:
                details['selectedStars'] = cache['glow_selection']['count']
        if glow_output is None:
            apply_glow(rgb, halo, strength, canceled)
        else:
            # Screen on black. Gray stores half the signed difference, so
            # add only the positive increment inside the Linear Light group.
            glow_output.fill(0)
            apply_glow(glow_output, halo, strength, canceled)
            if encoding == 'gray':
                def increment(area):
                    glow_output[area] *= (1-rgb[area])*.5
                _pixel_blocks(rgb.shape, 131072, increment, canceled)
            np.clip(glow_output, 0, 1, out=glow_output)
    progress(.95)
    check_cancel(canceled)
    np.clip(rgb, 0, 1, out=rgb)
    if encoding != 'black':
        output = image
        def restore(area):
            src = original[area, :, :n]
            correction = np.minimum(src*2-1 if encoding == 'gray' else src, 0)
            signed = rgb[area]+correction
            encoded = (signed+1)/2 if encoding == 'gray' else signed
            output[area, :, :n] = encoded if opaque else np.where(visible[area, :, None], encoded, src)
        _pixel_blocks(image.shape, 131072, restore, canceled)
    elif opaque and (rgba or alpha is None):
        # In this case no hidden pixels or negative corrections need restoring.
        output = cv2.cvtColor(rgb, cv2.COLOR_RGB2RGBA) if rgba else rgb
    else:
        output = image.copy()
        output[..., :n] = rgb if opaque else np.where(visible[..., None], rgb, image[..., :n])
    progress(1)
    check_cancel(canceled)
    return output, details
