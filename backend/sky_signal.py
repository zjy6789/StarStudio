"""Local broadband contrast candidates. No band identification or sky synthesis."""
import cv2
import numpy as np

from .background import mask_data
from .cli_files import InvalidInput
from .sky_detail import _smooth, validate_base
from .star_processing import smooth

MODES = ('milkyway', 'nebula', 'airglow-green', 'airglow-red')


def _bands(base, mode, check):
    # Estimate structure on the same angular fraction of a frame. Work at a
    # bounded size to suppress single-pixel color noise, then edit original RGB.
    h, w = base.shape[:2]
    scale = min(1., 1920/max(h, w))
    size = max(1, round(w*scale)), max(1, round(h*scale))
    low = cv2.resize(base, size, interpolation=cv2.INTER_AREA)
    r, g, b = cv2.split(low)[:3]
    luma = r*.2126+g*.7152+b*.0722
    valid = (smooth((luma-.018)/.08) * smooth((.92-np.maximum(np.maximum(r, g), b))/.19))
    side = max(280, min(size))
    if mode == 'milkyway':
        fine = _smooth(luma, max(1.4, side*.002), valid)
        check()
        middle = _smooth(luma, max(5., side*.012), valid)
        check()
        signal = .52*(fine-middle) + middle-_smooth(luma, side*.075, valid)
        # Ignore detail at the measured field noise floor.
        noise = np.median(np.abs((luma-fine)[::3, ::3]))
        signal *= smooth((np.abs(signal)-max(.0012, .7*noise))/max(.004, float(noise)))
        signal *= np.divide(1., np.maximum(.17, fine))
        return .17*np.tanh(signal/.23), valid
    # Local color excess must be present against BOTH other channels.
    # Ratios suppress achromatic structures under an overall color cast.
    target, a, b = (g, r, b) if mode == 'airglow-green' else (r, g, b)
    narrow, wide = ((.005, .069) if mode == 'nebula' else (.018, .14))
    def contrast(other):
        diff = (target-other)/np.maximum(target+other, .16)
        local = _smooth(diff, max(1.75, side*narrow), valid)
        check()
        trend = _smooth(diff, side*wide, valid)
        check()
        residual = local-trend
        noise = np.median(np.abs((diff-local)[::3, ::3]))
        floor = max(.004, float(noise)*.45)
        return residual*smooth((residual-floor)/max(.012, floor))
    signal = np.minimum(contrast(a), contrast(b))
    # A very bright point or a black frame edge must not originate a halo.
    signal *= smooth((_smooth(valid, max(1.75, side*narrow), np.ones_like(valid))-.62)/.36)
    return .18*np.tanh(signal/.095), valid


def local_enhance(base, mode, strength, *, protection=None, canceled=lambda: False, progress=lambda x: None):
    def check():
        if canceled():
            raise InterruptedError('云气增强已取消。')
    check()
    validate_base(base, strength)
    if mode not in MODES or min(base.shape[:2]) < 128:
        raise InvalidInput('请选择有效的云气模式，底图短边至少 128 像素。')
    h, w = base.shape[:2]
    protect = mask_data(protection, (h, w))
    progress(.1)
    signal, valid = _bands(base, mode, check)
    check()
    progress(.55)
    signal *= valid
    signal = cv2.resize(signal, (w, h), interpolation=cv2.INTER_LINEAR)
    mask = np.empty((h, w), 'f4')
    out = base.copy()
    channel = 1 if mode == 'airglow-green' else 0
    for y in range(0, h, 128):
        check()
        rows = slice(y, y+128)
        rgb = out[rows, :, :3]
        peak = rgb.max(axis=2)
        gain = signal[rows]
        gain *= smooth((peak-.02)/.08)*smooth((.96-peak)/.18)
        if protect is not None:
            gain *= 1-protect[rows]
        mask[rows] = np.minimum(1., np.abs(gain)/.07)
        if mode == 'milkyway':
            rgb *= (1+gain*strength)[..., None]
        else:
            # A bounded boost proportional to recorded light, never a fixed tint.
            rgb[..., channel] += strength*gain*np.minimum(rgb[..., channel], 1-peak)
        progress(.55+.45*min(1, (y+128)/h))
    check()
    return out, mask, dict(mode=mode, coverage=round(float(np.mean(mask > .05)), 6),
                           protected=protect is not None, spectralIdentification=False)
