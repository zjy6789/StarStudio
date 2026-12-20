"""Local broadband contrast candidates. No band identification or sky synthesis."""
import cv2
import numpy as np

from .background import mask_data
from .cli_files import InvalidInput, LOCAL_MODES
from .sky_detail import (_limit_protected, _smooth, _warp, align_reference, enhance,
                         protect_cores, reference_support, terrain_distance, validate_base)
from .star_processing import smooth


def _bands(base, mode, check, protect):
    # Estimate structure on the same angular fraction of a frame. Work at a
    # bounded size to suppress single-pixel color noise, then edit original RGB.
    h, w = base.shape[:2]
    scale = min(1., 1920/max(h, w))
    size = max(1, round(w*scale)), max(1, round(h*scale))
    low = cv2.resize(base, size, interpolation=cv2.INTER_AREA)
    r, g, b = cv2.split(low)[:3]
    luma = r*.2126+g*.7152+b*.0722
    valid = (smooth((luma-.018)/.08) * smooth((.92-np.maximum(np.maximum(r, g), b))/.19))
    # Exclude foreground from neighborhood estimates, including mixed
    # downsampled pixels. Apply feathering once at full resolution below.
    off = None
    if protect is not None:
        off = cv2.resize((protect==1).astype('f4'), size, interpolation=cv2.INTER_AREA) > 0
        valid[off] = 0
    def noise_level(residual):
        samples = residual[::3,::3]
        if off is not None:
            samples = samples[~off[::3,::3]]
        return float(np.median(np.abs(samples))) if samples.size else 0.
    side = max(280, min(size))
    if mode == 'milkyway':
        small, medium, large = max(1.4, side*.002), max(5., side*.012), side*.075
        fine = _smooth(luma, small, valid)
        check()
        middle = _smooth(luma, medium, valid)
        check()
        wide = middle-_smooth(luma, large, valid)
        # Estimate pixel noise robustly, then propagate its variance through
        # each difference of two normalized 2D Gaussian kernels. Gate local
        # energy, not single pixels, so a faint dust lane remains connected.
        sigma = noise_level(luma-fine)/.67449
        def limit(field, a, b, cap, gain):
            check()
            power = _smooth(field*field, max(4., 3*a), valid)
            noise = sigma**2*(.25/a**2+.25/b**2-1/(a*a+b*b))/np.pi
            field *= gain*np.maximum(0, 1-max(6e-7, 1.22*noise)/np.maximum(power, 1e-10))
            return cap*np.tanh(field/(np.maximum(.17, fine)*cap*1.35))
        return {'structure': limit(wide, medium, large, .125, 1.),
                'texture': limit(fine-middle, small, medium, .045, .52)}, valid
    if mode == 'airglow-green':
        # Broad airglow can be weaker than the blue continuum and wider than
        # a local background filter. Estimate only the common upper-sky cast.
        distance = terrain_distance(luma)
        if distance is not None:
            valid *= smooth((distance-.007)/.033)
        _exclude_flashes(g-np.maximum(r,b), valid, side, off)
        clean = np.minimum(low[:,:,:3], cv2.GaussianBlur(low[:,:,:3], (0,0), side*.004)+4/255)
        check()
        color = clean[...,1]-(clean[...,0]+clean[...,2])*.5
        top = len(color)//3
        ratio = color[:top]/np.maximum(.08,clean[:top,:,1])
        samples = ratio[valid[:top]>.5]
        cast = max(0.,float(np.median(samples))) if samples.size else 0.
        color -= cast*clean[...,1]
        excess = _smooth(color,side*.014,valid)
        delta = np.clip(excess-.35/255,0,10/255)
        height = np.arange(len(color),dtype='f4')[:,None]/len(color)
        delta *= smooth(delta/(3/255))*smooth((height-.24)/.315)
        # Retain distinct high-altitude patches, but don't amplify a very
        # broad green cast at the zenith merely because low sky is greener.
        contrast = excess-_smooth(excess,side*.09,valid)
        patch = np.clip(contrast-.016,0,10/255)*smooth((excess-.008)/.012)
        return {mode: np.maximum(delta,patch)}, valid
    # Local color excess must be present against BOTH other channels.
    # Ratios suppress achromatic structures under an overall color cast.
    target, a = r, g
    narrow, wide = ((.005, .069) if mode == 'nebula' else (.018, .14))
    _exclude_flashes(target-np.maximum(a,b), valid, side, off)
    def contrast(other):
        diff = (target-other)/np.maximum(target+other, .16)
        local = _smooth(diff, max(1.75, side*narrow), valid)
        check()
        trend = _smooth(diff, side*wide, valid)
        check()
        residual = local-trend
        noise = noise_level(diff-local)
        floor = max(.004, float(noise)*.45)
        return residual*smooth((residual-floor)/max(.012, floor))
    signal = np.minimum(contrast(a), contrast(b))
    # A very bright point or a black frame edge must not originate a halo.
    signal *= smooth((_smooth(valid, max(1.75, side*narrow), np.ones_like(valid))-.62)/.36)
    return {mode: .18*np.tanh(signal/.095)}, valid


def _exclude_flashes(chroma, valid, side, off):
    # Exclude unresolved, strongly colored flashes from BOTH filters. Masking
    # just the core after smoothing leaves a bright colored ring around it.
    if off is not None:
        chroma[off] = 0
    spot = cv2.GaussianBlur(chroma, (0,0), .8)
    spot -= cv2.GaussianBlur(chroma, (0,0), max(2., side*.0035))
    cutoff = max(.095, 9*float(np.median(np.abs(spot[::3,::3]))))
    seeds = (spot > cutoff) & (chroma > .06)
    if seeds.any():
        distance = cv2.distanceTransform((~seeds).astype('u1'), cv2.DIST_L2, 5)
        reach = max(3., side*.005)
        valid *= smooth((distance-reach)/reach)


def _registered_rgb(source, aligned, matrix):
    """Use linear samples only for false clipping inside a valid source patch."""
    rgb = _warp(source, matrix, aligned.shape)
    clipped = (aligned <= .003) | (aligned >= .98)
    if not clipped.any():
        return rgb
    # Cubic interpolation can overshoot the measured range. Check the
    # original luminance around the whole kernel before relaxing protection.
    mono = cv2.cvtColor(source, cv2.COLOR_RGB2GRAY)
    safe = cv2.erode(((mono > .003*65535) & (mono < .98*65535)).astype('u1'),
                     np.ones((13,13),'u1'), borderType=cv2.BORDER_CONSTANT, borderValue=0)
    checked = cv2.warpPerspective(safe, matrix, aligned.shape[::-1],
                                  flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP)
    y, x = np.nonzero(clipped & checked)
    del mono, safe, checked, clipped
    for i in range(0, len(x), 16384):
        at = y[i:i+16384], x[i:i+16384]
        points = np.column_stack(at[::-1]).astype('f4')[None]
        coords = cv2.perspectiveTransform(points, matrix)
        samples = cv2.remap(source, coords, None, cv2.INTER_LINEAR)
        rgb[at] = samples[0]
        aligned[at] = cv2.cvtColor(samples, cv2.COLOR_RGB2GRAY)[0]/65535
    return rgb


def _reference_color(source, mode, report, valid, protection, check, *, original_shape=None):
    # Half size on a 24 MP frame, as in the original Orion and Polaris edits.
    h, w = valid.shape
    scale = min(1., 3072/max(h, w), max(.5, 640/min(h, w)))
    size = max(1, round(w*scale)), max(1, round(h*scale))
    side = min(size)
    edge = None
    if 'targetToReference' in report:
        matrix = np.asarray(report['targetToReference'])
        # A stretched TIFF can contain a colored stacking rim. Fade only
        # where its actual footprint ends inside the target, not at every
        # dark pixel, user selection or edge of an already aligned crop.
        footprint = cv2.warpPerspective(np.ones(original_shape or source.shape[:2],'u1'),
            matrix @ np.diag([w/size[0], h/size[1], 1.]), size,
            flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP)
        if not footprint.all():
            distance = cv2.distanceTransform(footprint, cv2.DIST_L2, 5)
            edge = smooth((distance/side-.01)/.05)
            del distance
        del footprint
    check()
    low = cv2.resize(source, size, interpolation=cv2.INTER_AREA).astype('f4')/65535
    r, g, b = cv2.split(low)
    del low, source
    green = mode == 'airglow-green'
    target, other = (g, r) if green else (r, g)
    valid = (cv2.resize(valid, size, interpolation=cv2.INTER_AREA) >= .999).astype('f4')
    valid *= 1-smooth((np.maximum(np.maximum(r,g),b)-.8)/.16)
    # Stretched TIFFs can have single-pixel chroma noise above the lamp
    # threshold. Only coherent compact peaks should exclude a neighborhood.
    flashes = cv2.GaussianBlur(target-np.maximum(other,b), (0,0), 1.35)
    _exclude_flashes(flashes, valid, side, valid==0)
    if mode == 'nebula':
        # In Orion, blue continuum can mask a genuine local red-green excess.
        color = r-g
        narrow, wide, floor, cap = .003, .043, .006, .1
    else:
        # Measure broad green or red excess, without baking in the horizon of
        # a specific photograph or transferring the reference's overall tint.
        color = target-(other+b)*.5
        narrow, wide, floor, cap = .014, .14, .35/255, 10/255
    def estimate(weights):
        local = _smooth(color, max(1.75, side*narrow), weights)
        check()
        excess = local-_smooth(local, max(10., side*wide), weights)
        check()
        delta = np.clip(excess-floor, 0, cap)
        if mode != 'nebula':
            delta *= smooth(delta/(3/255))
        return delta*weights
    field = estimate(valid)
    if protection is not None and protection.max() == 1 and protection.min() < 1:
        excluded = cv2.resize((protection==1).astype('f4'), size, interpolation=cv2.INTER_AREA)
        valid[excluded>0] = 0
        np.minimum(field, estimate(valid), out=field)
    if edge is not None:
        field *= edge
    return cv2.resize(field, (w,h), interpolation=cv2.INTER_LINEAR)


def reference_enhance(base, source, mode, strength, *, auto_align=False, protection=None,
                      layers=None, canceled=lambda: False, progress=lambda x: None):
    if mode in ('milkyway', 'siril'):
        result, alignment = enhance(base, source, strength, auto_align=auto_align, protection=protection,
                                    layers=layers, canceled=canceled, progress=progress)
        return result, None, dict(alignment=alignment)
    if mode not in LOCAL_MODES:
        raise InvalidInput('请选择有效的云气增强内容。')
    def check():
        if canceled():
            raise InterruptedError('云气增强已取消。')
    check()
    validate_base(base, strength)
    protect = mask_data(protection, base.shape[:2])
    progress(.1)
    aligned, mask, stats = align_reference(base, source, auto_align, check)
    check()
    progress(.55)
    shape = source.shape[:2]
    if 'targetToReference' in stats:
        source = _registered_rgb(source, aligned, np.asarray(stats['targetToReference']))
        check()
    valid, margin = reference_support(aligned, mask)
    del aligned
    field = _reference_color(source, mode, stats, valid, protect, check, original_shape=shape)
    del valid, source
    protect_cores(base, margin)
    field *= margin
    del margin
    result, field, signal = _apply_color(base, field, mode, strength, protect, layers, check, progress)
    signal['source'] = 'reference'
    return result, field, dict(alignment=stats, signal=signal)


def _apply_color(base, field, mode, strength, protect, layers, check, progress):
    # Independent, full-strength Linear Light corrections. Preserve channel
    # ratios at highlights by bounding the common amount before splitting.
    tint = np.array({'nebula': (.53,.08,.15), 'airglow-green': (-.43,2.05,.11),
                     'airglow-red': (2.05,0,0)}[mode], 'f4')
    result = base.copy()
    layer = np.empty((*base.shape[:2],3),'f4') if layers is not None else None
    for y in range(0,len(base),128):
        check()
        rows = slice(y,y+128)
        rgb = result[rows,:,:3]
        amount = field[rows]
        amount *= smooth((rgb.max(axis=2)-.02)/.08)
        for k, gain in enumerate(tint):
            if gain:
                bound = (1-rgb[...,k])/gain if gain>0 else rgb[...,k]/-gain
                np.minimum(amount, bound, out=amount)
        delta = amount[...,None]*tint
        # Bound color and the scope independently before feathering, so a
        # half selection always receives at most half of each full result.
        amount[:] = np.minimum(amount*(tint.max()/.025),1.)
        if protect is not None:
            delta *= 1-protect[rows,:,None]
            amount *= 1-protect[rows]
        if layer is not None:
            layer[rows] = delta
        rgb += strength*delta
        progress(.8+.2*min(1, (y+128)/len(base)))
    if layers is not None:
        layers[mode] = layer
    signal = dict(mode=mode, coverage=round(float(np.mean(field>.05)),6),
                  protected=protect is not None, spectralIdentification=False)
    check()
    return result, field, signal


def local_enhance(base, mode, strength, *, protection=None, layers=None, canceled=lambda: False, progress=lambda x: None):
    def check():
        if canceled():
            raise InterruptedError('云气增强已取消。')
    check()
    validate_base(base, strength)
    if mode not in LOCAL_MODES or min(base.shape[:2]) < 128:
        raise InvalidInput('请选择有效的云气模式，底图短边至少 128 像素。')
    h, w = base.shape[:2]
    protect = mask_data(protection, (h, w))
    progress(.1)
    def estimate(excluded):
        fields, valid = _bands(base, mode, check, excluded)
        check()
        for key, signal in fields.items():
            signal *= valid
            fields[key] = cv2.resize(signal, (w, h), interpolation=cv2.INTER_LINEAR)
        return fields
    fields = estimate(protect)
    # Only fully excluded samples change the neighborhood estimates.
    if protect is not None and protect.max() == 1 and protect.min() < 1:
        _limit_protected(fields, estimate(None), check)
    progress(.55)
    if mode == 'airglow-green':
        # Use the same RGB tint as reference mode. The original low-sky
        # edit encoded its full correction at 76% layer opacity.
        amount = fields[mode]
        amount /= .76
        protect_cores(base, amount)
        return _apply_color(base, amount, mode, strength, protect, layers, check, progress)
    mask = np.empty((h, w), 'f4')
    out = base.copy()
    for y in range(0, h, 128):
        check()
        rows = slice(y, y+128)
        rgb = out[rows, :, :3]
        peak = rgb.max(axis=2)
        keep = smooth((peak-.02)/.08)*smooth((.96-peak)/.18)
        if protect is not None:
            keep *= 1-protect[rows]
        for field in fields.values():
            field[rows] *= keep
        mask[rows] = np.minimum(1., sum(np.abs(a[rows]) for a in fields.values())/.07)
        if mode == 'milkyway':
            rgb *= (1+(fields['structure'][rows]+fields['texture'][rows])*strength)[..., None]
        else:
            # A bounded boost proportional to recorded light, never a fixed tint.
            fields[mode][rows] *= np.minimum(rgb[..., 0], 1-peak)
            rgb[..., 0] += strength*fields[mode][rows]
        progress(.55+.45*min(1, (y+128)/h))
    check()
    if layers is not None:
        layers.update(fields)
    return out, mask, dict(mode=mode, coverage=round(float(np.mean(mask > .05)), 6),
                           protected=protect is not None, spectralIdentification=False)
