"""Compare the formal Gaussian with OpenCV, optional UMat and preview pyramids."""
import argparse
import json
from pathlib import Path
from time import perf_counter, process_time

import cv2
import numpy as np

from backend.cli_files import star_input
from backend.star_parameters import normalize_tool
from backend.star_processing import encode16, gaussian_halo, glow_source
from backend.stack_quality import file_sha256
from tools.p0_stages import peak_bytes


def compare(ref, test):
    error = total = changed = max_code = energy = 0
    for y in range(0, ref.shape[0], 64):
        a, b = ref[y:y+64], test[y:y+64]
        delta = np.abs(a-b)
        error = max(error, float(delta.max()))
        total += float(delta.sum(dtype=np.float64))
        energy += float(np.abs(a).sum(dtype=np.float64))
        codes = np.abs(encode16(np.clip(a, 0, 1)).astype(np.int32)-encode16(np.clip(b, 0, 1)))
        changed += int(np.count_nonzero(codes))
        max_code = max(max_code, int(codes.max()))
    return dict(maxAbs=error, meanAbs=total/ref.size, changed16=changed, maxCode=max_code,
                relativeL1=total/energy if energy else None)


def preview_pyramid(image, sigma):
    """Only diffuse preselected light. Never resize the original star cores.

    Use ImageJ's variance compensation idea with OpenCV's binomial filters.
    Each down/up pair contributes 2 pixels² at that level. Pad in the original
    grid so the reflected boundary and the sampling phase survive every pass.
    """
    factor = 1
    while (sigma*sigma-2*((2*factor)**2-1)/3) >= (4*2*factor)**2:
        factor *= 2
    residual = np.sqrt(sigma*sigma-2*(factor**2-1)/3)/factor
    radius = int(residual*4+.5)
    if factor == 1:
        return cv2.GaussianBlur(image, (2*radius+1,)*2, sigma, borderType=cv2.BORDER_REFLECT)
    height, width = image.shape[:2]
    pad = (radius+4)*factor
    work = cv2.copyMakeBorder(image, pad, pad+(-height)%factor, pad, pad+(-width)%factor, cv2.BORDER_REFLECT)
    for _ in range(factor.bit_length()-1):
        work = cv2.pyrDown(work)
    work = cv2.GaussianBlur(work, (2*radius+1,)*2, residual, borderType=cv2.BORDER_REFLECT)
    # Discard the Gaussian margin before rebuilding the full-resolution tile.
    work = work[radius:-radius, radius:-radius]
    for _ in range(factor.bit_length()-1):
        work = cv2.pyrUp(work)
    offset = 4*factor
    return work[offset:offset+height, offset:offset+width]


def filter_once(image, sigma, backend):
    gpu = backend == 'umat'
    radius = int(sigma*4+.5)
    kernel = (2*radius+1,)*2
    started, cpu = perf_counter(), process_time()
    if gpu:
        source = cv2.UMat(image)
        cv2.ocl.finish()
    else:
        source = image
    loaded = perf_counter()
    if backend == 'formal':
        filtered = gaussian_halo(source, sigma)
    elif backend == 'pyramid':
        filtered = preview_pyramid(source, sigma)
    else:
        filtered = cv2.GaussianBlur(source, kernel, sigma, borderType=cv2.BORDER_REFLECT)
    if gpu:
        cv2.ocl.finish()
    computed = perf_counter()
    pixels = filtered.get() if gpu else filtered
    if gpu:
        cv2.ocl.finish()
    end = perf_counter()
    record = dict(backend=backend, sigma=sigma, uploadMs=1000*(loaded-started),
                  filterMs=1000*(computed-loaded), returnMs=1000*(end-computed),
                  totalMs=1000*(end-started), cpuMs=1000*(process_time()-cpu), processPeakBytes=peak_bytes())
    return pixels, record


def measure(source, size, sigmas, rounds, pyramid=False):
    with star_input(source) as (photo, _, _):
        h, w = photo.shape[:2]
        if size:
            if not 1 <= size <= min(h, w):
                raise ValueError('Invalid crop')
            x, y = (w-size)//2, (h-size)//2
            photo = photo[y:y+size, x:x+size]
        data = photo.astype(np.float32)
        data /= 65535
    digest = file_sha256(source)
    if pyramid:
        spec = normalize_tool('glow', dict(enabled=True))
        data = glow_source(data, spec['lower'], spec['upper'], spec['softness'])
    start = perf_counter()
    device = cv2.ocl.Device_getDefault() if not pyramid and cv2.ocl.useOpenCL() else None
    enabled = bool(device and device.type() & cv2.ocl.DEVICE_TYPE_GPU)
    report = dict(inputSha256=digest, shape=data.shape, opencv=cv2.__version__,
                  gpuSelected=enabled, device=device.name() if device else None, runs=[],
                  selection=spec if pyramid else None)
    report['initMs'] = (perf_counter()-start)*1000
    for sigma in sigmas:
        ref, row = filter_once(data, sigma, 'formal')
        report['runs'].append(row)
        print('formal', sigma, round(row['totalMs']), flush=True)
        kinds = ['pyramid'] if pyramid else (['cpu', 'umat'] if enabled else ['cpu'])
        for kind in kinds:
            for i in range(rounds):
                trial, row = filter_once(data, sigma, kind)
                row.update(repeat=i, **compare(ref, trial))
                report['runs'].append(row)
                print(kind, sigma, round(row['totalMs']), row['maxAbs'], row['changed16'], flush=True)
                del trial
        del ref
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fixture', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--size', type=int)
    parser.add_argument('--rounds', type=int, choices=range(1, 6), default=2)
    parser.add_argument('--sigma', nargs='+', type=float, default=[12, 36])
    parser.add_argument('--pyramid', action='store_true', help='compare preselected glow only, on CPU')
    args = parser.parse_args()
    if args.output.exists() or any(not .5 <= s <= 360 for s in args.sigma):
        parser.error('supply a new output file and valid sigma')
    record = measure(args.fixture, args.size, args.sigma, args.rounds, args.pyramid)
    with args.output.open('x', encoding='utf8') as f:
        json.dump(record, f, indent=2)
