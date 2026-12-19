"""Write full-field star quality evidence at fixed native pixel coordinates."""
import argparse
import json
from pathlib import Path

import numpy as np
import tifffile

from backend.algorithms import combine
from backend.cli_files import staging, star_input
from backend.star_processing import encode16, process_stars, processing_source
from tools.p0_quality import catalog, metrics, summarize


def verify(folder, result, output, centers):
    # Never classify objects on a crop. Every image below uses the full field.
    with star_input(folder/'stars.tif') as (raw, icc, _), \
            star_input(folder/'StarStudio-P0-sky.tif') as (sky, other, _), \
            star_input(result/'stars.tif') as (final, profile, _), staging(output) as out:
        if raw.shape != sky.shape or sky.shape != final.shape or icc != other or other != profile:
            raise ValueError('Incompatible star, sky or output profile and dimensions')
        params = json.loads((result/'report.json').read_text(encoding='utf8'))['runs'][0]['settings']
        source = raw.astype('f4')/65535
        cache = processing_source({}, 'field')
        light = np.empty_like(source)
        unlit, details = process_stars(source, params, out, cache=cache, glow_output=light)
        report = dict(settings=params, stars=details, splitMaxError16=0, packedMaxError16=0, rows=[])
        paired = tifffile.memmap(out/'sky-stars.tif', shape=raw.shape, dtype='<u2',
                                 photometric='rgb', metadata=None, iccprofile=icc)
        try:
            for y in range(0, len(raw), 128):
                sl = slice(y, y+128)
                a, g = unlit[sl], light[sl]
                expected = final[sl].astype('i4')
                mixed = a+(1-a)*g
                exact = np.abs(encode16(mixed)-expected)
                report['splitMaxError16'] = max(report['splitMaxError16'], int(exact.max()))
                x, z = encode16(a).astype('f4'), encode16(g).astype('f4')
                delta = np.abs(np.rint(x+(1-x/65535)*z)-expected)
                report['packedMaxError16'] = max(report['packedMaxError16'], int(delta.max()))
                paired[sl] = encode16(combine(sky[sl].astype('f4')/65535, final[sl].astype('f4')/65535))
            paired.flush()
        finally:
            paired._mmap.close()
        del light
        if report['splitMaxError16'] > 1 or report['packedMaxError16'] > 2:
            raise ValueError('Preview and split output differ')
        # Baseline uses the exact previous reduction weights, keeping amount and radius identical.
        old = dict(reduction=dict(params['reduction'], dim=0., bright=0.))
        plain, _ = process_stars(source, old, out, cache=cache)
        sides = []
        for x, y in centers:
            if not (192 <= x <= raw.shape[1]-192 and 192 <= y <= raw.shape[0]-192):
                raise ValueError('Center outside the usable field')
            area = np.s_[y-192:y+192, x-192:x+192]
            src = source[area]
            objects, isolated = catalog(src)
            first = metrics(src, objects, isolated)
            line = dict(x=x, y=y)
            for name, img in [('previous', plain), ('protected', unlit)]:
                line[name] = summarize(objects, first, metrics(img[area], objects, isolated))
            report['rows'].append(line)
            sides.append(area)
        def save(name, columns):
            rows = [np.concatenate([encode16(combine(sky[area].astype('f4')/65535, frame))
                                   for frame in cells], axis=1) for area, cells in zip(sides, zip(*columns))]
            tifffile.imwrite(out/name, np.concatenate(rows), photometric='rgb', metadata=None, iccprofile=icc)
        save('reduction.tif', [[frame[area] for area in sides] for frame in [source, plain, unlit]] +
             [[final[area].astype('f4')/65535 for area in sides]])
        del plain
        colors = [[unlit[area] for area in sides]]
        for tint in [0., 1., 2.]:
            opts = dict(params, glow=dict(params['glow'], color=tint))
            pixels, info = process_stars(source, opts, out, cache=cache)
            assert info['selectedStars'] == details['selectedStars']
            colors.append([pixels[area].copy() for area in sides])
            del pixels
        save('glow.tif', colors)
        report.update(reduction=['original', 'previous weights', 'protected', 'CLI combined'],
                      glow=['protected', 'white', 'original tint', 'enhanced tint'])
        (out/'report.json').write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf8')
        print(details, report['splitMaxError16'], report['packedMaxError16'])


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    for field in ['fixture', 'result', 'output']:
        cli.add_argument(field, type=Path)
    cli.add_argument('--center', nargs=2, action='append', type=int, required=True, metavar=('X', 'Y'))
    args = cli.parse_args()
    verify(args.fixture, args.result, args.output, args.center)
