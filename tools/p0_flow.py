"""Exercise the star controller, host adapter and real bridge without running Photoshop."""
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
from backend.star_processing import encode16
from backend.stack_quality import file_sha256
from tools.p0_stages import peak_bytes


class FlowStore(Store):
    def job(self, request):
        if request.get('op') != 'processStars' or request.get('settings', {}).get('coma', {}).get('enabled'):
            raise ValueError('Only the local star processor is available')
        if self.full_bands:
            request.pop('basisChanges', None)
        self.requests.append(request)
        return super().job(request)


class FlowHandler(Handler):
    def log_message(self, *args):
        pass

    def handle_api(self):
        if self.path.split('/')[1] not in ('health', 'images', 'jobs', 'star-basis'):
            self.send_error(405)
            return
        super().handle_api()


def measure(source, glow=False, *, full_bands=False, verify=False, switch_tools=False):
    if switch_tools and not glow:
        raise ValueError('Enable glow to exercise both controls')
    with star_input(source) as (pixels, _, _), tempfile.TemporaryDirectory() as work, \
            ThreadingHTTPServer(('127.0.0.1', 0), FlowHandler) as server:
        if not pixels.flags.c_contiguous or pixels.dtype.str != '<u2':
            raise ValueError('Expected a contiguous little-endian RGB16 fixture')
        h, w = pixels.shape[:2]
        if w*h*12 > 300*1024*1024:
            raise ValueError('Use a fixture that fits the PS16 endpoint budget')
        store = server.store = FlowStore(work)
        store.full_bands = full_bands
        store.requests = []
        server.token = secrets.token_hex(24)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            params = dict(port=server.server_port, token=server.token, width=w, height=h, glow=glow, verify=verify,
                          switchTools=switch_tools,
                          input=str(source.resolve()), offset=pixels.offset)
            script = Path(__file__).resolve().parents[1]/'tests/preview_flow.js'
            output = subprocess.run(['node', str(script)], input=json.dumps(params), stdout=subprocess.PIPE,
                                    text=True, check=True, timeout=240)
            report = json.loads(output.stdout)
            initial, final = store.requests
            settings = final['settings']
            if (initial['image'] != final['image'] or settings['reduction']['strength'] != .38
                    or settings['glow']['enabled'] != glow):
                raise ValueError('Incorrect controller settings or source')
            result_info = list(store.jobs.values())[-1]['result']
            key = result_info['image']
            if set(store.images) != {key, final['image']}:
                raise ValueError('Leaked result or source')
            result = store.get(key)
            digest, opaque = sha256(), sha256()
            for y in range(0, h, 128):
                band = encode16(result[y:y+128])
                if not np.all(band[..., 3] == 65535):
                    raise ValueError('Unexpected alpha on an opaque test source')
                opaque.update(np.ascontiguousarray(band[..., :3]))
                digest.update(band)
            if report['lastHash'] != opaque.hexdigest():
                raise ValueError('Host received different pixels from the final job')
            # Retain the canonical RGBA hash to compare with earlier reports.
            report['writtenRGB16'] = report['lastHash']
            report['lastHash'] = digest.hexdigest()
            report.update(photoshop=False, fullBands=full_bands, inputSha256=file_sha256(source), settings=settings,
                          width=w, height=h, processPeakBytes=peak_bytes())
            if verify:
                expected = []
                for end in ([0, 1] if glow else [1]):
                    digest = sha256()
                    step = min(512, 2_000_000//w)
                    for y in range(0, h, step):
                        mode = 'joint' if 'jointBasis' in result_info else None
                        digest.update(store.basis_band(key, end, y, min(step, h-y), mode=mode))
                    expected.append(digest.hexdigest())
                endpoints = report['endpointHashes']
                if report['joint'] and len(endpoints) == 3:
                    endpoints = [endpoints[0], endpoints[-1]]
                if endpoints[-len(expected):] != expected:
                    raise ValueError('Controller endpoints differ from full RGB16 bands')
            return report
        finally:
            server.shutdown()
            thread.join(10)
            with store.worker:
                store.release_images()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fixture', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--glow', action='store_true')
    parser.add_argument('--full-bands', action='store_true', help='Disable sparse endpoint transfer for comparison')
    parser.add_argument('--verify', action='store_true', help='Also hash the warm layers. Adds timing overhead.')
    parser.add_argument('--switch-tools', action='store_true', help='Open glow, then reduction on the same result')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Choose a new output file')
    report = measure(args.fixture, args.glow, full_bands=args.full_bands, verify=args.verify, switch_tools=args.switch_tools)
    with args.output.open('x', encoding='utf8') as file:
        json.dump(report, file, indent=2)
    print(report['marks'], report['counts'])
