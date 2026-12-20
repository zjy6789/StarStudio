import json
import math
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import threading

import numpy as np
import pytest

from backend.server import Store, Handler, LoopbackServer
from backend.algorithms import combine


def test_extract_defaults_to_external_starnet(tmp_path, monkeypatch):
    calls = []
    def engine(colors, folder, executable, stride, progress, license_sha256, report, canceled):
        calls.append((folder, executable, stride, license_sha256))
        (folder/'input.fits').write_bytes(b'input')
        (folder/'starless.fits').write_bytes(b'output')
        (folder/'starnet.log').write_text('ok')
        report({"provider": "DirectML", "message": "推理", "engineSeconds": 2.5})
        progress(1)
        return colors * .8
    monkeypatch.setattr('backend.server.starnet', engine)
    store = Store(tmp_path)
    image = np.full((8, 12, 4), .4, dtype=np.float32)
    image[..., 3] = .7
    key = store.save(image)
    request = dict(op='extract', image=key, executable='test-starnet.exe', stride=128, license_sha256='accepted')
    job_id = store.job(request)
    deadline = time.monotonic() + 5
    while store.jobs[job_id]['state'] in ('queued', 'running') and time.monotonic() < deadline:
        time.sleep(.01)
    job = store.jobs[job_id]
    assert job['state'] == 'done', job
    assert calls == [(tmp_path / job_id, 'test-starnet.exe', 128, 'accepted')]
    assert [x.name for x in (tmp_path/job_id).iterdir()] == ['starnet.log']
    assert job['result']['provider'] == 'DirectML'
    assert job['result']['timings']['engineSeconds'] == 2.5
    b, s = [store.get(job['result'][name]) for name in ('background', 'stars')]
    np.testing.assert_allclose(combine(b, s), image, atol=1e-7)
    np.testing.assert_array_equal(b[..., 3], image[..., 3])
    obsolete = store.job(dict(request, engine='unsupported'))
    deadline = time.monotonic() + 5
    while store.jobs[obsolete]['state'] in ('queued', 'running') and time.monotonic() < deadline:
        time.sleep(.01)
    assert store.jobs[obsolete]['state'] == 'error'
    assert 'StarNet++' in store.jobs[obsolete]['error']
    assert len(calls) == 1


def test_canvas_preview_reuses_storage_and_replaces_changed_size(tmp_path):
    store = Store(tmp_path)
    image = np.full((12, 20, 4), .125, dtype=np.float32)
    key = store.preview(image)
    assert store.preview(image * 2) == key
    np.testing.assert_array_equal(store.get(key), image * 2)
    replacement = store.preview(np.ones((10, 10, 4), dtype=np.float32))
    assert replacement != key
    assert key not in store.images
    assert not (tmp_path / f"{key}.npy").exists()


def test_signed_star_upload_preserves_values_and_isolates_ordinary_jobs(tmp_path):
    server = LoopbackServer(('127.0.0.1', 0), Handler)
    server.token, server.store = 'test', Store(tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def api(path, body=None, method='GET', binary=False):
        data = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f'http://127.0.0.1:{server.server_port}'+path, data,
            headers={'X-Star-Token': 'test'}, method='POST' if data is not None else method)
        with opener.open(request, timeout=30) as response:
            return response.read() if binary else json.load(response)
    try:
        shape = dict(width=2, height=1, components=4)
        raw = np.array([[[-.125, .5, 1, .75], [-1, 1e-30, 0, 1]]], dtype='<f4')
        key = api('/star-sources', shape)['id']
        assert api(f'/star-sources/{key}?y=0&rows=1', raw.tobytes()) == {'ready': True}
        np.testing.assert_array_equal(np.frombuffer(api(f'/star-sources/{key}?y=0&rows=1', binary=True), dtype='<f4').view('u4'), raw.ravel().view('u4'))
        with pytest.raises(urllib.error.HTTPError):
            api(f'/images/{key}?y=0&rows=1', binary=True)
        for encoding in ('black', 'gray'):
            job = wait_for_job(server.store, server.store.job(dict(op='processStars', image=key, settings={}, starEncoding=encoding)))
            assert job['state'] == 'error'
        rejected = wait_for_job(server.store, server.store.job(dict(op='extract', image=key)))
        assert rejected['state'] == 'error' and '专用来源' in rejected['error']
        done = wait_for_job(server.store, server.store.job(dict(op='processStars', image=key, settings={}, starEncoding='signed')))
        assert done['state'] == 'done', done
        np.testing.assert_array_equal(server.store.get(done['result']['image']).view('u4'), raw.view('u4'))
        api('/star-sources/'+key, method='DELETE')
        assert key not in server.store.images and not server.store.processing_cache
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=30)


@pytest.mark.parametrize('channel,value', [(0, -1.01), (2, 1.01), (0, float('nan')), (1, float('inf')), (3, -.01), (3, 1.01)])
def test_signed_star_upload_rejects_invalid_block_without_advancing(tmp_path, channel, value):
    server = LoopbackServer(('127.0.0.1', 0), Handler)
    server.token, server.store = 'test', Store(tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def post(path, body):
        request = urllib.request.Request(f'http://127.0.0.1:{server.server_port}'+path, body, headers={'X-Star-Token': 'test'})
        return opener.open(request, timeout=30)
    try:
        with post('/star-sources', b'{"width":1,"height":1,"components":4}') as response:
            key = json.load(response)['id']
        raw = np.array([[[.1, .2, .3, 1]]], dtype='<f4'); raw[0, 0, channel] = value
        with pytest.raises(urllib.error.HTTPError) as error:
            post(f'/star-sources/{key}?y=0&rows=1', raw.tobytes())
        assert error.value.code == 400
        entry = server.store.images[key]
        assert entry['rows'] == 0 and not entry['ready']
        np.testing.assert_array_equal(entry['data'], 0)
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=30)


def wait_for_job(store, key):
    deadline = time.monotonic() + 5
    while store.jobs[key]["state"] in ("queued", "running") and time.monotonic() < deadline:
        time.sleep(.01)
    job = store.jobs[key]
    assert job["state"] not in ("queued", "running"), job
    return job


@pytest.mark.parametrize('channels,encoding', [(4, 'black'), (4, 'gray'), (2, 'black')])
def test_star_u16_matches_full_range_uxp_without_changing_float_pixels(tmp_path, channels, encoding):
    store = Store(tmp_path)
    data = np.random.default_rng(383).random((261, 253, channels), dtype=np.float32)
    data[:3, :, -1] = np.array([0, .5, 1])[:, None]
    source = store.save(data)
    req = dict(op='processStars', image=source, settings=dict(reduction=dict(enabled=True)),
               starEncoding=encoding, packed16=True)
    result = wait_for_job(store, store.job(req))['result']
    assert result['packed16'] is True
    key = result['image']
    exact = store.get(key).copy()
    raw = b''.join(store.image_band(key, 'image', y, rows, 'u16') for y, rows in [(0, 223), (223, 38)])
    expected = np.floor(exact.astype(np.float64)*65535+.5)
    np.testing.assert_array_equal(np.frombuffer(raw, '<u2').reshape(data.shape), expected)
    assert store.image_band(key, 'image', 0, 261, 'f32') == exact.tobytes()
    np.testing.assert_array_equal(store.get(source), data)
    for image, y, rows, fmt in [(source, 0, 1, 'u16'), (key, 0, 1, 'u8'), (key, -1, 1, 'u16'),
                                (key, 260, 2, 'u16'), (key, 2, 0, 'f32')]:
        with pytest.raises(ValueError):
            store.image_band(image, 'image', y, rows, fmt)


@pytest.mark.parametrize('adaptive', [0, 1])
def test_glow_output_recombines_to_preview_and_releases_both_images(tmp_path, adaptive):
    store = Store(tmp_path)
    h, w = 128, 240
    key = store.create(w, h, 4)
    store.images[key]['upload16'] = True
    y, x = np.mgrid[:h, :w]
    peak = np.exp(-((x-80)**2+(y-51)**2)/14.)
    raw = np.full((h, w, 4), 65535, '<u2')
    raw[..., :3] = peak[..., None]*[63500, 46500, 25390]
    store.upload_band(key, 'image', dict(y=0, rows=h, format='u16'), raw.tobytes())
    settings = dict(reduction=dict(enabled=True, dim=.6, bright=.75),
                    glow=dict(enabled=True, adaptive=adaptive, strength=1.2, selection=0, radius=4))
    req = dict(op='processStars', settings=settings, packed16=True, resident=True, image=key)
    preview = wait_for_job(store, store.job(req))['result']
    output = wait_for_job(store, store.job(dict(req, splitGlow=True)))['result']
    dark, light = output['image'], output['glowImage']
    assert output['rgb16'] and store.get(light).shape == (h, w, 3)
    assert store.get(light).max() > 0
    a = store.get(dark)[..., :3]
    np.testing.assert_allclose(a+(1-a)*store.get(light), store.get(preview['image'])[..., :3], atol=1e-7)
    assert len(store.image_band(light, 'image', 0, h, 'u16')) == w*h*6
    store.delete(dark)
    assert set(store.images) == {key, preview['image']}
    store.delete(preview['image'])
    assert store.resident_bytes == 0
    np.testing.assert_array_equal(np.rint(store.get(key)*65535), raw)


def test_glow_output_rejects_transparency_and_disabled_glow(tmp_path):
    store = Store(tmp_path)
    for alpha in [0, 65535]:
        key = store.create(4, 3, 4)
        store.images[key]['upload16'] = True
        raw = np.zeros((3, 4, 4), '<u2')
        raw[..., 3] = 65535
        raw[0, 0, 3] = alpha
        store.upload_band(key, 'image', dict(y=0, rows=3, format='u16'), raw.tobytes())
        req = dict(op='processStars', image=key, splitGlow=True, packed16=True,
                   settings=dict(glow=dict(enabled=not alpha)))
        reply = wait_for_job(store, store.job(req))
        assert reply['state'] == 'error' and '独立辉光' in reply['error']
        assert set(store.images) == {key}
        store.delete(key)


@pytest.mark.parametrize('stop', ['during', 'after'])
def test_preview_reports_only_reusable_star_catalog_work(tmp_path, monkeypatch, stop):
    from backend import star_catalog

    store = Store(tmp_path)
    data = np.zeros((80, 90, 4), 'f4')
    data[..., 3] = 1
    data[35:41, 30:36, :3] = 1
    req = dict(op='processStars', image=store.save(data), packed16=True, waitForPreview=True,
               settings=dict(glow=dict(enabled=True, adaptive=1)))
    detect, illuminate = star_catalog.detect, star_catalog.illuminate
    starts = []
    scanning, scanned, resume, finish = (threading.Event() for _ in range(4))

    def scan(image, channels, check, progress=None):
        starts.append(1)
        if progress:
            progress(5, 21, True)
        scanning.set()
        assert resume.wait(5)
        check()
        return detect(image, channels, check)

    def select(catalog, selection, color, check):
        scanned.set()
        assert finish.wait(5)
        check()
        return illuminate(catalog, selection, color, check)

    monkeypatch.setattr(star_catalog, 'detect', scan)
    monkeypatch.setattr(star_catalog, 'illuminate', select)
    first = store.job(req)
    try:
        assert scanning.wait(5)
        assert store.status(first, None).get('cataloging')
        assert '5/21' in store.status(first, None)['message']
        assert '密集' in store.status(first, None)['message']
        if stop == 'after':
            resume.set()
            assert scanned.wait(5)
            assert not store.status(first, None).get('cataloging')
            assert '5/21' not in store.status(first, None)['message']
        store.signal_job(first, cancel=True)
    finally:
        resume.set()
        finish.set()
    assert wait_for_job(store, first)['state'] == 'canceled'
    assert not store.status(first, None).get('cataloging')
    req['settings']['glow']['strength'] = 1.5
    assert wait_for_job(store, store.job(req))['result']['selectedStars'] == 1
    assert len(starts) == (1 if stop == 'after' else 2)


def test_star_selection_is_preview_only_and_skips_inline_thumbnails(tmp_path):
    store = Store(tmp_path)
    data = np.zeros((80, 90, 4), 'f4')
    data[..., 3] = 1
    data[35:41, 30:36, :3] = 1
    key = store.save(data)
    req = dict(op='processStars', image=key, selectionOnly=True, preview=True, packed16=True,
               settings=dict(glow=dict(enabled=True, adaptive=1)))
    result = wait_for_job(store, store.job(req))['result']
    assert result['selectionOnly'] and result['selectedStars'] == 1
    assert 'preview' not in result and result['packed16']
    assert store.get(result['image'])[37, 32, 0] == 1
    store.delete(result['image'])
    for bad in [dict(preview=False), dict(glowBasis=True), dict(splitGlow=True)]:
        assert wait_for_job(store, store.job(dict(req, **bad)))['state'] == 'error'
    assert set(store.images) == {key}


@pytest.mark.parametrize('mode', ['reduction', 'glow'])
def test_gray_star_endpoints_and_additive_glow_preserve_negative_corrections(tmp_path, mode):
    from backend.star_processing import encode16, process_stars
    store = Store(tmp_path)
    h, w = 80, 113
    raw = np.full((h, w, 4), 32768, '<u2')
    raw[..., -1] = 65535
    raw[35:45, 45:56, :3] = [39000, 48000, 59000]
    raw[45:49, 45:56, :3] = [30000, 31100, 32400]
    key = store.create(w, h, 4)
    store.images[key]['upload16'] = True
    store.upload_band(key, 'image', dict(y=0, rows=h, format='u16'), raw.tobytes())
    settings = dict(reduction=dict(enabled=True, dim=.6, bright=.75),
                    glow=dict(enabled=True, adaptive=1, strength=1.2, selection=0, radius=4))
    req = dict(op='processStars', settings=settings, packed16=True, image=key, starEncoding='gray')
    flags = {mode+'Basis': True, 'glowCurve': True, 'jointBasis': True, 'basisChanges': True,
             'alternateBasis': True, 'previewRegion': [20, 15, 45, 52]}
    preview = wait_for_job(store, store.job(dict(req, **flags)))['result']
    assert preview[mode+'Basis'] and 'jointBasis' not in preview and 'basisChanges' not in preview
    for i, value in enumerate([0., 1.] if mode == 'reduction' else preview['glowBasis']):
        opts = dict(settings, **{mode: dict(settings[mode], strength=value)})
        exact = process_stars(store.get(key), opts, tmp_path, encoding='gray')[0]
        np.testing.assert_array_equal(store.basis_band(preview['image'], i, 0, h), encode16(exact[..., :3]))
    split = wait_for_job(store, store.job(dict(req, splitGlow=True)))['result']
    stars, glow = store.get(split['image']), store.get(split['glowImage'])
    assert glow[46, 52, 0] > 0 and stars[46, 52, 0] < .5
    np.testing.assert_allclose(stars[..., :3]+glow, store.get(preview['image'])[..., :3], atol=1e-7)
    assert np.array_equal(encode16(stars[46, 52, :3]), raw[46, 52, :3])


def test_native_ps16_upload_roundtrips_every_code_and_rejects_malformed_stripes(tmp_path, monkeypatch):
    from backend import star_processing
    server = LoopbackServer(('127.0.0.1', 0), Handler)
    server.token, server.store = 'test', Store(tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(path, body):
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        req = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/'+path, data,
                                     headers={'X-Star-Token': 'test'})
        with client.open(req, timeout=10) as response:
            return json.load(response)

    try:
        shape = dict(width=256, height=256, components=4)
        old = post('images', shape)
        assert 'upload16' not in old
        special = post('star-sources', dict(shape, upload16=True))
        assert 'upload16' not in special
        new = post('images', dict(shape, upload16=True))
        assert new['upload16'] is True
        key = new['id']
        codes = np.arange(65536, dtype='<u2').reshape(256, 256)
        rgb = np.repeat(codes[..., None], 3, axis=2)
        raw = rgb.tobytes()
        for route, opts, data in [
            ('images/'+old['id'], '&format=u16&opaque=1', raw),
            ('star-sources/'+special['id'], '&format=u16&opaque=1', raw),
            ('images/'+key, '&format=u16', raw),
            ('images/'+key, '&format=u16&opaque=1', raw[:-2]),
            ('images/'+key, '&format=f32', raw),
            ('images/'+key, '&format=u8', raw)
        ]:
            with pytest.raises(urllib.error.HTTPError) as error:
                post(route+'?y=0&rows=256'+opts, data)
            assert error.value.code == 400
            assert not server.store.images[key]['rows']
        assert post(f'images/{key}?y=0&rows=256&format=u16&opaque=1', raw)['ready']
        pixels = server.store.get(key)
        np.testing.assert_array_equal(pixels[..., :3], (rgb.astype('f8')/65535).astype('f4'))
        np.testing.assert_array_equal(pixels[..., 3], 1)
        assert not pixels.flags.writeable
        validated = []
        validate = star_processing.validate_image
        def observe(data):
            validated.append(data.shape)
            validate(data)
        monkeypatch.setattr(star_processing, 'validate_image', observe)
        for strength in (.3, .6):
            job = post('jobs', dict(op='processStars', image=key, packed16=True, reductionBasis=True,
                                    settings=dict(reduction=dict(enabled=True, strength=strength))))
            result = wait_for_job(server.store, job['id'])['result']
            assert result['reductionBasis'] and result['rgb16'] is True
            exact = server.store.get(result['image'])
            packed = server.store.image_band(result['image'], 'image', 0, 256, 'rgb16')
            assert packed == star_processing.encode16(exact[..., :3]).tobytes()
            assert server.store.image_band(result['image'], 'image', 0, 256, 'u16') == star_processing.encode16(exact).tobytes()
        job = post('jobs', dict(op='processStars', image=key, packed16=True, settings={}))
        identity = wait_for_job(server.store, job['id'])['result']
        assert server.store.image_band(identity['image'], 'image', 0, 256, 'rgb16') == raw
        assert not validated
        # A single partial alpha in the first stripe invalidates the shortcut.
        partial = post('images', dict(shape, upload16=True, opaque16=True))['id']
        rgba = np.full((128, 256, 4), 65535, dtype='<u2')
        rgba[1, 7, 3] -= 1
        assert not post(f'images/{partial}?y=0&rows=128&format=u16', rgba.tobytes())['ready']
        assert post(f'images/{partial}?y=128&rows=128&format=u16&opaque=1', rgb[128:].tobytes())['ready']
        job = post('jobs', dict(op='processStars', image=partial, packed16=True, reductionBasis=True,
                                opaque16=True, rgb16=True, settings=dict(reduction=dict(enabled=True))))
        result = wait_for_job(server.store, job['id'])['result']
        assert 'reductionBasis' not in result
        assert 'rgb16' not in result
        with pytest.raises(ValueError, match='格式'):
            server.store.image_band(result['image'], 'image', 0, 256, 'rgb16')
        assert validated == [(256, 256, 4)]
        assert server.store.get(result['image'])[1, 7, 3] == np.float32(65534/65535)
        key = post('images', dict(shape, upload16=True, components=2))['id']
        gray = np.stack([codes, 65535-codes], axis=-1)
        assert post(f'images/{key}?y=0&rows=256&format=u16', gray.tobytes())['ready']
        np.testing.assert_array_equal(server.store.get(key), (gray.astype('f8')/65535).astype('f4'))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


def test_release_cannot_unmap_an_upload_while_converting_its_pixels(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    store = Store(tmp_path)
    key = store.create(8, 4, 4)
    store.images[key]['upload16'] = True
    mapping = store.images[key]['data']._mmap
    started, resume = threading.Event(), threading.Event()
    divide = np.divide

    def pause(*args, **kwargs):
        started.set()
        if not resume.wait(5) or mapping.closed:
            raise ValueError('upload buffer unavailable')
        return divide(*args, **kwargs)

    monkeypatch.setattr(np, 'divide', pause)
    with LoopbackServer(('127.0.0.1', 0), Handler) as server, ThreadPoolExecutor(2) as pool:
        server.store, server.token = store, 'test'
        server.timeout = 5
        listener = pool.submit(server.handle_request)
        url = f'http://127.0.0.1:{server.server_port}/images/{key}?y=0&rows=4&format=u16'
        req = urllib.request.Request(url, bytes(8*4*4*2), headers={'X-Star-Token': 'test'})
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        response = pool.submit(client.open, req, timeout=5)
        try:
            assert started.wait(3)
            listener.result(timeout=2)
            release = pool.submit(store.delete, key)
            with pytest.raises(TimeoutError):
                release.result(timeout=.1)
            assert not mapping.closed
        finally:
            resume.set()
        with response.result(timeout=3) as result:
            assert json.load(result)['ready']
        release.result(timeout=3)
        assert mapping.closed and key not in store.images


def test_star_u16_exact_at_and_around_every_rounding_boundary():
    from backend.star_processing import encode16
    middle = ((np.arange(65535)+.5)/65535).astype(np.float32)
    samples = np.stack([np.nextafter(middle, np.float32(0)), middle, np.nextafter(middle, np.float32(1))])
    for block in (samples, samples[:, ::2], samples.T):
        np.testing.assert_array_equal(encode16(block), np.floor(block.astype(np.float64)*65535+.5))


@pytest.mark.parametrize('args', [dict(packed16=True, starEncoding='signed'), dict(packed16=False),
                                  dict(packed16=True, scale=.5), {}])
def test_u16_requires_negotiated_normalized_output(tmp_path, args):
    store = Store(tmp_path)
    source = store.save(np.ones((8, 10, 4), np.float32))
    result = wait_for_job(store, store.job(dict(op='processStars', image=source, settings={}, **args)))['result']
    assert 'packed16' not in result
    with pytest.raises(ValueError):
        store.image_band(result['image'], 'image', 0, 8, 'u16')


def test_resident_star_results_bound_overlap_without_evicting_an_active_reader(tmp_path, monkeypatch):
    image = np.random.default_rng(15).random((20, 15, 4), dtype=np.float32)
    store = Store(tmp_path)
    monkeypatch.setattr(store, 'star_result_budget', image.nbytes*2)
    source = store.save(image)
    req = dict(op='processStars', image=source, settings={}, resident=True, packed16=True)
    def render(**changes):
        result = wait_for_job(store, store.job(dict(req, **changes)))['result']
        np.testing.assert_array_equal(store.get(result['image']), image)
        return result['image']
    first, second, extra = render(), render(), render()
    assert store.resident_bytes == 2*image.nbytes
    assert all(not (tmp_path/f'{key}.npy').exists() for key in (first, second))
    assert (tmp_path/f'{extra}.npy').exists()
    assert not store.get(first).flags.writeable
    store.delete(first)
    assert store.resident_bytes == image.nbytes
    fourth = render()
    assert store.image_band(second, 'image', 0, 20, 'f32') == image.tobytes()
    packed = store.image_band(extra, 'image', 0, 20, 'u16')
    assert store.image_band(fourth, 'image', 0, 20, 'u16') == packed
    for key in [fourth, extra, second]:
        store.delete(key)
    expected = np.floor(image.astype(np.float64)*65535+.5).astype('<u2')
    assert len(packed) == expected.nbytes and bytes(packed) == expected.tobytes()
    assert store.resident_bytes == 0
    legacy = render(resident=False)
    assert (tmp_path/f'{legacy}.npy').exists()
    store.delete(legacy)
    store.delete(source)
    assert not store.images and not list(tmp_path.glob('*.npy'))


def test_in_memory_star_output_never_borrows_a_mutable_source_or_costly_parent(tmp_path):
    store = Store(tmp_path)
    source = store.save(np.full((10, 10, 4), .35, np.float32))
    image = store.get(source)
    for array in [image, image[1:4], np.ones((20, 30, 4), np.float32)[:2]]:
        key = store.save_star_result(array)
        assert store.resident_bytes == 0
        assert not np.shares_memory(store.get(key), array)
        assert array.flags.writeable
        store.delete(key)


@pytest.mark.parametrize('cancel', [False, True])
def test_abandoned_star_postprocessing_releases_resident_result(tmp_path, monkeypatch, cancel):
    store = Store(tmp_path)
    image = store.save(np.ones((16, 20, 4), np.float32))
    started, finish = threading.Event(), threading.Event()
    def stop_after_save(*args, curved):
        assert not curved
        started.set()
        assert finish.wait(4)
        if not cancel:
            raise ValueError('postprocessing failed')
        return {'mode': 'reduction', 'glow': None}
    monkeypatch.setattr('backend.star_processing.star_basis', stop_after_save)
    key = store.job(dict(op='processStars', image=image, settings={'reduction': dict(enabled=True)},
                         reductionBasis=True, resident=True))
    assert started.wait(4)
    if cancel:
        store.jobs[key]['cancel'] = True
    finish.set()
    job = wait_for_job(store, key)
    assert job['state'] == ('canceled' if cancel else 'error')
    assert 'result' not in job
    assert set(store.images) == {image}
    assert store.resident_bytes == 0 and store.basis is None


@pytest.mark.parametrize("payload", [{}, None, [], "extract", 1, {"op": None}, {"op": 1}, {"op": ""}, {"op": "  "}])
def test_malformed_job_is_rejected_before_enqueue(tmp_path, payload):
    store = Store(tmp_path)
    with pytest.raises(ValueError, match="op"):
        store.job(payload)
    assert store.jobs == {}


def test_queued_stack_cancellation_skips_decode_and_reservation(tmp_path, monkeypatch):
    from backend import stacking
    def unexpected(*args):
        raise RuntimeError('canceled request started stacking')
    monkeypatch.setattr(stacking, 'stack', unexpected)
    store = Store(tmp_path)
    with store.worker:
        key = store.job(dict(op='stack'))
        store.signal_job(key, cancel=True)
    job = wait_for_job(store, key)
    assert job['state'] == 'canceled' and 'result' not in job and 'error' not in job


@pytest.mark.parametrize('real_error', [False, True])
def test_stack_cancel_keeps_real_io_errors_but_reports_acknowledged_cancels_as_canceled(tmp_path, monkeypatch, real_error):
    from backend import stacking
    store = Store(tmp_path)
    ready, release = threading.Event(), threading.Event()
    def stack(request, work, progress, message, cancelled):
        ready.set()
        assert release.wait(5)
        if real_error:
            raise OSError('save failed')
        if cancelled():
            raise InterruptedError('堆栈已取消。')
        return {}
    monkeypatch.setattr(stacking, 'stack', stack)
    key = store.job(dict(op='stack'))
    assert ready.wait(5)
    store.signal_job(key, cancel=True)
    release.set()
    job = wait_for_job(store, key)
    if real_error:
        assert job['state'] == 'error' and 'save failed' in job['error']
    else:
        assert job['state'] == 'canceled' and 'result' not in job and 'error' not in job


def test_failed_jobs_finish_and_do_not_block_valid_work(tmp_path):
    store = Store(tmp_path)
    for request in [{"op": "unknown"}, {"op": "extract"}, {"op": "processStars"}]:
        job = wait_for_job(store, store.job(request))
        assert job["state"] == "error", job
        assert job["error"]
    image = np.full((2, 3, 4), .25, dtype=np.float32)
    image[..., 3] = 1
    key = store.save(image)
    job = wait_for_job(store, store.job(dict(op="processStars", image=key, settings={})))
    assert job["state"] == "done", job
    np.testing.assert_array_equal(store.get(job["result"]["image"]), image)


def test_settled_job_release_is_idempotent_and_never_cancels_or_deletes_pixels(tmp_path):
    server = LoopbackServer(('127.0.0.1', 0), Handler)
    server.token, server.store = 'test', Store(tmp_path)
    store = server.store
    image = store.save(np.ones((3,4,3), dtype='f4'))
    entry = store.jobs['a'] = dict(state='running',progress=.5)
    store.jobs['b'] = dict(state='done', result=dict(image=image))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    def request(action=''):
        url = f'http://127.0.0.1:{server.server_port}/jobs/a'+action
        req = urllib.request.Request(url, headers={'X-Star-Token':'test'}, data=b'{}' if action else None)
        with urllib.request.urlopen(req, timeout=3) as response:
            return json.load(response)
    try:
        assert not request('/release')['released']
        assert store.jobs['a']==dict(state='running',progress=.5)
        entry.update(state='done',result=dict(image=image,preview='image-data'))
        result=request()
        assert request()==result
        assert request('/release')['released'] and not request('/release')['released']
        assert list(store.jobs)==['b']
        assert result['result']['preview']=='image-data'
        assert store.get(image).shape==(3,4,3)
    finally:
        server.shutdown();server.server_close();thread.join(timeout=3)
        store.release_images()


def test_jobs_http_rejects_bad_bodies_and_recovers(tmp_path):
    server = LoopbackServer(("127.0.0.1", 0), Handler)
    server.token = "test-token"
    server.store = Store(tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    def post(body):
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/jobs", data=body,
                                         headers={"X-Star-Token": server.token, "Content-Type": "application/json"})
        return urllib.request.urlopen(request, timeout=3)
    try:
        for body in [b"{}", b"null", b"[]", b'"extract"', b'{"op": null}', b'{"op": ""}', b"{invalid"]:
            with pytest.raises(urllib.error.HTTPError) as error:
                post(body)
            assert error.value.code == 400
            assert json.load(error.value)["error"]
        assert server.store.jobs == {}
        image = np.full((2, 3, 4), .25, dtype=np.float32)
        image[..., 3] = 1
        key = server.store.save(image)
        with post(json.dumps(dict(op="processStars", image=key, settings={})).encode()) as response:
            job_id = json.load(response)["id"]
        assert wait_for_job(server.store, job_id)["state"] == "done"
        health = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/health",
                                        headers={"X-Star-Token": server.token})
        with urllib.request.urlopen(health, timeout=3) as response:
            manifest = json.loads((Path(__file__).resolve().parents[1] / "plugin/manifest.json").read_text(encoding="utf-8"))
            session = server.store.session
            assert json.load(response) == {"ok": True, "version": manifest["version"], "session": session}
            assert session and session != server.token and session != Store(tmp_path / "next").session
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=3)


def test_starnet_http_endpoints_authenticate_before_inspecting_paths(tmp_path, monkeypatch):
    calls = []
    def inspect(path):
        calls.append(('info', path))
        return {'installation': {'ready': False, 'missing': ['StarNet2_weights.onnx']}}
    def discover(current):
        calls.append(('discover', current))
        return {'executable': None}
    monkeypatch.setattr('backend.server.starnet_info', inspect)
    monkeypatch.setattr('backend.starnet_install.discover_starnet', discover)
    server = LoopbackServer(('127.0.0.1', 0), Handler)
    server.token = 'test-token'
    server.store = Store(tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def post(path, body, token=None):
        headers = {'Content-Type': 'application/json'}
        if token is not None:
            headers['X-Star-Token'] = token
        request = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/{path}',
                                         data=body, headers=headers)
        return opener.open(request, timeout=3)
    try:
        for path in ['starnet-info', 'starnet-discover']:
            for token in [None, 'incorrect-token']:
                with pytest.raises(urllib.error.HTTPError) as error:
                    post(path, b'', token)
                assert error.value.code == 403
                assert json.load(error.value)['error']
        assert calls == []
        with post('starnet-info', b'{"executable":"test-starnet2.exe"}', server.token) as response:
            assert json.load(response)['installation']['ready'] is False
        with post('starnet-discover', b'{"current":"test-starnet++.exe"}', server.token) as response:
            assert json.load(response) == {'executable': None}
        assert calls == [('info', 'test-starnet2.exe'), ('discover', 'test-starnet++.exe')]
        assert server.store.jobs == {}
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=3)


def test_ordinary_upload_distinguishes_nonfinite_and_finite_hdr_without_accepting_or_clipping(tmp_path):
    server = LoopbackServer(('127.0.0.1', 0), Handler)
    server.token = 'test-token'
    server.store = Store(tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def post(path, payload):
        request = urllib.request.Request(f'http://127.0.0.1:{server.server_port}'+path,
            data=payload, headers={'X-Star-Token': server.token})
        return opener.open(request, timeout=3)
    try:
        for value in [float('nan'), float('inf'), -float('inf'), -.125, 1.25]:
            with post('/images', b'{"width":2,"height":1,"components":3}') as response:
                key = json.load(response)['id']
            image = np.full((1, 2, 3), .3, dtype='<f4')
            image[0, 1, 2] = value
            with pytest.raises(urllib.error.HTTPError) as error:
                post(f'/images/{key}?y=0&rows=1', image.tobytes())
            assert error.value.code == 400
            message = json.load(error.value)['error']
            assert ('非有限值' in message) == (not np.isfinite(value))
            assert ('保留原图/母版' in message) == bool(np.isfinite(value))
            entry = server.store.images[key]
            assert entry['ready'] is False and entry['rows'] == 0
            np.testing.assert_array_equal(entry['data'], 0)
            valid = np.array([[[0., .1, 1.], [.25, .5, .75]]], dtype='<f4')
            with post(f'/images/{key}?y=0&rows=1', valid.tobytes()) as response:
                assert json.load(response) == {'ready': True}
            np.testing.assert_array_equal(server.store.get(key).view('u4'), valid.view('u4'))
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=3)


def test_starnet_http_reports_incomplete_installation_and_preserves_current_cpu(tmp_path, monkeypatch):
    modern = tmp_path / 'modern'
    modern.mkdir()
    exe = modern / 'starnet2.exe'
    exe.write_bytes(b'test executable')
    (modern / 'LICENSE.txt').write_text('Test license', encoding='utf-8')
    cpu = tmp_path / 'cpu'
    cpu.mkdir()
    current = cpu / 'starnet++.exe'
    current.write_bytes(b'test executable')
    (cpu / 'starnet2_weights.pb').write_bytes(b'test weights')
    monkeypatch.setattr('backend.starnet_install.known_locations', lambda: [exe])
    server = LoopbackServer(('127.0.0.1', 0), Handler)
    server.token = 'test-token'
    server.store = Store(tmp_path / 'jobs')
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def post(path, body):
        request = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/{path}',
            data=json.dumps(body).encode(), headers={'X-Star-Token': server.token, 'Content-Type': 'application/json'})
        return opener.open(request, timeout=3)
    try:
        with post('starnet-info', {'executable': str(exe)}) as response:
            info = json.load(response)
        assert info['installation']['ready'] is False
        assert info['installation']['missing'] == ['StarNet2_weights.onnx']
        assert info['license'] == 'Test license'
        assert len(info['license_sha256']) == 64
        with post('starnet-discover', {'current': str(current)}) as response:
            selected = json.load(response)
        assert selected['executable'] == str(current)
        assert selected['modern'] is False
        assert selected['preserved'] is True
        assert selected['installation']['ready'] is True
        with pytest.raises(urllib.error.HTTPError) as error:
            post('starnet-info', {'executable': str(tmp_path / 'missing.exe')})
        assert error.value.code == 400
        assert json.load(error.value)['error']
        assert server.store.jobs == {}
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=3)


def test_extract_write_error_reclaims_both_results(tmp_path, monkeypatch):
    store = Store(tmp_path)
    key = store.save(np.full((6, 8, 4), .4, 'f4'))
    monkeypatch.setattr('backend.server.starnet', lambda colors, *args: colors * .9)
    flush = np.memmap.flush
    def fail_second(image):
        if len(store.images) == 3:
            raise OSError('disk full')
        flush(image)
    monkeypatch.setattr(np.memmap, 'flush', fail_second)
    job = wait_for_job(store, store.job(dict(op='extract', image=key)))
    assert job['state'] == 'error' and 'disk full' in job['error']
    assert set(store.images) == {key} and list(tmp_path.glob('*.npy')) == [tmp_path/f'{key}.npy']


@pytest.mark.parametrize('channels,opaque,preserve', [(4, True, False), (4, False, True), (2, True, True)])
def test_extract_packed16_matches_original_uxp_rounding(tmp_path, monkeypatch, channels, opaque, preserve):
    store = Store(tmp_path)
    key = store.create(48, 12, channels)
    store.images[key]['upload16'] = True
    data = np.random.default_rng(83).integers(65536, size=(12, 48, channels), dtype='<u2')
    if opaque:
        data[..., -1] = 65535
    store.upload_band(key, 'image', dict(y=0, rows=12, format='u16'), data.tobytes())
    monkeypatch.setattr('backend.server.starnet', lambda colors, *args: colors*.75+.125)
    req = dict(op='extract', image=key, packed16=True, preserveModelBackground=preserve)
    result = wait_for_job(store, store.job(req))['result']
    assert result['packed16'] and result.get('rgb16', False) == (opaque and channels == 4)
    for output in ('background', 'stars'):
        image = result[output]
        fmt = 'rgb16' if result.get('rgb16') else 'u16'
        raw = store.image_band(image, 'image', 0, 12, fmt)
        full = store.get(image)
        expected = full[..., :3] if fmt == 'rgb16' else full
        np.testing.assert_array_equal(np.frombuffer(raw, '<u2').reshape(expected.shape), np.floor(expected.astype('f8')*65535+.5))
        np.testing.assert_array_equal(full[..., -1], store.get(key)[..., -1])


@pytest.mark.parametrize('when', ['queued', 'running', 'saving', 'discard'])
def test_extract_cancellation_releases_only_job_artifacts(tmp_path, monkeypatch, when):
    store = Store(tmp_path)
    key = store.save(np.full((6, 8, 4), .6, 'f4'))
    launched, resume = threading.Event(), threading.Event()
    def engine(colors, folder, *args):
        (folder/'input.tif').write_bytes(b'input')
        launched.set()
        assert resume.wait(3)
        (folder/'starless.tif').write_bytes(b'output')
        if when in ('running', 'discard'):
            assert args[-1]()
        return colors * .8
    monkeypatch.setattr('backend.server.starnet', engine)
    request = dict(op='extract', image=key)
    with store.worker:
        job_id = store.job(request)
        if when == 'queued':
            store.signal_job(job_id, cancel=True)
    if when != 'queued':
        assert launched.wait(3)
        if when == 'discard':
            store.delete(key)
            assert key in store.images
        elif when == 'saving':
            save = store.save
            def cancel_on_save(image):
                store.signal_job(job_id, cancel=True)
                return save(image)
            monkeypatch.setattr(store, 'save', cancel_on_save)
        else:
            store.signal_job(job_id, cancel=True)
    resume.set()
    job = wait_for_job(store, job_id)
    assert job['state'] == 'canceled' and 'result' not in job
    assert launched.is_set() == (when != 'queued')
    assert not list((tmp_path/job_id).glob('*.tif'))
    assert set(store.images) == (set() if when == 'discard' else {key})
    assert len(list(tmp_path.glob('*.npy'))) == len(store.images)


def test_extract_preserved_model_runs_engine_once_and_returns_signed_values(tmp_path, monkeypatch):
    calls = []
    predicted = np.array([[[.3, .2, .4], [.1, .3, .2]]], dtype=np.float32)
    def engine(*args):
        calls.append(args)
        return predicted.copy()
    monkeypatch.setattr('backend.server.starnet', engine)
    store = Store(tmp_path)
    image = np.array([[[.1, .5, .2, .8], [.4, .1, .3, 1]]], dtype=np.float32)
    key = store.save(image)
    for encoding in ['gray', 'signed']:
        job = wait_for_job(store, store.job(dict(op='extract', image=key,
            preserveModelBackground=True, starEncoding=encoding)))
        assert job['state'] == 'done', job
        assert job['result']['starEncoding'] == encoding
        background = store.get(job['result']['background'])
        stars = store.get(job['result']['stars'])
        np.testing.assert_array_equal(background[..., :3], predicted)
        delta = stars[..., :3]*2-1 if encoding == 'gray' else stars[..., :3]
        np.testing.assert_allclose(predicted+delta, image[..., :3], atol=1e-7)
    assert len(calls) == 2  # Exactly one inference per selected representation.


def test_gray_processing_http_decodes_before_adjusting_stars(tmp_path):
    store = Store(tmp_path)
    signed = np.array([[[-.15, .2, .3, .8], [.1, -.2, .15, 1]]], dtype=np.float32)
    encoded = signed.copy()
    encoded[..., :3] = (signed[..., :3]+1)/2
    key = store.save(encoded)
    job = wait_for_job(store, store.job(dict(op='processStars', image=key,
        starEncoding='gray', settings={'curve': {'enabled': True, 'exposure': 1}}, preview=False)))
    assert job['state'] == 'done', job
    result = store.get(job['result']['image'])
    delta = result[..., :3]*2-1
    negative = signed[..., :3] < 0
    np.testing.assert_allclose(delta[negative], signed[..., :3][negative], atol=6e-8)
    assert np.all(delta[~negative] > signed[..., :3][~negative])
    np.testing.assert_array_equal(result[..., 3], signed[..., 3])


def test_full_processing_returns_curve_without_png(tmp_path):
    store = Store(tmp_path)
    key = store.save(np.full((8, 12, 3), .2, dtype=np.float32))
    job = wait_for_job(store, store.job(dict(op="processStars", image=key,
                                           settings={"curve": {"enabled": True, "midtones": .6}}, preview=False)))
    assert job["state"] == "done", job
    assert "preview" not in job["result"]
    assert len(job["result"]["curve"]) == 256
    assert job["result"]["curve"][128] > .5


@pytest.mark.parametrize('glow', [False, True])
def test_reduction_basis_is_opaque_rgb16_with_the_last_exact_halo(tmp_path, glow):
    from backend.star_processing import process_stars
    store = Store(tmp_path)
    data = np.random.default_rng(3).random((59, 83, 4), dtype=np.float32)
    data[..., 3] = 1
    src = store.save(data)
    reduction = dict(enabled=True, strength=.45, radius=1.4, threshold=.03, protect=.85)
    opts = dict(reduction=reduction, glow=dict(enabled=glow, radius=1.2, strength=.77))
    request = dict(op='processStars', image=src, settings=opts, reductionBasis=True)
    result = wait_for_job(store, store.job(request))['result']
    assert result['reductionBasis'] is True
    if glow:
        assert 0 < result['haloReuseLimit'] <= 1
    else:
        assert 'haloReuseLimit' not in result
    exact, _ = process_stars(data, opts, tmp_path)
    key = result['image']
    np.testing.assert_array_equal(store.get(key), exact)
    assert len(store.images) == 2
    server = LoopbackServer(('127.0.0.1', 0), Handler)
    server.store, server.token = store, 'p0-test'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def band(image, end, y=0, rows=59):
        url = f'http://127.0.0.1:{server.server_port}/star-basis/{image}?end={end}&y={y}&rows={rows}'
        req = urllib.request.Request(url, headers={'X-Star-Token': 'p0-test'})
        with opener.open(req, timeout=10) as response:
            return np.frombuffer(response.read(), '<u2').reshape(rows, 83, 3)
    try:
        for end in (0, 1):
            out, _ = process_stars(data, dict(reduction=dict(reduction, strength=end)), tmp_path)
            rgb = out[..., :3]
            if glow:
                halo = store.processing_cache['glow']['halo']
                rgb += (1-rgb)*(-np.expm1(-.77*halo))
            expected = np.floor(rgb.astype(np.float64)*65535+.5)
            actual = np.concatenate([band(key, end, 0, 31), band(key, end, 31, 28)])
            np.testing.assert_array_equal(actual, expected)
        for end, y, rows in [(2, 0, 1), (1, -1, 1), (0, 0, 60), (0, 1, 0)]:
            with pytest.raises(urllib.error.HTTPError):
                band(key, end, y, rows)
        with pytest.raises(urllib.error.HTTPError):
            band(src, 0)
        with store.worker, pytest.raises(urllib.error.HTTPError):
            band(key, 0)
        np.testing.assert_array_equal(store.get(key), exact)
        np.testing.assert_array_equal(store.get(src), data)
        wait_for_job(store, store.job(dict(request, image=store.save(data*.75))))
        with pytest.raises(urllib.error.HTTPError):
            band(key, 1)
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=10)


def test_changed_basis_only_for_negotiated_packed_results_of_current_source(tmp_path):
    store = Store(tmp_path)
    image = np.zeros((34, 65, 4), np.float32)
    image[..., 3] = 1
    image[0, 0, :3] = [.5, 1., .9]
    src = store.save(image)
    req = dict(op='processStars', image=src, settings=dict(reduction=dict(enabled=True), glow=dict(enabled=True)),
               reductionBasis=True, packed16=True, basisChanges=True)
    for override in [dict(packed16=False), dict(basisChanges=False)]:
        old = wait_for_job(store, store.job({**req, **override}))['result']
        assert 'basisChanges' not in old
        with pytest.raises(ValueError):
            store.basis_band(old['image'], 'changes', 0, 34)
    current = wait_for_job(store, store.job(req))['result']
    assert current['basisChanges'] is True
    key = current['image']
    assert store.basis_band(key, 'changes', 1, 33) == bytes(4)
    raw = store.basis_band(key, 'changes', 0, 1)
    assert len(raw) == 20 and int.from_bytes(raw[:4], 'little') == 1
    for y, rows in [(-1, 2), (0, 0), (33, 2)]:
        with pytest.raises(ValueError):
            store.basis_band(key, 'changes', y, rows)
    store.delete(src)
    with pytest.raises(ValueError):
        store.basis_band(key, 'changes', 0, 1)


def test_two_basis_reads_serialize_but_do_not_wait_for_a_new_job(tmp_path, monkeypatch):
    from backend import star_processing
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    store = Store(tmp_path)
    src = store.save(np.ones((8, 12, 4), dtype=np.float32))
    result = wait_for_job(store, store.job(dict(op="processStars", image=src, reductionBasis=True,
                                                 settings={'reduction': {'enabled': True}})))['result']
    key = result['image']
    started, finish = threading.Event(), threading.Event()
    original = star_processing.star_basis_band

    def stripe(*args):
        started.set()
        assert finish.wait(5)
        return original(*args)

    monkeypatch.setattr(star_processing, 'star_basis_band', stripe)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(store.basis_band, key, 1, 0, 5)
        assert started.wait(3)
        second = pool.submit(store.basis_band, key, 1, 5, 3)
        try:
            with pytest.raises(TimeoutError):
                second.result(timeout=.1)
        finally:
            finish.set()
        assert first.result().shape == (5, 12, 3)
        assert second.result().shape == (3, 12, 3)
    with store.worker, pytest.raises(ValueError, match='正在更新'):
        store.basis_band(key, 1, 0, 5)


@pytest.mark.parametrize("delete_source", [True, False])
def test_reduction_basis_deletion_waits_only_for_inflight_stripe(tmp_path, monkeypatch, delete_source):
    from backend import star_processing
    from concurrent.futures import ThreadPoolExecutor
    store = Store(tmp_path)
    src = store.save(np.ones((8, 12, 4), dtype=np.float32))
    result = wait_for_job(store, store.job(dict(op="processStars", image=src, reductionBasis=True,
                                                 settings={'reduction': {'enabled': True}})))['result']
    key = result["image"]
    started, finish, deleting = threading.Event(), threading.Event(), threading.Event()
    original = star_processing.star_basis_band

    def stripe(*args):
        started.set()
        assert finish.wait(5)
        return original(*args)

    def delete():
        deleting.set()
        store.delete(src if delete_source else key)

    monkeypatch.setattr(star_processing, 'star_basis_band', stripe)
    with ThreadPoolExecutor(max_workers=2) as pool:
        read = pool.submit(store.basis_band, key, 1, 0, 5)
        assert started.wait(3)
        removal = pool.submit(delete)
        assert deleting.wait(3)
        try:
            assert not removal.done()
        finally:
            finish.set()
        assert read.result().shape == (5, 12, 3)
        removal.result()
    assert store.basis is None
    with pytest.raises(ValueError, match="已失效"):
        store.basis_band(key, 1, 0, 5)


@pytest.mark.parametrize('cancel', [True, False])
def test_star_wait_returns_the_patch_then_the_terminal_state_without_holding_the_worker(tmp_path, monkeypatch, cancel):
    from backend import star_processing as stars
    from concurrent.futures import ThreadPoolExecutor
    store = Store(tmp_path)
    key = store.save(np.ones((200, 400, 4), dtype=np.float32))
    box = [120, 30, 220, 130]
    settings = dict(reduction=dict(enabled=True))
    region, finish = threading.Event(), threading.Event()
    original, full = stars.preview_region, stars.process_stars

    def pause(*args):
        assert region.wait(5)
        return original(*args)

    def hold(pixels, *args, **kwargs):
        if pixels.shape == (200, 400, 4):
            assert finish.wait(5)
        return full(pixels, *args, **kwargs)

    monkeypatch.setattr(stars, 'preview_region', pause)
    monkeypatch.setattr(stars, 'process_stars', hold)
    with LoopbackServer(('127.0.0.1', 0), Handler) as server, ThreadPoolExecutor(max_workers=2) as pool:
        server.store, server.token = store, 'test-wait'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(path, body=None, method=None):
            req = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/jobs'+path,
                                         data=json.dumps(body).encode() if body else None,
                                         headers={'X-Star-Token': server.token}, method=method)
            with urllib.request.urlopen(req, timeout=3) as res:
                return json.load(res)

        waiting = threading.Event()
        wait_for = store.changed.wait_for

        def observed(predicate, timeout):
            assert 0 < timeout <= .15
            if not predicate():
                waiting.set()
            return wait_for(predicate, timeout)

        monkeypatch.setattr(store.changed, 'wait_for', observed)
        try:
            created = request('', dict(op='processStars', image=key, settings=settings, reductionBasis=True,
                                       packed16=True, previewRegion=box, waitForPreview=True))
            assert created['waitForPreview'] is True
            route = '/'+created['id']
            assert request(route+'?wait=region')['state'] == 'running'
            waiting.clear()
            first = pool.submit(request, route+'?wait=region')
            assert waiting.wait(2)
            region.set()
            assert first.result()['region'] == box
            assert request(route+'?wait=region')['region'] == box
            waiting.clear()
            last = pool.submit(request, route+'?wait=done')
            assert waiting.wait(2)
            if cancel:
                request(route, method='DELETE')
            finish.set()
            terminal = last.result()
            assert terminal['state'] == ('canceled' if cancel else 'done')
            assert 'region' not in terminal
            assert request(route+'?wait=region') == terminal
        finally:
            region.set()
            finish.set()
            server.shutdown()
            thread.join(3)


@pytest.mark.parametrize('action', ['finish', 'cancel', 'timeout', 'unavailable', 'delete', 'early'])
def test_drag_can_release_a_deferred_frame_without_starting_a_second_job(tmp_path, monkeypatch, action):
    from backend import star_processing as stars
    store = Store(tmp_path)
    pixels = np.ones((120, 152, 4), np.float32)
    key = store.save(pixels)
    box = [40, 32, 90, 66]
    work, waits = [], []
    start, resume = threading.Event(), threading.Event()
    def preview(*args):
        if action == 'early':
            assert resume.wait(3)
        return None if action == 'unavailable' else np.zeros((34, 50, 4), 'u2')
    def render(*args, **kwargs):
        work.append(True)
        return pixels.copy(), {}
    def wait_for(predicate, timeout):
        waits.append(timeout)
        start.set()
        if action == 'timeout':
            return False
        return original(predicate, 3)
    original = store.changed.wait_for
    monkeypatch.setattr(stars, 'process_stars', render)
    monkeypatch.setattr(stars, 'preview_region', preview)
    monkeypatch.setattr(store.changed, 'wait_for', wait_for)
    with LoopbackServer(('127.0.0.1', 0), Handler) as server:
        server.store, server.token = store, 'test-hold'
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
        thread.start()
        def send(path, body=None, method=None):
            req = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/jobs'+path,
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers={'X-Star-Token': server.token}, method=method)
            with urllib.request.urlopen(req, timeout=3) as res:
                return json.load(res)
        try:
            created = send('', dict(op='processStars', image=key, settings=dict(glow=dict(enabled=True)),
                                    glowBasis=True, packed16=True, previewRegion=box,
                                    waitForPreview=True, deferFull=True))
            assert created['deferFull'] is True
            route = '/'+created['id']
            if action == 'early':
                assert send(route+'/finish', {}) == {'ok': True}
                resume.set()
            elif action not in ('timeout', 'unavailable'):
                assert start.wait(2)
                assert send(route)['region'] == box and not work
                if action == 'finish':
                    assert send(route+'/finish', {}) == {'ok': True}
                elif action == 'cancel':
                    send(route, method='DELETE')
                else:
                    store.delete(key)
            end = wait_for_job(store, created['id'])
            if action in ('unavailable', 'early'):
                assert not waits
            else:
                # Adding .245 to the clock then subtracting it can round up by one clock ULP.
                assert len(waits) == 1 and 0 < waits[0] <= .245 + math.ulp(time.monotonic())
            if action in ('delete', 'cancel'):
                assert end['state'] == 'canceled' and not work
            else:
                assert end['state'] == 'done' and len(work) == 1
                np.testing.assert_array_equal(store.get(end['result']['image']), pixels)
            assert not store.star_regions and len(store.jobs) == 1 and 'deferFull' not in end
            assert send(route+'/finish', {}) == {'ok': True}
        finally:
            resume.set()
            server.shutdown()
            thread.join(3)


@pytest.mark.parametrize('cancel', [True, False])
def test_region_is_private_to_the_running_job_and_never_its_result(tmp_path, monkeypatch, cancel):
    from backend import star_processing
    store = Store(tmp_path)
    source = np.random.default_rng(17).random((340, 460, 4), dtype=np.float32)
    source[..., 3] = 1
    src = store.save(source)
    box = [20, 0, 170, 155]
    settings = dict(reduction=dict(enabled=True, strength=.34), glow=dict(enabled=True, radius=1.5))
    exact, _ = star_processing.process_stars(source, settings, tmp_path)
    full_started, release = threading.Event(), threading.Event()
    process = star_processing.process_stars
    def pause(image, *args, **kwargs):
        if image.shape == source.shape:
            full_started.set()
            assert release.wait(10)
        return process(image, *args, **kwargs)
    monkeypatch.setattr(star_processing, 'process_stars', pause)
    server = LoopbackServer(('127.0.0.1', 0), Handler)
    server.store, server.token = store, 'preview-test'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def get(path, token=server.token, method='GET'):
        url = f'http://127.0.0.1:{server.server_port}/jobs/{path}'
        req = urllib.request.Request(url, headers={'X-Star-Token': token}, method=method)
        with opener.open(req, timeout=5) as response:
            return response.read()
    try:
        key = store.job(dict(op='processStars', image=src, settings=settings, packed16=True,
                             reductionBasis=True, previewRegion=box))
        assert full_started.wait(5)
        status = json.loads(get(key))
        assert status['state'] == 'running' and status['region'] == box
        assert 'result' not in status and list(store.images) == [src]
        raw = np.frombuffer(get(key+'/region'), '<u2').reshape(155, 150, 4)
        # A transient RGB16 patch may round once differently. The complete
        # float32 result below still has to match the exact pipeline bitwise.
        expected = star_processing.encode16(exact[:120, 52:138])
        np.testing.assert_allclose(raw[:120, 32:-32, :3], expected[..., :3], atol=1, rtol=0)
        np.testing.assert_array_equal(raw[:120, 32:-32, 3], expected[..., 3])
        assert raw[0, 40, 3] == 65535 and raw[0, 0, 3] == 0 and raw[-1, 40, 3] == 0
        assert 0 < raw[1, 10, 3] < 65535
        with pytest.raises(urllib.error.HTTPError) as err:
            get(key+'/region', 'invalid')
        assert err.value.code == 403
        with pytest.raises(urllib.error.HTTPError):
            get('wrong/region')
        if cancel:
            get(key, method='DELETE')
            with pytest.raises(urllib.error.HTTPError):
                get(key+'/region')
        release.set()
        final = wait_for_job(store, key)
        assert 'region' not in final and not store.star_regions
        with pytest.raises(urllib.error.HTTPError):
            get(key+'/region')
        if cancel:
            assert final['state'] == 'canceled' and list(store.images) == [src]
        else:
            assert final['state'] == 'done'
            np.testing.assert_array_equal(store.get(final['result']['image']), exact)
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_opaque_tone_preview_without_basis_keeps_full_resolution_apply(tmp_path, monkeypatch):
    from backend import star_processing as stars
    store = Store(tmp_path)
    image = np.random.default_rng(39).random((160, 230, 4), dtype='f4')
    image[..., 3] = 1
    source = store.save(image)
    store.images[source]['opaque16'] = True
    store.get(source).setflags(write=False)
    settings = dict(color=dict(enabled=True, saturation=1.51), curve=dict(enabled=True, exposure=.32))
    exact, _ = stars.process_stars(image, settings, tmp_path)
    req = dict(op='processStars', image=source, settings=settings, waitForPreview=True,
               packed16=True, previewRegion=[0, 0, 74, 77])
    seen = []
    render = stars.preview_region
    def observe(*args, **kwargs):
        seen.append(render(*args, **kwargs))
        return seen[-1]
    monkeypatch.setattr(stars, 'preview_region', observe)
    result = wait_for_job(store, store.job(req))['result']
    assert len(seen) == 1 and seen[0] is not None
    np.testing.assert_allclose(seen[0][..., :3], stars.encode16(exact[:77,:74,:3]), atol=1, rtol=0)
    np.testing.assert_array_equal(store.get(result['image']), exact)
    assert 'reductionBasis' not in result and 'glowBasis' not in result
    assert not store.star_regions
    for change in [dict(packed16=False), dict(scale=.5), dict(waitForPreview=False)]:
        assert wait_for_job(store, store.job(dict(req, **change)))['state'] == 'done'
    assert len(seen) == 1


def test_bad_or_unsuitable_region_requests_keep_the_normal_full_result(tmp_path, monkeypatch):
    from backend import star_processing
    store = Store(tmp_path)
    image = np.ones((160, 230, 4), dtype=np.float32)*.25
    image[..., 3] = 1
    settings = dict(reduction=dict(enabled=True))
    def unexpected(*args, **kwargs):
        pytest.fail('Unexpected partial render')
    monkeypatch.setattr(star_processing, 'process_region', unexpected)
    src = store.save(image)
    request = dict(op='processStars', image=src, settings=settings, reductionBasis=True,
                   packed16=True, previewRegion=[0, 0, 74, 77])
    image[1, 2, 3] = 0
    for change in [dict(image=store.save(image)), dict(starEncoding='gray'), dict(scale=.5),
                   dict(packed16=False), dict(reductionBasis=False), dict(previewRegion=4),
                   dict(previewRegion=[-1, 2, 3, 4]), dict(previewRegion=[0, 0, 230, 160]),
                   dict(settings=dict(glow=dict(enabled=True, radius=120)))]:
        job = wait_for_job(store, store.job(dict(request, **change)))
        assert job['state'] == 'done', job
        assert store.get(job['result']['image']).shape == image.shape
        assert 'region' not in job and not store.star_regions


@pytest.mark.parametrize('cancel', [False, True])
def test_late_cancel_or_unavailable_basis_never_corrupts_the_exact_result(tmp_path, monkeypatch, cancel):
    from backend import star_processing
    store = Store(tmp_path)
    source = np.ones((31, 35, 4), dtype=np.float32)
    key = store.save(source)
    def unavailable(*args, curved):
        assert not curved
        if cancel:
            next(iter(store.jobs.values()))['cancel'] = True
        raise MemoryError()
    monkeypatch.setattr(star_processing, 'star_basis', unavailable)
    settings = dict(reduction=dict(enabled=True), glow=dict(enabled=True, radius=1.5))
    job = wait_for_job(store, store.job(dict(op='processStars', image=key, resident=True,
                                             reductionBasis=True, settings=settings)))
    if cancel:
        assert job['state'] == 'canceled' and 'result' not in job
        assert list(store.images) == [key] and store.resident_bytes == 0
    else:
        assert job['state'] == 'done' and 'reductionBasis' not in job['result']
        np.testing.assert_array_equal(store.get(job['result']['image']), source)


@pytest.mark.parametrize('mode', ['reduction', 'glow'])
def test_joint_warm_layers_reconstruct_both_controls_inside_the_validated_glow_span(tmp_path, mode):
    from backend.star_processing import process_stars, apply_glow
    store = Store(tmp_path)
    content = np.zeros((127, 149, 4), 'f4')
    content[..., 3] = 1
    content[::11, ::19, :3] = [.85, .45, .18]
    src = store.save(content)
    settings = dict(reduction=dict(enabled=True, strength=.35), glow=dict(enabled=True, strength=1, radius=12))
    job = dict(op='processStars', image=src, settings=settings, packed16=True, glowCurve=True, alternateBasis=True)
    job[mode+'Basis'] = True
    old = wait_for_job(store, store.job(job))['result']
    with pytest.raises(ValueError):
        store.basis_band(old['image'], 1, 0, 127, mode='joint')
    job['jointBasis'] = True
    result = wait_for_job(store, store.job(job))['result']
    end = result['jointBasis']
    assert 1 <= end <= 5 and 0 < result['jointLimit'] <= 1
    np.testing.assert_array_equal(store.get(old['image']), store.get(result['image']))
    base, light = [store.basis_band(result['image'], k, 0, 127, mode='joint').astype('f4')/65535 for k in (0, 1)]
    for t in [0, .25, .5, 1]:
        settings['glow']['strength'] = t*end
        exact, _ = process_stars(content, settings, tmp_path)
        stars = content[..., :3]+.35*(base-content[..., :3])
        weight = t+result['jointCurve']*t*(1-t)
        np.testing.assert_allclose(stars+(1-stars)*light*weight, exact[..., :3], atol=.0008, rtol=0)
    for strength in [0, .63, 1]:
        stars, _ = process_stars(content, dict(reduction=dict(enabled=True, strength=strength)), tmp_path)
        apply_glow(stars[..., :3], store.processing_cache['glow']['halo'], end)
        quick = content[..., :3]+strength*(base-content[..., :3])
        np.testing.assert_allclose(quick+(1-quick)*light, stars[..., :3], atol=2/65535, rtol=0)
    settings['glow'].update(strength=5, radius=.5)
    new = wait_for_job(store, store.job(job))['result']
    assert 'jointBasis' not in new and 'alternateBasis' in new
    with pytest.raises(ValueError, match='已失效'):
        store.basis_band(result['image'], 0, 0, 1, mode='joint')


@pytest.mark.parametrize('mode', ['reduction', 'glow'])
def test_alternate_strength_endpoints_use_one_result_and_expire_together(tmp_path, mode):
    from backend.star_processing import apply_glow, encode16, process_stars
    store = Store(tmp_path)
    content = np.zeros((61, 173, 4), np.float32)
    content[..., 3] = 1
    content[::8, ::6, :3] = [.9, .72, .55]
    src = store.save(content)
    other = 'glow' if mode == 'reduction' else 'reduction'
    options = dict(reduction=dict(enabled=True, strength=.35), glow=dict(enabled=True, radius=3, strength=1))
    request = dict(op='processStars', image=src, settings=options, glowCurve=True, packed16=True)
    request[mode+'Basis'] = True
    original = wait_for_job(store, store.job(request))['result']
    assert other+'Basis' not in original
    with pytest.raises(ValueError):
        store.basis_band(original['image'], 1, 0, 61, mode=other)
    request['alternateBasis'] = True
    result = wait_for_job(store, store.job(request))['result']
    assert result['reductionBasis'] and result['glowBasis'] and result['haloReuseLimit'] > 0
    assert result['alternateBasis'] == other
    np.testing.assert_array_equal(store.get(original['image']), store.get(result['image']))
    cache = {}
    process_stars(content, options, tmp_path, cache=cache)
    for name, ends in [('glow', result['glowBasis']), ('reduction', [0, 1])]:
        for end, value in enumerate(ends):
            params = {**options, name: {**options[name], 'strength': value}}
            if name == 'reduction':
                # A reduction gesture reuses the last exact halo until release.
                params.pop('glow')
            exact, _ = process_stars(content, params, tmp_path)
            if name == 'reduction':
                apply_glow(exact[..., :3], cache['glow']['halo'], 1)
            received = store.basis_band(result['image'], end, 0, 61, mode=name)
            np.testing.assert_array_equal(received, encode16(exact[..., :3]))
            if mode == name:
                np.testing.assert_array_equal(store.basis_band(result['image'], end, 0, 61), received)
    with pytest.raises(ValueError):
        store.basis_band(result['image'], 1, 0, 61, mode='unknown')
    store.delete(src)
    for name in (mode, other):
        with pytest.raises(ValueError, match='已失效'):
            store.basis_band(result['image'], 1, 0, 61, mode=name)


def test_glow_basis_interval_and_endpoint_job_change_with_the_latest_result(tmp_path):
    store = Store(tmp_path)
    content = np.zeros((79, 73, 4), np.float32)
    content[..., 3] = 1
    content[34:37, 39:41, :3] = .9
    src = store.save(content)
    request = dict(op='processStars', image=src, settings={'glow': dict(enabled=True, radius=2)}, glowBasis=True)
    result = wait_for_job(store, store.job(request))['result']
    a, b = result['glowBasis']
    assert 0 <= a <= 1 <= b <= 5 and b-a < 5
    assert 'glowCurve' not in result
    for end, amount in enumerate([a, b]):
        from backend.star_processing import process_stars
        computed, _ = process_stars(content, {'glow':dict(enabled=True, radius=2, strength=amount)}, tmp_path)
        expected = np.floor(computed[0:23, :, :3].astype(np.float64)*65535+.5)
        np.testing.assert_array_equal(store.basis_band(result['image'], end, 0, 23), expected)
    request['settings']['glow']['strength'] = 4
    request['glowCurve'] = True
    newer = wait_for_job(store, store.job(request))['result']
    assert newer['glowBasis'] != result['glowBasis']
    assert 0 < newer['glowCurve'] <= .059
    assert newer['glowBasis'][1]-newer['glowBasis'][0] == pytest.approx((b-a)*1.75)
    with pytest.raises(ValueError, match='已失效'):
        store.basis_band(result['image'], 0, 0, 23)


@pytest.mark.parametrize('case', ['alpha', 'gray', 'signed', 'mono', 'disabled', 'curve', 'scale', 'opt-out'])
def test_reduction_basis_rejects_incompatible_cases_without_changing_formal_output(tmp_path, case):
    store = Store(tmp_path)
    image = np.full((11, 12, 4), .5, dtype=np.float32)
    image[..., 3] = 1
    if case == 'alpha':
        image[1, 1, 3] = .99999
    if case == 'mono':
        image = image[..., :1]
    opts = dict(reduction=dict(enabled=case!='disabled'), curve=dict(enabled=case=='curve'))
    r = dict(op='processStars', image=store.save(image), settings=opts, reductionBasis=case!='opt-out',
             starEncoding=case if case in ('gray', 'signed') else 'black', scale=.5 if case=='scale' else 1)
    result = wait_for_job(store, store.job(r))['result']
    assert not result.get('reductionBasis')
    assert store.get(result['image']).shape == image.shape


def test_canceled_queued_processing_skips_algorithm(tmp_path, monkeypatch):
    store = Store(tmp_path)
    key = store.save(np.full((8, 12, 3), .2, dtype=np.float32))
    def unexpected(*args, **kwargs):
        raise AssertionError("Canceled queued job must not process pixels")
    monkeypatch.setattr("backend.star_processing.process_stars", unexpected)
    with store.worker:
        job_id = store.job(dict(op="processStars", image=key, settings={}))
        store.jobs[job_id]["cancel"] = True
    job = wait_for_job(store, job_id)
    assert job["state"] == "canceled", job
    assert "result" not in job
    assert set(store.images) == {key}


def test_canceled_running_processing_discards_result(tmp_path, monkeypatch):
    store = Store(tmp_path)
    key = store.save(np.full((8, 12, 3), .2, dtype=np.float32))
    started, finish = threading.Event(), threading.Event()
    def process(image, settings, workdir, scale, progress, cache, canceled, **kwargs):
        started.set()
        assert finish.wait(3)
        return image.copy(), {"reconstructedStars": 0}
    monkeypatch.setattr("backend.star_processing.process_stars", process)
    job_id = store.job(dict(op="processStars", image=key, settings={}))
    assert started.wait(3)
    store.jobs[job_id]["cancel"] = True
    finish.set()
    job = wait_for_job(store, job_id)
    assert job["state"] == "canceled", job
    assert "result" not in job
    assert set(store.images) == {key}
    assert len(list(tmp_path.glob("*.npy"))) == 1


def test_running_processing_cancellation_reaches_expensive_work_before_later_blurs(tmp_path, monkeypatch):
    store = Store(tmp_path)
    image = np.full((8, 12, 3), .2, dtype=np.float32)
    key = store.save(image)
    started, cancel_sent = threading.Event(), threading.Event()
    obsolete = []
    def blur(source, sigma, **kwargs):
        started.set()
        assert cancel_sent.wait(3)
        if kwargs.get('canceled', lambda: False)():
            raise InterruptedError('canceled inside blur')
        obsolete.append(sigma)
        return np.zeros_like(source)
    monkeypatch.setattr('backend.star_processing.gaussian_halo', blur)
    job_id = store.job(dict(op='processStars', image=key, settings={'glow': {'enabled': True}}))
    assert started.wait(3)
    store.jobs[job_id]['cancel'] = True
    cancel_sent.set()
    job = wait_for_job(store, job_id)
    assert job['state'] == 'canceled' and 'result' not in job
    assert not obsolete, 'Canceled work still completed old Gaussian passes'
    assert 'glow' not in store.processing_cache
    assert set(store.images) == {key}
    np.testing.assert_array_equal(store.get(key), image)
    following = wait_for_job(store, store.job(dict(op='processStars', image=key, settings={})))
    assert following['state'] == 'done', following


def test_lost_status_and_source_switch_cannot_unmap_pixels_still_being_processed(tmp_path, monkeypatch):
    store = Store(tmp_path)
    image = np.ones((80, 96, 4), np.float32)
    source, other = store.save(image), store.save(image)
    ready, finish = threading.Event(), threading.Event()
    mapping = store.images[source]['data']._mmap

    def process(*args, canceled, **kwargs):
        # Do not dereference the image if an earlier release closed its map.
        ready.set()
        assert finish.wait(5)
        if canceled():
            raise InterruptedError('canceled')
        raise RuntimeError('abandoned worker')

    monkeypatch.setattr('backend.star_processing.process_stars', process)
    job = store.job(dict(op='processStars', image=source, settings={}))
    try:
        assert ready.wait(3)
        store.delete(other)
        assert not (tmp_path/(other+'.npy')).exists()
        store.delete(source)
        assert not mapping.closed
        assert store.jobs[job]['cancel']
        assert (tmp_path/(source+'.npy')).exists()
    finally:
        finish.set()
        status = wait_for_job(store, job)
    assert status['state'] == 'canceled'
    assert mapping.closed and not (tmp_path/(source+'.npy')).exists()
    assert not store.processing_cache and not store.images


@pytest.mark.parametrize('operation,kernel,purpose,field', [
    ('backgroundFit', 'background.fit_background', 'image', 'image'),
    ('colorFit', 'sky_color.fit_color', 'color-source', 'sampling'),
    ('denoiseFit', 'background_denoise.noise_model', 'denoise-source', 'target'),
    ('denoiseRender', 'background_denoise.mix_denoise', 'denoise-source', 'image'),
    ('colorRender', 'sky_color.render_color', 'color-source', 'protection'),
    ('maskGenerate', 'protection_masks.make_mask', 'mask-source', 'image'),
])
def test_lost_poll_defers_input_release_until_the_last_pixel_read(tmp_path, monkeypatch, operation, kernel, purpose, field):
    store = Store(tmp_path)
    image = store.save(np.ones((8, 12, 4), np.float32))
    store.images[image]['purpose'] = purpose
    mask = store.save(np.ones((8, 12, 1), np.float32))
    request = dict(op=operation, image=image, options={})
    if operation == 'colorFit':
        request['sampling'] = mask
    if operation == 'denoiseFit':
        request['target'] = mask
    if operation == 'denoiseRender':
        store.denoise_models[image] = dict(model=dict(sigma=0), target=mask)
    if operation == 'colorRender':
        store.color_models[image] = dict(model={}, protection=mask)
    key = image if field == 'image' else mask
    mapping = store.images[key]['data']._mmap
    started, finish = threading.Event(), threading.Event()

    def hold(*args):
        # Never read pixels through a mapping that an earlier version closed.
        started.set()
        assert finish.wait(5)
        raise InterruptedError('stopped')

    monkeypatch.setattr('backend.'+kernel, hold)
    job = store.job(request)
    try:
        assert started.wait(3)
        store.delete(key)
        assert not mapping.closed
        assert store.jobs[job]['cancel']
    finally:
        finish.set()
        status = wait_for_job(store, job)
    assert status['state'] == 'canceled'
    assert mapping.closed and not (tmp_path/(key+'.npy')).exists()
    assert set(store.images) == {image, mask} - {key}
    store.release_images()


def test_finished_job_can_release_its_report_then_its_input_before_reader_exit(tmp_path):
    store = Store(tmp_path)
    source = store.save(np.ones((8, 12, 4), np.float32))
    job = store.jobs['fit'] = dict(id='fit', state='running')
    with store.worker, store._job_inputs(job) as read:
        image = read(source)
        assert read(source) is image
        job['state'] = 'done'
        assert store.release_job('fit')
        store.delete(source)
        assert not image._mmap.closed and not job.get('cancel')
    assert image._mmap.closed and not store.images


@pytest.mark.parametrize('stage', ['_display_halo', 'star_basis', 'joint_basis'])
def test_preview_filter_error_keeps_full_processing_available(tmp_path, monkeypatch, stage):
    import cv2
    from backend import star_processing as stars

    store = Store(tmp_path)
    image = np.ones((80, 96, 4), np.float32)
    settings = dict(glow=dict(enabled=True, radius=2), reduction=dict(enabled=True))
    expected = stars.process_stars(image, settings, tmp_path)[0]

    def cannot_allocate(*args, **kwargs):
        raise cv2.error('display filter unavailable')

    monkeypatch.setattr(stars, stage, cannot_allocate)
    job = store.job(dict(op='processStars', image=store.save(image), settings=settings,
                         alternateBasis=True, jointBasis=True, glowCurve=True,
                         glowBasis=True, packed16=True, previewRegion=[0, 0, 24, 26]))
    status = wait_for_job(store, job)
    assert status['state'] == 'done', status
    assert not store.star_regions
    np.testing.assert_array_equal(store.get(status['result']['image']), expected)


def test_processing_cache_tracks_one_source_and_releases_deleted_input(tmp_path, monkeypatch):
    store = Store(tmp_path)
    inputs = [store.save(np.full((8, 12, 3), value, dtype=np.float32)) for value in (.2, .4)]
    prior = []
    def process(image, settings, workdir, scale, progress, cache, canceled, **kwargs):
        prior.append(cache.get("glow"))
        cache["glow"] = {"halo": image.copy()}
        return image.copy(), {"reconstructedStars": 0}
    monkeypatch.setattr("backend.star_processing.process_stars", process)
    def run(key, scale=1):
        job = wait_for_job(store, store.job(dict(op="processStars", image=key, settings={}, scale=scale)))
        assert job["state"] == "done", job
        store.delete(job["result"]["image"])
    run(inputs[0])
    run(inputs[0])
    run(inputs[1])
    run(inputs[1], .5)
    assert prior[0] is None and prior[1] is not None
    assert prior[2] is None and prior[3] is None
    assert store.processing_cache["source"] == (inputs[1], .5, 'black')
    store.delete(inputs[0])
    assert "glow" in store.processing_cache
    store.delete(inputs[1])
    assert store.processing_cache == {}


def test_exit_keeps_live_work_and_releases_only_owned_files(tmp_path):
    store = Store(tmp_path / "session")
    image = np.zeros((10, 12, 4), np.float32)
    source = store.save(image)
    result = store.save_star_result(image.copy())
    candidate = store.save(image)
    store.denoise_models[source] = {'candidate': {'image': candidate}}
    store.jobs['work'] = {'state': 'running'}
    store.release_images()
    assert store.get(result).shape == image.shape and store.get(source).shape == image.shape
    store.jobs['work']['state'] = 'done'
    store.release_images()
    assert not store.images and not store.path.exists() and not store.resident_bytes


def test_loopback_service_does_not_require_reverse_dns(monkeypatch):
    monkeypatch.setattr(socket, 'getfqdn', lambda *_: pytest.fail('unexpected reverse lookup'))
    with LoopbackServer(("127.0.0.1", 0), Handler) as server:
        assert server.server_name == "127.0.0.1"
        assert server.server_port == server.socket.getsockname()[1]


def test_component_stays_alive_for_panel_then_exits_without_client(tmp_path):
    root = Path(__file__).resolve().parents[1]
    config = {"token": "lifecycle-test-token"}
    other = tmp_path / "artifacts/jobs/older/keep.npy"
    other.parent.mkdir(parents=True)
    other.write_bytes(b'other session')
    (tmp_path / "plugin").mkdir()
    (tmp_path / "plugin/bridge.json").write_text(json.dumps(config), encoding="utf-8")
    (tmp_path / "plugin/manifest.json").write_bytes((root / "plugin/manifest.json").read_bytes())
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    bootstrap = "import sys; from pathlib import Path; import backend.paths as paths; paths.ROOT=Path(sys.argv.pop(1)); from backend.server import main; main()"
    process = subprocess.Popen([sys.executable, "-c", bootstrap, str(tmp_path), "--port", str(port), "--idle-seconds", "2"],
                               cwd=root)
    request = urllib.request.Request(f"http://127.0.0.1:{port}/health", headers={"X-Star-Token": config["token"]})
    try:
        last_error = None
        for _ in range(40):
            if process.poll() is not None:
                raise AssertionError(f"Test component exited early ({process.returncode})")
            try:
                with urllib.request.urlopen(request, timeout=.2) as response:
                    assert json.load(response)["ok"]
                break
            except OSError as exc:
                last_error = exc
                time.sleep(.1)
        else:
            raise AssertionError(f"Test component did not start: {last_error}")
        create = urllib.request.Request(f"http://127.0.0.1:{port}/images",
                                        data=b'{"width":24,"height":24,"components":4}',
                                        headers={"X-Star-Token": config["token"]})
        with urllib.request.urlopen(create, timeout=2) as response:
            image_id = json.load(response)["id"]
        # The panel may vanish during an upload. Clean the map, never the folder tree.
        cache, = (tmp_path / "artifacts/jobs").glob(f"*/{image_id}.npy")
        keep = cache.with_name("not-in-store.npy")
        keep.write_bytes(b'not a preview cache')
        for body in [b"{}", b"null", b"[]"]:
            bad = urllib.request.Request(f"http://127.0.0.1:{port}/jobs", data=body,
                                         headers={"X-Star-Token": config["token"]})
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(bad, timeout=1)
            assert error.value.code == 400
        for _ in range(3):
            time.sleep(.8)
            with urllib.request.urlopen(request, timeout=1) as response:
                assert json.load(response)["ok"]
            assert process.poll() is None
        assert process.wait(timeout=5) == 0
        assert other.read_bytes() == b'other session' and keep.read_bytes() == b'not a preview cache'
        assert not cache.exists()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)


def test_preview_http_keeps_float_pixels_for_photoshop_canvas(tmp_path):
    server=LoopbackServer(("127.0.0.1",0),Handler)
    server.token="test-token"
    server.store=Store(tmp_path)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    def request(path,body=None):
        raw=json.dumps(body).encode() if body is not None else None
        req=urllib.request.Request(f"http://127.0.0.1:{server.server_port}"+path,data=raw,
            headers={"X-Star-Token":server.token,"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=3) as response:
            return response.read()
    try:
        b=np.full((8,12,4),.137123,dtype=np.float32);b[...,3]=1
        s=np.full_like(b,.056789);s[...,3]=1
        keys=[server.store.save(a) for a in (b,s)]
        body=dict(background=keys[0],stars=keys[1],bp={},sp={},mode="screen",canvas=True)
        response=json.loads(request("/preview",body))
        canvas=response["canvas"]
        assert (canvas["width"],canvas["height"],canvas["components"])==(12,8,4)
        pixels=np.frombuffer(request("/images/"+canvas["id"]+"?y=0&rows=8"),dtype="<f4").reshape(b.shape)
        np.testing.assert_array_equal(pixels,combine(b,s))
        assert json.loads(request("/preview",body))["canvas"]["id"]==canvas["id"]
    finally:
        server.shutdown();server.server_close();thread.join(timeout=3)
