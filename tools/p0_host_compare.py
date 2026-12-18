"""Preload identical PS16 pixels for a local host-only comparison. No installation."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess

import numpy as np

from backend.cli_files import staging, star_input
from backend.stack_quality import file_sha256


BASELINE = 'd276ec2baf1c32d42a1dd9d801a193049532012a'


def generate(folder, destination, variant):
    root = Path(__file__).resolve().parents[1]
    if variant == 'legacy':
        # The local 0.5.1 host.js also shipped in this later source snapshot.
        try:
            host = subprocess.check_output(['git', 'show', BASELINE+':plugin/host.js'],
                                           cwd=root, stderr=subprocess.PIPE)
        except (FileNotFoundError, subprocess.CalledProcessError) as e:
            raise ValueError(f'Legacy comparison requires Git with commit {BASELINE}') from e
    elif variant == 'dev':
        host = (root/'plugin/host.js').read_bytes()
    else:
        raise ValueError('Unknown host')
    with staging(destination) as out:
        pair = folder/'stars.tif', folder/'StarStudio-P0-sky.tif'
        with star_input(pair[0]) as (stars, icc, _), star_input(pair[1]) as (sky, other, _):
            if stars.shape != sky.shape or icc != other:
                raise ValueError('Incompatible fixture')
            h, w = sky.shape[:2]
        if w*h > 25_000_000:
            raise ValueError('Use a fixture of up to 25 MP')
        hashes = {}
        for stem in (['reduced-50'] if variant == 'legacy' else ['reduced-50', 'reduced-100']):
            source = folder/(stem+'.tif')
            with star_input(source) as (result, other, _), (out/(stem+'.bin')).open('xb') as stream:
                if result.shape != (h, w, 3) or icc != other:
                    raise ValueError('Incompatible reference')
                for y in range(0, h, 128):
                    block = result[y:y+128]
                    if stem == 'reduced-100':
                        block.tofile(stream)
                    else:
                        bands = np.full((*block.shape[:2], 4), 65535, '<u2')
                        bands[..., :3] = block
                        if variant == 'legacy':
                            bands = bands.astype('<f4')/65535
                        bands.tofile(stream)
            hashes[stem] = file_sha256(source)
        def url(path):
            return json.dumps('file:/'+path.resolve().as_posix(), ensure_ascii=False)
        template = Path(__file__).with_suffix('.psjs').read_text(encoding='utf8')
        script = template.replace('/* HOST_MODULE */', host.decode('utf8')).replace('"P0_FIXTURE"', url(folder))
        script = script.replace('"P0_OUT"', url(destination)).replace('"P0_VARIANT"', json.dumps(variant))
        manifest = dict(hostSha256=sha256(host).hexdigest(), hashes=hashes, size=[w, h])
        (out/'host.psjs').write_text(script.replace('/* RECORD */null', json.dumps(manifest)), encoding='utf8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fixture', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('variant', choices=['dev', 'legacy'])
    args = parser.parse_args()
    try:
        generate(args.fixture, args.destination, args.variant)
    except (ValueError, OSError) as e:
        parser.error(str(e))
