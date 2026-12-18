"""Package a small throwaway UXP exercise using the actual host and processing code."""
import argparse
import json
from pathlib import Path

import numpy as np
import tifffile

from backend.star_processing import encode16, joint_basis, process_stars, star_basis, star_basis_band, star_basis_changes


def prepare_host(folder, out, size=768, glow=False, vary_glow=False, region=False, save=False, signed=False, joint=False):
    """Only read the generated P0 fixture TIFFs, never open the original project."""
    if signed and (glow or vary_glow or region or save or joint):
        raise ValueError('The signed float exercise runs independently of the RGB16 session')
    if joint:
        glow = True
    sky, stars = [tifffile.memmap(folder/name, mode='r') for name in ('StarStudio-P0-sky.tif', 'stars.tif')]
    with tifffile.TiffFile(folder/'StarStudio-P0-sky.tif') as photo, tifffile.TiffFile(folder/'stars.tif') as source:
        icc = photo.pages[0].tags.valueof(34675)
        if not icc or icc != source.pages[0].tags.valueof(34675):
            raise ValueError("Different or missing profiles")
    h, w, c = sky.shape
    if (sky.dtype != np.uint16 or c != 3 or stars.shape != sky.shape or stars.dtype != sky.dtype
            or not 32 <= size <= min(h, w, 1024)):
        raise ValueError('Expected a 32..1024 px crop of the generated RGB16 pair')
    x, y = (w-size)//2, (h-size)//2
    out.mkdir(exist_ok=False, parents=True)
    crop = np.s_[y:y+size, x:x+size]
    tifffile.imwrite(out/'StarStudio-P0-host.tif', sky[crop], photometric='rgb', iccprofile=icc, metadata=None)
    pixels = np.ones((size, size, 4), dtype='<f4')
    pixels[..., :3] = stars[crop].astype(np.float32)/65535
    if signed:
        # Known negative edge corrections on real star pixels, including
        # values below the resolution of a PS16 code.
        pixels[::4, ::4, :3] = [-.125, -1e-6, -.03125]
    cache = {}
    pixels.tofile(out/'input.f32')
    interval, curve, joint_settings = [0, 1], 0., []
    for amount in (35, 70):
        if vary_glow:
            settings = dict(glow=dict(enabled=True, strength=1))
            if amount == 35:
                process_stars(pixels, settings, out, cache=cache)
                basis = star_basis(pixels, settings, cache, 'glow', curved=True)
                if not basis:
                    raise ValueError('Fixture has no usable glow interval')
                interval = basis['interval']
                curve = basis['curve']
            settings['glow']['strength'] = interval[0]+amount/100*(interval[1]-interval[0])
        else:
            settings = dict(reduction=dict(enabled=True, strength=amount/100), glow=dict(enabled=glow))
        output, _ = process_stars(pixels, settings, out, cache=cache, encoding='signed' if signed else 'black')
        output.tofile(out/f'exact-{amount}.f32')
        if signed:
            continue
        encode16(output).tofile(out/f'exact-{amount}.u16')
        if joint:
            light = star_basis(pixels, settings, cache, 'glow', curved=True)
            basis = light and joint_basis(pixels, settings, cache, light['interval'], lambda: False)
            if not basis:
                raise ValueError('Fixture has no usable joint interval')
            joint_settings.append(dict(width=basis['width'], curve=light['curve']))
            if amount == 70:
                star_basis_band(pixels, cache, basis, 1, slice(None)).tofile(out/'refresh.u16')
        if amount == 35:
            if not vary_glow and not joint:
                basis = star_basis(pixels, settings, cache)
            for end in (0, 1):
                star_basis_band(pixels, cache, basis, end, slice(None)).tofile(out/f'end-{end}.u16')
            if not vary_glow and not joint:
                for y in range(0, size, 512):
                    changed = star_basis_changes(pixels, cache, basis, slice(y, y+512))
                    raw = b'\xff'*4 if changed is None else len(changed).to_bytes(4, 'little')+changed.tobytes()
                    (out/f'changes-{y}.bin').write_bytes(raw)
    template = Path(__file__).with_suffix('.psjs')
    host = (template.parents[1]/'plugin/host.js').read_text(encoding='utf8')
    script = template.read_text(encoding='utf8').replace('/* HOST_MODULE */', host)
    script = script.replace('"P0_FIXTURE_URL"', json.dumps('file:/'+out.resolve().as_posix(), ensure_ascii=False))
    script = script.replace('/* WITH_GLOW */false', json.dumps(glow))
    script = script.replace('/* GLOW_INTERVAL */null', json.dumps(interval if vary_glow else None))
    script = script.replace('/* GLOW_CURVE */0', json.dumps(curve))
    script = script.replace('/* JOINT */null', json.dumps(joint_settings or None))
    script = script.replace('/* CHECK_REGION */false', json.dumps(region))
    script = script.replace('/* CHECK_SAVE */false', json.dumps(save))
    script = script.replace('/* SIGNED */false', json.dumps(signed))
    (out/'host.psjs').write_text(script, encoding='utf8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fixture', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--size', type=int, default=768)
    options = parser.add_mutually_exclusive_group()
    options.add_argument('--glow', action='store_true', help='Vary reduction with a previously computed halo')
    options.add_argument('--vary-glow', action='store_true', help='Vary glow strength inside its adaptive interval')
    options.add_argument('--joint', action='store_true', help='Share a reduction pair and refresh only the Screen layer')
    options.add_argument('--signed', action='store_true', help='Exercise signed RGB32 with Linear Dodge')
    parser.add_argument('--region', action='store_true', help='Verify local replacement at 400% in the throwaway preview')
    parser.add_argument('--save', action='store_true', help='Save and reopen one generated preview as a new PSD')
    args = parser.parse_args()
    prepare_host(args.fixture, args.output, args.size, args.glow, args.vary_glow, args.region, args.save, args.signed,
                 args.joint)
