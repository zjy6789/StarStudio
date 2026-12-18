"""Isolated 16-bit result transfer probe. Measures Node fetch, not Photoshop."""
import argparse
from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
import threading

import numpy as np

from backend.cli_files import star_input
from backend.server import Handler, Store


class ReadOnlyHandler(Handler):
    def log_message(self, *args):
        pass

    def handle_api(self):
        if self.command != 'GET' or not self.path.startswith('/images/'):
            self.send_error(405)
            return
        super().handle_api()


class UploadHandler(Handler):
    def log_message(self, *args):
        pass

    def handle_api(self):
        if self.command not in ('POST', 'DELETE') or self.path.split('/')[1] != 'images':
            self.send_error(405)
            return
        super().handle_api()


def upload(source, rounds):
    """Drive the panel reader with TIFF stripes. Verify each float upload before release."""
    with star_input(source) as (pixels, _, _), tempfile.TemporaryDirectory() as work, \
            ThreadingHTTPServer(('127.0.0.1', 0), UploadHandler) as server:
        if not pixels.flags.c_contiguous or pixels.dtype.str != '<u2':
            raise ValueError('Use a native contiguous little-endian RGB16 fixture')
        h, w = pixels.shape[:2]
        server.store, server.token = Store(work), secrets.token_hex(24)
        store = server.store
        verified = []
        remove = store.delete

        def check(key):
            try:
                image = store.get(key)
                for y in range(0, h, 128):
                    block = image[y:y+128]
                    rgb = pixels[y:y+128].astype(np.float32)/65535
                    if not np.array_equal(block[..., :3], rgb) or not np.all(block[..., 3] == 1):
                        raise ValueError('Upload differs')
                verified.append(True)
            finally:
                remove(key)

        store.delete = check
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            params = dict(width=w, height=h, port=server.server_port, token=server.token,
                          rounds=rounds, input=str(source.resolve()), offset=pixels.offset)
            run = subprocess.run(['node', str(Path(__file__).with_name('p0_upload.js'))],
                                 input=json.dumps(params), stdout=subprocess.PIPE,
                                 text=True, check=True, timeout=300)
            report = json.loads(run.stdout)
            if len(verified) != 2*rounds or store.images:
                raise RuntimeError('Unverified upload')
            report['verified'] = len(verified)
            return report
        finally:
            server.shutdown()
            thread.join()
            for key in list(store.images):
                remove(key)


def measure(source, rounds):
    # A real processStars job has already imported this module before transfer.
    from backend import star_processing
    # Use an already rendered RGB16 fixture to avoid a second multi-GB
    # full-resolution processing job. HTTP contract tests cover negotiation.
    with tempfile.TemporaryDirectory() as work, ThreadingHTTPServer(('127.0.0.1', 0), ReadOnlyHandler) as server:
        store, token = Store(work), secrets.token_hex(24)
        server.store, server.token = store, token
        with star_input(source) as (pixels, _, _):
            h, w = pixels.shape[:2]
            key = store.create(w, h, 4)
            entry = store.images[key]
            expected = sha256()
            expected_rgb = sha256()
            for top in range(0, h, 128):
                block = entry['data'][top:top+128]
                rgba = np.full(block.shape, 65535, dtype='<u2')
                rgba[..., :3] = pixels[top:top+128]
                expected.update(rgba)
                expected_rgb.update(np.ascontiguousarray(pixels[top:top+128], dtype='<u2'))
                np.divide(rgba, 65535, dtype=np.float32, out=block)
                del block
            entry['data'].flush()
            entry.update(ready=True, rows=h, packed16=True, rgb16=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            params = dict(width=w, height=h, port=server.server_port, token=token, key=key,
                          expected=expected.hexdigest(), expectedRGB=expected_rgb.hexdigest(), rounds=rounds)
            output = subprocess.run(['node', str(Path(__file__).with_suffix('.js'))], input=json.dumps(params),
                                    stdout=subprocess.PIPE, text=True, check=True, timeout=300)
            return json.loads(output.stdout)
        finally:
            server.shutdown()
            thread.join()
            store.delete(key)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fixture', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--rounds', type=int, choices=range(1, 11), default=3)
    parser.add_argument('--upload', action='store_true', help='check actual host.upload with mock PS reads')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('choose a new output path')
    report = (upload if args.upload else measure)(args.fixture, args.rounds)
    with args.output.open('x', encoding='utf8') as file:
        json.dump(report, file, indent=2)
    for run in report['runs']:
        print(run['format'], run['bytes'], round(run['fetchMs']), round(run['conversionMs']), round(run['totalMs']))
