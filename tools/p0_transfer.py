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
            for top in range(0, h, 128):
                block = entry['data'][top:top+128]
                rgba = np.full(block.shape, 65535, dtype='<u2')
                rgba[..., :3] = pixels[top:top+128]
                expected.update(rgba)
                np.divide(rgba, 65535, dtype=np.float32, out=block)
                del block
            entry['data'].flush()
            entry.update(ready=True, rows=h, packed16=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            params = dict(width=w, height=h, port=server.server_port, token=token, key=key,
                          expected=expected.hexdigest(), rounds=rounds)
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
    args = parser.parse_args()
    if args.output.exists():
        parser.error('choose a new output path')
    report = measure(args.fixture, args.rounds)
    with args.output.open('x', encoding='utf8') as file:
        json.dump(report, file, indent=2)
    for run in report['runs']:
        print(run['format'], run['bytes'], round(run['fetchMs']), round(run['conversionMs']), round(run['totalMs']))
