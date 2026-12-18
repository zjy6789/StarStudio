"""Profile the actual float32 star core and result store on one generated TIFF."""
import argparse
import ctypes
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter, process_time

import numpy as np

from backend.cli_files import star_input
from backend.server import Store
from backend.star_processing import encode16, process_stars, processing_source
from backend.stack_quality import file_sha256


def peak_bytes():
    if sys.platform != 'win32':
        return None
    # PeakWorkingSetSize in PROCESS_MEMORY_COUNTERS, cumulative per process.
    fields = (ctypes.c_size_t*8)

    class Counters(ctypes.Structure):
        _fields_ = [('size', ctypes.c_uint32), ('faults', ctypes.c_uint32), ('counts', fields)]
    data = Counters()
    size = data.size = ctypes.sizeof(data)
    if ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(data), size):
        return data.counts[0]


def probe(store, image, settings, tag, resident):
    start = previous = perf_counter()
    cpu = process_time()
    stages = {}

    def progress(value):
        nonlocal previous
        now = perf_counter()
        name = {.25: 'source', .4: 'reduction', .55: 'curve', .7: 'color', .95: 'glow', 1: 'assemble'}[value]
        stages[name] = round(1000*(now-previous), 3)
        previous = now

    result, _ = process_stars(image, settings, store.path, progress=progress, cache=store.processing_cache)
    elapsed = perf_counter()-start
    cpu_ms = (process_time()-cpu)*1000
    start = perf_counter()
    key = store.save_star_result(result) if resident else store.save(result)
    in_memory = store.images[key].get('resident', False)
    write = perf_counter()-start
    del result
    pixels, packed = sha256(), sha256()
    try:
        for y in range(0, image.shape[0], 128):
            band = store.get(key)[y:y+128]
            pixels.update(band)
            packed.update(encode16(band))
            del band
    finally:
        store.delete(key)
    return dict(name=tag, settings=settings, resident=in_memory, stagesMs=stages, computeMs=round(elapsed*1000, 3),
                cpuMs=round(cpu_ms, 3), saveMs=round(1000*write, 3), processPeakBytes=peak_bytes(),
                float32=pixels.hexdigest(), uint16=packed.hexdigest())


def measure(source, size, combine, resident):
    with star_input(source) as (photo, _, info), tempfile.TemporaryDirectory() as work:
        store = Store(work)
        h, w = photo.shape[:2]
        if size:
            if not 1 <= size <= min(w, h):
                raise ValueError('Invalid crop')
            x, y = (w-size)//2, (h-size)//2
            photo = photo[y:y+size, x:x+size]
            w = h = size
        key = store.create(w, h, 4)
        entry = store.images[key]
        try:
            for y in range(0, h, 128):
                entry['data'][y:y+128, :, :3] = photo[y:y+128].astype(np.float32)/65535
                entry['data'][y:y+128, :, 3] = 1
            entry['data'].flush()
            entry.update(ready=True, rows=h)
            processing_source(store.processing_cache, key)
            rows = []
            jobs = [('cold', .35, None), ('strength', .7, None), ('repeat', .35, None)]
            if combine:
                jobs += [('combo', .35, 1), ('glowStrength', .35, 1.1), ('newHalo', .7, 1.1)]
            for tag, strength, glow in jobs:
                settings = dict(reduction=dict(enabled=True, strength=strength))
                if glow:
                    settings['glow'] = dict(enabled=True, strength=glow)
                row = probe(store, store.get(key), settings, tag, resident)
                rows.append(row)
                print(tag, row['computeMs'], row['saveMs'], row['stagesMs'], row['processPeakBytes'], flush=True)
            return dict(width=w, height=h, icc=info['icc']['sha256'], inputSha256=file_sha256(source),
                        starCore=file_sha256(Path(__file__).resolve().parents[1]/'backend/star_processing.py'),
                        rows=rows)
        finally:
            store.delete(key)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fixture', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--size', type=int)
    parser.add_argument('--combo', action='store_true')
    parser.add_argument('--resident', action='store_true')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('choose a new output path')
    data = measure(args.fixture, args.size, args.combo, args.resident)
    with args.output.open('x', encoding='utf8') as destination:
        json.dump(data, destination, indent=2)
