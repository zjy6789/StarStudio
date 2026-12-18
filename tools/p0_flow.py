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

from backend.cli_files import star_input
from backend.server import Handler, Store
from backend.star_processing import encode16
from backend.stack_quality import file_sha256
from tools.p0_stages import peak_bytes


class FlowStore(Store):
    def job(self, request):
        if request.get('op') != 'processStars' or request.get('settings', {}).get('coma', {}).get('enabled'):
            raise ValueError('Only the local star processor is available')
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


def measure(source, glow=False):
    with star_input(source) as (pixels, _, _), tempfile.TemporaryDirectory() as work, \
            ThreadingHTTPServer(('127.0.0.1', 0), FlowHandler) as server:
        if not pixels.flags.c_contiguous or pixels.dtype.str != '<u2':
            raise ValueError('Expected a contiguous little-endian RGB16 fixture')
        h, w = pixels.shape[:2]
        if w*h*12 > 300*1024*1024:
            raise ValueError('Use a fixture that fits the PS16 endpoint budget')
        store = server.store = FlowStore(work)
        store.requests = []
        server.token = secrets.token_hex(24)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            params = dict(port=server.server_port, token=server.token, width=w, height=h, glow=glow,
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
            key = list(store.jobs.values())[-1]['result']['image']
            if set(store.images) != {key, final['image']}:
                raise ValueError('Leaked result or source')
            result = store.get(key)
            digest = sha256()
            for y in range(0, h, 128):
                digest.update(encode16(result[y:y+128]))
            if report['lastHash'] != digest.hexdigest():
                raise ValueError('Host received different pixels from the final job')
            report.update(photoshop=False, inputSha256=file_sha256(source), settings=settings,
                          width=w, height=h, processPeakBytes=peak_bytes())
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
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Choose a new output file')
    report = measure(args.fixture, args.glow)
    with args.output.open('x', encoding='utf8') as file:
        json.dump(report, file, indent=2)
    print(report['marks'], report['counts'])
