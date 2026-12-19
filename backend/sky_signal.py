"""Local broadband contrast candidates. No band identification or sky synthesis."""
import cv2
import numpy as np

from .background import mask_data
from .cli_files import InvalidInput, LOCAL_MODES
from .sky_detail import _limit_protected, _smooth, validate_base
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
    # Local color excess must be present against BOTH other channels.
    # Ratios suppress achromatic structures under an overall color cast.
    target, a, b = (g, r, b) if mode == 'airglow-green' else (r, g, b)
    narrow, wide = ((.005, .069) if mode == 'nebula' else (.018, .14))
    # Exclude unresolved, strongly colored flashes from BOTH filters. Masking
    # just the core after smoothing leaves a bright colored ring around it.
    chroma = target-np.maximum(a,b)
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
    del chroma, spot, seeds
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
    mask = np.empty((h, w), 'f4')
    out = base.copy()
    channel = 1 if mode == 'airglow-green' else 0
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
            fields[mode][rows] *= np.minimum(rgb[..., channel], 1-peak)
            rgb[..., channel] += strength*fields[mode][rows]
        progress(.55+.45*min(1, (y+128)/h))
    check()
    if layers is not None:
        layers.update(fields)
    return out, mask, dict(mode=mode, coverage=round(float(np.mean(mask > .05)), 6),
                           protected=protect is not None, spectralIdentification=False)
