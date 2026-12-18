"""Prepare throwaway RGB16 Screen layers for the native opacity experiment."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import tifffile

from backend.algorithms import separate
from backend.star_processing import process_stars


def read_rgb16(path):
    with tifffile.TiffFile(path) as image:
        page = image.pages[0]
        if (len(image.pages) != 1 or page.dtype != np.uint16 or page.photometric.name != 'RGB'
                or len(page.shape) != 3 or page.shape[-1] != 3 or page.planarconfig != 1
                or page.tags.valueof('Orientation', 1) != 1):
            raise ValueError('Expected a single upright chunky RGB16 TIFF')
        profile = page.tags.valueof(34675)
        return page.asarray(), profile


def script_source(out, *, timing_only=False, host_frames=False, actual_pixels=False, zoom=None, depth_probe=None,
                  gesture=False):
    template = Path(__file__).with_name('p0_native.psjs')
    text = template.read_text(encoding='utf8')
    if timing_only:
        text = text.replace('const timingOnly = false;', 'const timingOnly = true;')
    if host_frames or actual_pixels or zoom or depth_probe or gesture:
        host = (template.parents[1]/'plugin/host.js').read_text(encoding='utf8')
        text = text.replace('/* HOST_MODULE */', host)
        if gesture:
            adapter = template.with_name('p0_gesture.psjs').read_text(encoding='utf8')
            plugin = template.parents[1]/'plugin'
            adapter = adapter.replace('/* PROCESSING */', (plugin/'star-processing.js').read_text(encoding='utf8'))
            adapter = adapter.replace('/* PARAMETERS */null', (plugin/'star-parameters.json').read_text(encoding='utf8'))
            text = text.replace('/* GESTURE_MODULE */', adapter)
        if actual_pixels:
            text = text.replace('const actualPixels = false;', 'const actualPixels = true;')
        if zoom:
            text = text.replace('/* ZOOM */null', json.dumps(zoom))
        if depth_probe:
            if depth_probe not in (8, 16):
                raise ValueError('Expected 8 or 16 for a disposable display copy')
            text = text.replace('/* DEPTH */null', str(depth_probe))
    url = 'file:/'+out.resolve().as_posix()
    return text.replace('"P0_FIXTURE_URL"', json.dumps(url, ensure_ascii=False))


def prepare(original, background, out, *, timing_only=False, host_frames=False, actual_pixels=False, zoom=None,
            depth_probe=None, gesture=False):
    photo, profile = read_rgb16(original)
    sky, other = read_rgb16(background)
    if not profile or profile != other or photo.shape != sky.shape:
        raise ValueError('Use a registered pair with identical dimensions and embedded ICC')
    out.mkdir(parents=True, exist_ok=False)
    h, w, _ = photo.shape
    # Here, only, the pair is known to be the original and its model output.
    # Recreate the product's default black-base separation before reducing.
    stars = np.empty_like(photo)
    for y in range(0, h, 128):
        sl = slice(y, y+128)
        b, s = separate(photo[sl].astype(np.float32)/65535, sky[sl].astype(np.float32)/65535)
        sky[sl] = np.rint(b*65535)
        stars[sl] = np.rint(s*65535)
    del photo

    def write(name, pixels):
        tifffile.imwrite(out/(name+'.tif'), pixels, photometric='rgb', metadata=None, iccprofile=profile)

    write('StarStudio-P0-sky', sky)
    del sky
    write('stars', stars)
    target = np.empty_like(stars)
    for amount in ([50, 100] if depth_probe else [100] if timing_only else [25, 50, 75, 100]):
        for y in range(0, h, 256):
            # Include the one-pixel support of the fixed radius before cropping.
            top, bottom = max(0, y-1), min(y+257, h)
            band = stars[top:bottom].astype(np.float32)/65535
            result, _ = process_stars(band, {'reduction': {'enabled': True, 'strength': amount/100}}, out)
            count = min(h-y, 256)
            target[y:y+count] = np.rint(result[y-top:y-top+count]*65535)
        write(f'reduced-{amount}', target)
    script = out/'measure.psjs'
    script.write_text(script_source(out, timing_only=timing_only, host_frames=host_frames,
                                    actual_pixels=actual_pixels, zoom=zoom, depth_probe=depth_probe,
                                    gesture=gesture), encoding='utf8')
    print(f'{w}x{h} RGB16, profile {hashlib.sha256(profile).hexdigest()[:12]}, {script}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('original', type=Path)
    parser.add_argument('background', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--timing-only', action='store_true', help='Skip the duplicate and intermediate references')
    parser.add_argument('--host-frames', action='store_true', help='Exercise the actual warm opacity path on a duplicate')
    probe = parser.add_mutually_exclusive_group()
    probe.add_argument('--depth-probe', type=int, choices=[8, 16],
                       help='Measure a disposable display copy, save raw test patches and restore RGB16')
    probe.add_argument('--gesture', action='store_true', help='Send 200 timed inputs through the panel scheduler')
    view = parser.add_mutually_exclusive_group()
    view.add_argument('--actual-pixels', action='store_true', help='Run the host exercise at 100%% on the test copy')
    view.add_argument('--zoom', type=int, choices=[25, 50, 100, 200], help='Set the test copy zoom in percent')
    args = parser.parse_args()
    prepare(args.original, args.background, args.output,
            timing_only=args.timing_only or args.host_frames or args.actual_pixels or args.gesture or bool(args.zoom or args.depth_probe),
            host_frames=args.host_frames, actual_pixels=args.actual_pixels, zoom=args.zoom, depth_probe=args.depth_probe,
            gesture=args.gesture)
