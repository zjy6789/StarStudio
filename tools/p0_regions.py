"""Measure visible-region delivery on a private processStars job, without Photoshop."""
import argparse
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import tempfile
import threading
from time import perf_counter, sleep
import urllib.error
import urllib.request

import numpy as np

from backend.cli_files import star_input
from backend.server import Handler, Store
from backend.stack_quality import file_sha256
from backend.star_processing import encode16
from tools.p0_stages import peak_bytes


class JobReader(Handler):
    def log_message(self, *args):
        pass

    def handle_api(self):
        if self.command != 'GET' or not self.path.startswith('/jobs/'):
            self.send_error(405)
            return
        super().handle_api()


def measure(source, views, radius=12, poll_ms=150, early=False, wait=False, *, next_radius=None):
    with star_input(source) as (photo, _, _), tempfile.TemporaryDirectory() as work, \
            ThreadingHTTPServer(('127.0.0.1', 0), JobReader) as server:
        h, w = photo.shape[:2]
        store = server.store = Store(work)
        server.token = secrets.token_hex(24)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def get(key):
            req = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/jobs/{key}',
                                         headers={'X-Star-Token': server.token})
            with opener.open(req, timeout=30) as response:
                return response.read()

        rows = []
        src = store.create(w, h, 4)
        entry = store.images[src]
        try:
            for y in range(0, h, 128):
                block = entry['data'][y:y+128]
                block[..., :3] = photo[y:y+128].astype(np.float32)/65535
                block[..., 3] = 1
                del block
            entry.update(ready=True, rows=h)

            def trial(name, box, reduction, glow, glow_radius=radius):
                settings = dict(reduction=dict(enabled=True, strength=reduction))
                if glow:
                    settings['glow'] = dict(enabled=True, radius=glow_radius, strength=glow)
                request = dict(op='processStars', image=src, packed16=True, resident=True,
                               settings=settings, previewRegion=box, reductionBasis=True)
                t = perf_counter()
                row = dict(name=name, settings=settings, box=box, polls=0)
                key = store.job(request)
                patch = None
                while True:
                    query = '?wait=region' if box and 'readyMs' not in row else '?wait=done'
                    status = json.loads(get(key+query if wait else key))
                    row['polls'] += 1
                    if status['state'] == 'done':
                        break
                    if status['state'] not in ('queued', 'running') or perf_counter()-t > 180:
                        raise RuntimeError(status['state'])
                    if 'region' in status and 'readyMs' not in row:
                        if status['region'] != box:
                            raise ValueError('Wrong region')
                        row['readyMs'] = (perf_counter()-t)*1000
                        try:
                            patch = get(key+'/region')
                            row.update(deliveredMs=(perf_counter()-t)*1000, bytes=len(patch))
                        except urllib.error.HTTPError as error:
                            if error.code != 400:
                                raise
                            row['expired'] = True
                    quick = early and box and 'readyMs' not in row and row['polls'] <= 16
                    if not wait:
                        sleep(.05 if quick else poll_ms/1000)
                row.update(doneMs=(perf_counter()-t)*1000, processPeakBytes=peak_bytes())
                row['haloReuseLimit'] = status['result'].get('haloReuseLimit')
                result = status['result']['image']
                try:
                    if patch:
                        x, y, r, b = box
                        view = np.frombuffer(patch, '<u2').reshape(b-y, r-x, 4)
                        expected = encode16(store.get(result)[y:b, x:r])
                        delta = np.abs(view[32:-32, 32:-32].astype(np.int32)-expected[32:-32, 32:-32])
                        row.update(maxCode=int(delta.max()), changed=int(np.count_nonzero(delta)))
                        if row['maxCode'] > 1:
                            raise ValueError('Region differs from full frame by over one code')
                finally:
                    store.delete(result)
                rows.append(row)
                print(name, box, round(row.get('deliveredMs', 0)), round(row['doneMs']), row.get('maxCode'), flush=True)

            trial('first', None, .35, None)
            for width, height in views:
                if not (64 < width <= w and 64 < height <= h):
                    raise ValueError('View must fit the fixture and contain a region outside the fade')
                x, y = (w-width)//2, (h-height)//2
                box = [x, y, x+width, y+height]
                trial('reduction', box, .7, None)
                trial('changeHalo', box, .5, 1.)
                trial('strength', box, .5, 1.1)
                trial('reductionWithGlow', box, .65, 1.1)
                if next_radius is not None:
                    trial('radius', box, .65, 1.1, next_radius)
            return dict(width=w, height=h, inputSha256=file_sha256(source), rows=rows, pollMs=poll_ms, early=early,
                        wait=wait)
        finally:
            server.shutdown()
            thread.join(10)
            with store.worker:
                store.delete(src)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fixture', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--radius', type=float, default=12)
    parser.add_argument('--next-radius', type=float, help='Measure a radius-only edit after the combined result')
    parser.add_argument('--poll', type=int, default=150)
    method = parser.add_mutually_exclusive_group()
    method.add_argument('--early', action='store_true', help='match legacy panel polling for the first region')
    method.add_argument('--wait', action='store_true', help='wake the panel on region and completion')
    parser.add_argument('--view', type=int, nargs=2, action='append', metavar=('WIDTH', 'HEIGHT'))
    args = parser.parse_args()
    if args.output.exists() or not 10 <= args.poll <= 1000:
        parser.error('choose a new output and 10..1000 ms poll time')
    report = measure(args.fixture, args.view or [(608, 608), (1120, 1120), (2119, 1359)], args.radius, args.poll,
                     args.early, args.wait, next_radius=args.next_radius)
    with args.output.open('x', encoding='utf8') as output:
        json.dump(report, output, indent=2)
