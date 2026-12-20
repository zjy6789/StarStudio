"""Register starless references and transfer spatially verified sky detail."""
from contextlib import contextmanager
from pathlib import Path

import cv2
import numpy as np
import tifffile

from .cli_files import InvalidInput, TIFF, star_input
from .linear_preparation import fingerprint
from .background import mask_data
from .star_processing import encode16, smooth


ALIGN_ERROR = '无法可靠确认无星图配准。请优先选可见的无星底图（如 _starless），核对参考图是否为同一天区及裁切范围。'


def linear_light_bands(base, role, field):
    """One full-strength RGB16 adjustment. Photoshop Linear Light adds 2*RGB-1."""
    for y in range(0, len(base), 128):
        rows = slice(y, y+128)
        rgb = base[rows, :, :3]
        if role in ('structure', 'texture'):
            light = .5 + .5*field[rows, :, None]*rgb
        elif field.ndim == 3:
            light = .5 + .5*field[rows]
        else:
            light = np.full(rgb.shape, .5, 'f4')
            light[..., 1 if role == 'airglow-green' else 0] += .5*field[rows]
        yield y, encode16(light)


def _features(mono, scale):
    # Contrast-normalized SIFT tolerates different stretches and sky gradients.
    small = cv2.resize(mono, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    mask = cv2.erode((small > .012).astype('u1'), np.ones((21, 21), 'u1'))
    small = cv2.GaussianBlur(small, (0, 0), .85)
    small -= cv2.GaussianBlur(small, (0, 0), 9.)
    small /= np.sqrt(cv2.GaussianBlur(small**2, (0, 0), 7.)+.001**2)
    gray = np.clip(small*39+127, 0, 255).astype('u1')
    keys, desc = cv2.SIFT_create(nfeatures=10000, contrastThreshold=.032, edgeThreshold=8).detectAndCompute(gray, mask)
    if len(keys) < 12:
        raise InvalidInput(ALIGN_ERROR)
    return np.array([k.pt for k in keys])/scale, desc


def _estimate(base, signal, check, max_side):
    # Keep a power-of-two sampling grid and bound descriptor memory.
    side = max(*base.shape, *signal.shape)
    scale = .5**max(0, int(np.ceil(np.log2(side/max_side))))
    a, left = _features(base, scale)
    check()
    b, right = _features(signal, scale)
    check()
    matches = cv2.BFMatcher(cv2.NORM_L2).knnMatch(left, right, k=2)
    good = [(a[m.queryIdx], b[m.trainIdx]) for m, n in matches if m.distance < .86*n.distance]
    if len(good) < 12:
        raise InvalidInput(ALIGN_ERROR)
    x, y = np.asarray(good).transpose(1, 0, 2)
    # Map target to reference, never resample the photographer's base layer.
    matrix, keep = cv2.findHomography(x, y, cv2.RANSAC, max(2., 1.25/scale), maxIters=8000, confidence=.999)
    if matrix is None or np.unique(x[keep.ravel() != 0], axis=0).shape[0] < 10:
        raise InvalidInput(ALIGN_ERROR)
    return matrix


def _warp(signal, matrix, shape):
    h, w = shape
    corners = np.array([[0, 0], [w, 0], [w, h], [0, h]], 'f4')
    if not np.isfinite(matrix).all() or np.min(corners@matrix[2, :2]+matrix[2, 2]) < .5:
        raise InvalidInput(ALIGN_ERROR)
    edges = cv2.perspectiveTransform(corners[None], matrix)[0]
    ratios = np.linalg.norm(edges-np.roll(edges, -1, axis=0), axis=1)/[w, h, w, h]
    if (not cv2.isContourConvex(edges) or cv2.contourArea(edges, oriented=True) <= 0
            or np.min(ratios) < .65 or np.max(ratios) > 1.55):
        raise InvalidInput(ALIGN_ERROR)
    return cv2.warpPerspective(signal, matrix, (w, h), flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP)


def _regions(base, signal, check, verify=False):
    """Measure local shifts on unscaled high-pass patches, including the edges."""
    h, w = base.shape
    size = min(512, 2**int(np.log2(min(h, w)//3)))
    if verify:
        size = size*3//4
    # The verification lattice differs from the one used to fit the correction.
    nx, ny = min(16, w//size), min(12, h//size)
    win = cv2.createHanningWindow((size, size), cv2.CV_32F)
    seen = 0
    shifts = []
    for j in range(ny):
        check()
        for i in range(nx):
            x, y = int((i+.5)*w/nx), int((j+.5)*h/ny)
            r = size//2
            area = np.s_[y-r:y+r, x-r:x+r]
            if np.count_nonzero(signal[area] > .003) < size*size*.65:
                continue
            seen += 1
            a, b = [cv2.GaussianBlur(p[area], (0, 0), 1.3) -
                    cv2.GaussianBlur(p[area], (0, 0), 8.) for p in (base, signal)]
            if min(a.std(), b.std()) < .00005:
                continue
            (dx, dy), power = cv2.phaseCorrelate(a*win, b*win)
            if not (power > .12 and np.hypot(dx, dy) < min(40, size/4)):
                continue
            # Phase alone can mistake repeating structures for an alignment.
            mx, my = int(round(dx)), int(round(dy))
            pad = max(4, abs(mx), abs(my))
            end = size-pad
            score = cv2.matchTemplate(a[pad:end, pad:end], b[pad+my:end+my, pad+mx:end+mx],
                                      cv2.TM_CCOEFF_NORMED)[0, 0]
            if score >= .24:
                shifts.append((x, y, dx, dy, i, j))
    if len(shifts) < max(6, seen*.52, nx*ny*.28):
        raise InvalidInput(ALIGN_ERROR)
    return np.array(shifts), (ny, nx)


def _verify(base, aligned, check):
    samples, grid = _regions(base, aligned, check, verify=True)
    error = np.linalg.norm(samples[:, 2:4], axis=1)
    good = error < .8
    matched = samples[good]
    if (len(matched) < max(6, .85*len(error)) or np.median(error) > .45 or
            np.any(np.ptp(matched[:, :2], axis=0) < np.array(base.shape[::-1])*.4)):
        raise InvalidInput(ALIGN_ERROR)
    mask = np.zeros(grid, 'f4')
    mask[matched[:, 5].astype(int), matched[:, 4].astype(int)] = 1
    stats = dict(verifiedRegions=len(matched), totalRegions=int(mask.size),
                 medianResidualPx=round(float(np.median(error)), 4),
                 p90ResidualPx=round(float(np.quantile(error, .9)), 4))
    return mask, stats


def _register(base, signal, auto, check):
    if base.shape == signal.shape:
        try:
            mask, stats = _verify(base, signal, check)
            return signal, mask, dict(stats, alignment='verified')
        except InvalidInput:
            if not auto:
                raise
    elif not auto:
        raise InvalidInput('无星图尺寸不同。请先配准，或启用自动配准。')
    if max(*base.shape, *signal.shape) >= 32767:
        raise InvalidInput('自动配准要求两边尺寸小于 32767 像素。请先在外部对齐。')
    try:
        return _fit(base, signal, check, 1536)
    except InvalidInput:
        check()
    # Bright stars on a composite can dominate both SIFT and local correlation
    # when the Siril image is starless. Clip positive outliers only on a scratch
    # luminance plane. Fit coarser features but keep both full-size checks.
    for _ in range(2):
        ceiling = cv2.GaussianBlur(base, (0, 0), 6.)
        ceiling += .005
        np.minimum(base, ceiling, out=ceiling)
        base = ceiling
        check()
    aligned, mask, stats = _fit(base, signal, check, 768)
    return aligned, mask, dict(stats, starSuppressed=True)


def _fit(base, signal, check, max_side):
    matrix = _estimate(base, signal, check, max_side)
    check()
    aligned = _warp(signal, matrix, base.shape)
    samples, _ = _regions(base, aligned, check)
    points = samples[:, :2]
    adjust, keep = cv2.findHomography(points, points+samples[:, 2:4], cv2.RANSAC, 1.25,
                                      maxIters=4000, confidence=.999)
    if adjust is None or keep.sum() < max(6, len(points)*.75):
        raise InvalidInput(ALIGN_ERROR)
    matrix = matrix@adjust
    matrix /= matrix[2, 2]
    del aligned
    # Compose both fits and sample the original reference only once.
    aligned = _warp(signal, matrix, base.shape)
    mask, stats = _verify(base, aligned, check)
    return aligned, mask, dict(stats, alignment='registered', targetToReference=matrix.tolist())


def _smooth(image, sigma, valid):
    """Normalized blur at reduced scale so cropped black borders cannot darken a halo."""
    h, w = image.shape
    factor = max(1, int(sigma/3))
    size = w//factor, h//factor
    def low(a):
        if factor > 1:
            a = cv2.resize(a, size, interpolation=cv2.INTER_AREA)
        return cv2.GaussianBlur(a, (0, 0), sigma/factor)
    numerator = low(image*valid)
    denominator = low(valid)
    np.divide(numerator, np.maximum(denominator, 1e-5), out=numerator)
    return cv2.resize(numerator, (w, h), interpolation=cv2.INTER_CUBIC) if factor > 1 else numerator


def _limit_protected(fields, reference, check):
    """Dropping foreground samples must not create contrast at the mask edge."""
    for y in range(0, len(next(iter(fields.values()))), 128):
        check()
        rows = slice(y, y+128)
        for key, band in fields.items():
            limit = reference[key][rows]
            np.clip(band[rows], np.minimum(limit, 0), np.maximum(limit, 0), out=band[rows])
        if 'structure' in fields:
            # Opposite signs may cancel in the original composite. Reduce
            # only the dominant band when exclusion breaks that cancellation.
            a, b = fields['structure'][rows], fields['texture'][rows]
            limit = reference['structure'][rows]+reference['texture'][rows]
            total = a+b
            excess = total-np.clip(total, np.minimum(limit, 0), np.maximum(limit, 0))
            dominant = np.abs(a) >= np.abs(b)
            np.subtract(a, excess, out=a, where=dominant)
            np.subtract(b, excess, out=b, where=~dominant)


def _detail_fields(signal, valid, sample, check):
    h, w = signal.shape
    # The two historic field edits used 3, 16 and 125–139 px at half of
    # 6064 × 4040. Scale by frame size, with a noise floor for small crops.
    side = min(h, w)
    radius = max(12., side*.008)
    clean = np.minimum(signal, _smooth(signal, radius*.56, valid)+.023)
    fine = _smooth(clean, max(2., side*.0015), valid)
    check()
    middle = _smooth(clean, radius, valid)
    fine -= middle
    check()
    middle -= _smooth(clean, max(60., side*.065), valid)
    del clean
    check()
    for field, amount, floor in [(fine, .042, .5), (middle, .09, .12)]:
        subset = field[::4, ::4][sample]
        q = float(np.quantile(np.abs(subset), .9))
        if q < .0001:
            field.fill(0)
            continue
        scale = max(.01, q)
        noise = float(np.median(np.abs(subset)))*floor
        # Bound contributions from bright cores and residual point sources.
        for y in range(0, h, 192):
            check()
            part = field[y:y+192]
            part *= np.maximum(0, 1-noise/np.maximum(np.abs(part), 1e-8))
            part[:] = amount*np.tanh(part/scale)
        field -= float(np.mean(field[::4, ::4][sample]))
    return dict(structure=middle, texture=fine)


def reference_support(signal, mask):
    h, w = signal.shape
    valid = ((signal > .003) & (signal < .98)).astype('f4')
    coverage = None
    if mask.min() < 1:
        coverage = cv2.resize(mask, (w, h), interpolation=cv2.INTER_NEAREST).astype('u1')
        valid *= coverage
    # Keep the former six-pixel safety margin even on the diagonal. A
    # blurred hard erosion still jumped to >60% next to isolated black pixels.
    margin = cv2.distanceTransform(valid.astype('u1'), cv2.DIST_L2, 5)
    margin -= 8.5
    margin /= 18
    np.clip(margin, 0, 1, out=margin)
    margin *= margin*(3-2*margin)
    # No contribution across a clipped or out-of-frame edge. Fade unreliable
    # areas, and downweight the finest scale near the local noise floor.
    if coverage is not None:
        fade = cv2.distanceTransform(coverage, cv2.DIST_L2, 3)
        fade = np.minimum(fade/min(96, .35*w/mask.shape[1]), 1.)
        margin *= fade*fade*(3-2*fade)
        del coverage, fade
    if not (margin[::4, ::4] > .75).any():
        raise InvalidInput(ALIGN_ERROR)
    return valid, margin


def protect_cores(base, margin):
    mono = cv2.cvtColor(base, cv2.COLOR_RGB2GRAY)
    mono -= _smooth(mono, max(3., min(mono.shape)*.0025), np.ones_like(mono))
    margin *= 1-smooth((mono-.02)/.09)


def terrain_distance(luma):
    """Distance above a sustained dark skyline, in frame heights. No skyline is OK."""
    h, w = luma.shape
    step = max(2, round(h*.018))
    blurred = cv2.GaussianBlur(luma, (0,0), max(1., step*.37))
    above = blurred[:-2*step]
    drop = above-blurred[2*step:] > np.maximum(.085, above*.24)
    drop[:h//3] = False
    # A single star or thin dark lane should not hide everything below it.
    horizontal = np.ones((2, max(3,round(w*.012))), 'u1')
    edge = cv2.morphologyEx(drop.astype('u1'), cv2.MORPH_OPEN, horizontal)
    found = edge.any(axis=0)
    if found.mean() < .075:
        return None
    top = edge.argmax(axis=0)
    below = top+2*step
    columns = np.arange(w)
    tail = np.cumsum(blurred[::-1],axis=0)[::-1]
    found &= tail[below,columns]/(h-below) < .85*blurred[top,columns]
    if found.mean() < .075:
        return None
    sky = np.arange(h)[:,None] < np.where(found,top+step,h)
    return cv2.distanceTransform(sky.astype('u1'),cv2.DIST_L2,5)/h


def _fade_horizon(base, margin):
    h, w = margin.shape
    scale = min(1., 1280/max(h,w))
    small = cv2.resize(base,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA)
    luma = cv2.cvtColor(small,cv2.COLOR_RGB2GRAY)
    distance = terrain_distance(luma)
    if distance is None:
        return
    # Valleys can contain only sky and a broad light dome. Fade that rise
    # without inferring a horizon from a bright Milky Way in a sky-only frame.
    n = len(luma)
    broad = _smooth(luma, n*.028, np.ones_like(luma))
    rise = broad-np.median(broad[int(n*.35):int(n*.50)])
    low = smooth((np.arange(n,dtype='f4')[:,None]/n-.665)/.12)
    weight = smooth((distance-.012)/.085)*(1-low*smooth((rise-.07)/.06))
    margin *= cv2.resize(weight,(w,h),interpolation=cv2.INTER_LINEAR)


def _transfer(base, signal, mask, strength, check, layers, protection):
    # Use neither the stretched image's DC component nor its chroma.
    h, w = signal.shape
    valid, margin = reference_support(signal, mask)
    sample = margin[::4, ::4] > .75
    fields = _detail_fields(signal, valid, sample, check)
    if protection is not None:
        if protection.max() != protection.min():
            # Reuse the same registration and geometric support. Constrain
            # each band and their composite before applying the feather once.
            valid *= 1-protection
            usable = sample & (protection[::4, ::4] < 1)
            masked = _detail_fields(signal, valid, usable if usable.any() else sample, check)
            _limit_protected(masked, fields, check)
            fields = masked
        margin *= 1-protection
    del valid
    middle, fine = fields['structure'], fields['texture']
    # Keep local bright cores on the target out of both frequency bands.
    protect_cores(base, margin)
    _fade_horizon(base, margin)
    result = base.copy()
    for y in range(0, h, 128):
        check()
        pixel = result[y:y+128, :, :3]
        peak = np.max(pixel, axis=2)
        keep = margin[y:y+128]*np.clip((1-peak)*4, 0, 1)*np.clip(peak/.08, 0, 1)
        middle[y:y+128] *= keep
        fine[y:y+128] *= keep
        pixel *= (1+strength*(middle[y:y+128]+fine[y:y+128]))[..., None]
    if layers is not None:
        layers.update(fields)
    return result


def validate_base(base, strength):
    if not isinstance(strength, (int, float)) or isinstance(strength, bool) or not 0 <= strength <= 1:
        raise InvalidInput('云气强度需要在 0 到 1 之间。')
    if (base.ndim != 3 or base.shape[2] not in (3, 4) or base.dtype != np.float32 or
            (base.shape[2] == 4 and not np.all(base[..., 3] == 1))):
        raise InvalidInput('请选择完全不透明的 RGB 无星底图。')
    if not (0 <= base.min() and base.max() <= 1):
        raise InvalidInput('需要已显影的 0 到 1 范围无星底图。')


def align_reference(base, source, auto_align, check):
    if not isinstance(auto_align, bool):
        raise InvalidInput('自动配准必须为开关。')
    if source.dtype != np.uint16 or source.ndim != 3 or source.shape[2] != 3:
        raise InvalidInput('参考图需要 16 位 RGB 无星 TIFF。')
    if min(*base.shape[:2], *source.shape[:2]) < 192:
        raise InvalidInput('图像太小，无法可靠配准。短边至少需要 192 像素。')
    # Registration always uses luminance. Never assign the reference ICC to the target.
    mono = cv2.cvtColor(base, cv2.COLOR_RGB2GRAY)
    signal = np.empty(source.shape[:2], 'f4')
    for y in range(0, len(signal), 256):
        check()
        band = source[y:y+256].astype('f4')/65535
        signal[y:y+256] = cv2.cvtColor(band, cv2.COLOR_RGB2GRAY)
    return _register(mono, signal, auto_align, check)


def enhance(base, source, strength, *, auto_align=False, layers=None, protection=None,
            canceled=lambda: False, progress=lambda x: None):
    def check():
        if canceled():
            raise InterruptedError('云气增强已取消。')
    check()
    validate_base(base, strength)
    protect = mask_data(protection, base.shape[:2])
    progress(.1)
    aligned, mask, report = align_reference(base, source, auto_align, check)
    progress(.6)
    result = _transfer(base, aligned, mask, strength, check, layers, protect)
    check()
    progress(1.)
    return result, report


@contextmanager
def reference_tiff(path):
    path = Path(path)
    if path.suffix.lower() not in TIFF or not path.is_file():
        raise InvalidInput('请重新选择 Siril 导出的 16 位无星 TIFF。')
    before = fingerprint(path)
    try:
        with star_input(path, allow_untagged=True) as (data, _, meta):
            yield data, meta
    except (tifffile.TiffFileError, IndexError, KeyError) as exc:
        raise InvalidInput('读不到有效的 16 位无星 TIFF。') from exc
    if fingerprint(path) != before:
        raise InvalidInput('参考图在处理时发生变化。请重新选择文件。')
