"""Estimate small tripod motion from a user-defined ground band only."""
import cv2
import numpy as np


def _band(image, start):
    # Only the detector sees this contrast stretch. Stack linear RGB pixels once.
    light = cv2.cvtColor(image[start:], cv2.COLOR_RGB2GRAY)
    low, high = np.percentile(light[::3, ::3], [1, 99.5])
    if high-low < 1.e-8:
        raise ValueError('地景范围缺乏可辨认的纹理。请调整起点或使用固定机位。')
    gray = np.clip((light-low)*(255/(high-low)), 0, 255).astype('u1')
    return cv2.GaussianBlur(gray, (5, 5), 1.1)


def prepare_ground(image, fraction):
    start = round(len(image)*fraction)
    if len(image)-start < 64 or image.shape[1] < 128:
        raise ValueError('用于配准的地景过小。请上移地景起点或使用固定机位。')
    band = _band(image, start)
    # Remove isolated point sources from the candidate mask, not from the pixels.
    opened = cv2.morphologyEx(band, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
    mask = cv2.dilate(cv2.subtract(band, opened), np.ones((11, 11), 'u1')) < 65
    corners = cv2.goodFeaturesToTrack(band, 1400, .012, max(7, band.shape[1]/190),
                                       mask=mask.astype('u1'), blockSize=7)
    if corners is None or len(corners) < 12:
        raise ValueError('地景稳定特征不足。请调整配准范围或使用固定机位。')
    return start, band, corners


def register_ground(image, reference):
    start, base, corners = reference
    current = _band(image, start)
    options = dict(winSize=(25, 25), maxLevel=3)
    nxt, found, _ = cv2.calcOpticalFlowPyrLK(base, current, corners, None, **options)
    back, returned, _ = cv2.calcOpticalFlowPyrLK(current, base, nxt, None, **options)
    keep = (found & returned).ravel().astype(bool) & (np.linalg.norm((back-corners)[:, 0], axis=1) < .65)
    source, target = nxt[keep, 0], corners[keep, 0]
    if len(source) < 12:
        raise ValueError('地景可跟踪特征不足，请选取有固定纹理的地景区域。')
    source[:, 1] += start
    target[:, 1] += start
    fit, valid = cv2.estimateAffinePartial2D(source, target, method=cv2.RANSAC, ransacReprojThreshold=1.)
    if fit is None or valid.sum() < max(12, .55*len(source)):
        raise ValueError('地景运动不一致，请排除行人、树枝、水面或星空占主导的区域。')
    source, target = source[valid.ravel() > 0], target[valid.ravel() > 0]
    height, width = image.shape[:2]
    span = np.ptp(target, axis=0)
    if span[0] < .35*width or span[1] < .1*len(base):
        raise ValueError('稳定地景特征过于集中，无法确认整幅的位移。')
    scale = np.linalg.norm(fit[:, 0])
    if not .998 < scale < 1.002 or abs(fit[0, 1]) > .018 or np.linalg.norm(fit[:, 2]) > .04*max(width, height):
        raise ValueError('检测到较大位移、转角或焦距变化，仅支持轻微三脚架偏移。')
    # A tripod nudge should not resize the landscape. Refit translation at unit scale.
    matrix = np.eye(3)
    matrix[:2, :2] = fit[:, :2]/scale
    offset = target-source@matrix[:2, :2].T
    matrix[:2, 2] = np.median(offset, axis=0)
    # Avoid interpolating a static frame for sub-noise fits, including small apparent rotations.
    bounds = np.array([[0, start], [width, start], [0, height], [width, height]])
    if np.max(np.linalg.norm(bounds@matrix[:2, :2].T+matrix[:2, 2]-bounds, axis=1)) < .15:
        matrix = np.eye(3)
    residual = source@matrix[:2, :2].T+matrix[:2, 2]-target
    rms = float(np.sqrt(np.mean(np.sum(residual**2, axis=1))))
    if not np.isfinite(rms) or rms > .75:
        raise ValueError('地景配准误差过大。请缩小配准范围或更换基准帧。')
    return matrix, dict(matches=len(target), rms=rms, matrix=matrix.tolist())
