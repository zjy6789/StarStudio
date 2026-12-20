"""Authenticated loopback bridge for Photoshop UXP (no remote service)."""
import argparse
from contextlib import contextmanager
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import urlparse, parse_qs
import uuid
import numpy as np
from PIL import Image
from .algorithms import ROOT, validate_image, color_count, starnet, starnet_info, separate, stretch, combine

VERSION = json.loads((ROOT / "plugin/manifest.json").read_text(encoding="utf-8"))["version"]


def sequence(image, chain, current):
    for p in chain:
        image = stretch(image, p)
    return stretch(image, current)


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        self.session = uuid.uuid4().hex
        self.images, self.jobs = {}, {}
        self.worker = threading.Lock()
        self.changed = threading.Condition()
        self.basis_lock = threading.RLock()
        # Room for the last and next 24 MP float32 RGBA results while the
        # preview switches. Never evict a result the panel still references.
        self.star_result_budget = 768*1024**2
        self.resident_bytes = 0
        self.preview_key = None
        self.processing_cache = {}
        self.basis = None
        self.star_regions = {}
        self.background_models = {}
        self.stretch_sources, self.stretch_results = {}, {}
        self.protection_masks = {}
        self.color_models = {}
        self.denoise_models = {}

    def create(self, w, h, c, purpose="image", *, dtype="<f4"):
        if not (0 < w <= 65536 and 0 < h <= 65536 and w*h <= 250_000_000 and c in (1, 2, 3, 4)):
            raise ValueError("无效图像尺寸")
        key = uuid.uuid4().hex
        a = np.lib.format.open_memmap(self.path / f"{key}.npy", mode="w+", dtype=dtype, shape=(h, w, c))
        self.images[key] = {"data": a, "rows": 0, "ready": False, "purpose": purpose}
        return key

    def get(self, key, purpose="image", *, transfer=False):
        entry = self.images[key]
        if entry["purpose"] != purpose:
            raise ValueError("专用来源不能用于普通图像作业")
        if not entry["ready"]:
            raise ValueError("图像上传尚未完成")
        if entry.get('detail16') and not transfer:
            raise ValueError("灰底效果层仅用于导出。")
        return entry["data"]

    def save(self, image):
        h, w, c = image.shape
        key = self.create(w, h, c)
        try:
            self.images[key]["data"][:] = image
            self.images[key]["data"].flush()
        except Exception:
            self.delete(key)
            raise
        self.images[key].update(ready=True, rows=h)
        return key

    def save_star_result(self, image):
        with self.basis_lock:
            if (image.flags.owndata and image.flags.c_contiguous and image.dtype == '<f4'
                    and self.resident_bytes+image.nbytes <= self.star_result_budget):
                key = uuid.uuid4().hex
                image.flags.writeable = False
                self.images[key] = dict(data=image, rows=image.shape[0], ready=True, purpose='image', resident=True)
                self.resident_bytes += image.nbytes
                return key
        return self.save(image)

    def save_detail_layers(self, source, layers, job):
        from .sky_detail import linear_light_bands
        h, w = source.shape[:2]
        items = []
        try:
            for role, field in layers.items():
                key = self.create(w, h, 3, dtype='<u2')
                items.append(dict(role=role, image=key))
                entry = self.images[key]
                for y, band in linear_light_bands(source, role, field):
                    if job.get('cancel'):
                        raise InterruptedError('云气增强已取消。')
                    entry['data'][y:y+len(band)] = band
                entry['data'].flush()
                entry.update(ready=True, rows=h, detail16=True)
        except Exception:
            for item in items:
                self.delete(item['image'])
            raise
        first = items[0]['image']
        self.images[first]['detailChildren'] = [item['image'] for item in items[1:]]
        return first, items

    def preview(self, image):
        key = self.preview_key
        if key and self.images[key]["data"].shape == image.shape:
            self.images[key]["data"][:] = image
            self.images[key]["data"].flush()
        else:
            if key:
                self.delete(key)
            self.preview_key = key = self.save(image)
        return key

    def delete(self, key):
        # Finish copying an in-flight preview stripe before unmapping the
        # source. Do not wait for an unrelated long processing job.
        with self.basis_lock:
            entry = self.images[key]
            if 'reader' in entry:
                # A panel may release an input after losing a status reply.
                # A completed job's report may already have been released.
                with self.changed:
                    reader = entry['reader']
                    if reader['state'] in ('running', 'queued'):
                        self.signal_job(reader['id'], cancel=True)
                entry['discard'] = True
                return
            if self.basis and key in (self.basis['image'], self.basis['source']):
                self.basis = None
            del self.images[key]
            if entry.get('resident'):
                self.resident_bytes -= entry['data'].nbytes
            if entry.get('glowImage') in self.images:
                self.delete(entry['glowImage'])
            if entry.get('weightImage') in self.images:
                self.delete(entry['weightImage'])
            for child in entry.get('detailChildren', ()):
                if child in self.images:
                    self.delete(child)
        self.protection_masks.pop(key, None)
        self.color_models.pop(key, None)
        denoise = self.denoise_models.pop(key, None)
        if denoise and denoise.get("candidate"):
            self.delete(denoise["candidate"]["image"])
        self.background_models.pop(key, None)
        self.stretch_sources.pop(key, None)
        self.stretch_results.pop(key, None)
        if not entry.get('resident'):
            entry["data"]._mmap.close()
            (self.path / f"{key}.npy").unlink()
        if self.processing_cache.get("source", (None,))[0] == key:
            self.processing_cache.clear()

    @contextmanager
    def _job_inputs(self, job):
        # self.worker allows one job at a time. Pin only the images it actually
        # reads, including masks selected indirectly through a fitted model.
        inputs = {}

        def read(key, purpose="image"):
            with self.basis_lock:
                pixels = self.get(key, purpose)
                inputs[key] = entry = self.images[key]
                entry['reader'] = job
                return pixels

        try:
            yield read
        finally:
            with self.basis_lock:
                for entry in inputs.values():
                    del entry['reader']
                for key, entry in inputs.items():
                    if entry.get('discard') and key in self.images:
                        self.delete(key)

    def release_images(self):
        """Release only this worker's handles, after its request threads have drained."""
        if any(job['state'] in ('running', 'queued') for job in self.jobs.values()):
            return
        for key in list(self.images):
            if key in self.images:  # A dependent model can release its candidate too.
                try:
                    self.delete(key)
                except OSError:
                    print('Could not release a temporary image.', flush=True)
        try:
            self.path.rmdir()  # Only succeeds on an empty session directory.
        except OSError:
            pass

    def upload_band(self, key, purpose, q, body):
        # Keep the mapping alive until conversion and flush complete. Neither
        # reading the request nor sending the response holds this lock.
        with self.basis_lock:
            entry = self.images[key]
            a = entry["data"]
            y, rows = int(q["y"]), int(q["rows"])
            if entry["ready"] or y != entry["rows"] or rows <= 0 or y+rows > a.shape[0]:
                raise ValueError("图像块必须按顺序完整上传")
            packed = entry.get("upload16", False)
            if q.get("format", "f32") != ("u16" if packed else "f32"):
                raise ValueError("图像块传输格式与上传请求不符")
            opaque = packed and q.get("opaque") == "1"
            components = a.shape[2]-int(opaque)
            dtype = np.dtype("<u2" if packed else "<f4")
            if len(body) != rows*a.shape[1]*components*dtype.itemsize:
                raise ValueError("图像块字节数不符")
            block = np.frombuffer(body, dtype=dtype).reshape(rows, a.shape[1], components)
            if packed:
                # All possible full-range u16 samples are finite and normalized.
                np.divide(block, 65535, dtype=np.float32, out=a[y:y+rows, :, :components])
                if opaque:
                    a[y:y+rows, :, -1] = 1
                # Only this conversion guarantees the range. Check every
                # explicit alpha band, even when later bands omit it.
                entry['opaque16'] = entry.get('opaque16', True) and (
                    opaque or bool(np.all(block[..., -1] == 65535)))
            else:
                if purpose == "star-source":
                    from .star_processing import validate_star_source
                    validate_star_source(block)
                elif purpose != "image":
                    from .protection_masks import validate_source
                    validate_source(block)
                else:
                    validate_image(block)
                a[y:y+rows] = block
            entry["rows"] += rows
            if entry["rows"] == a.shape[0]:
                a.flush()
                if packed:
                    a.flags.writeable = False
                entry["ready"] = True
            return entry["ready"]

    def image_band(self, key, purpose, y, rows, fmt):
        with self.basis_lock:
            image = self.get(key, purpose, transfer=True)
            if y < 0 or rows <= 0 or y+rows > image.shape[0] or rows*image.strides[0] > 64*1024*1024:
                raise ValueError("无效图像块范围")
            band = image[y:y+rows]
            if self.images[key].get('detail16'):
                if fmt not in ('u16','rgb16'):
                    raise ValueError('灰底效果层仅提供 RGB16 图像块。')
                return band.tobytes()
            if fmt == 'f32':
                return band.tobytes()
            if fmt == 'rgb16' and self.images[key].get('weights'):
                if rows*image.shape[1]*6 > 64*1024*1024:
                    raise ValueError('范围预览块过大。')
                band = np.repeat(band, 3, axis=2)
            elif fmt == 'rgb16' and self.images[key].get('rgb16'):
                import cv2
                band = cv2.cvtColor(band, cv2.COLOR_RGBA2RGB)
            elif fmt != 'u16' or not self.images[key].get('packed16'):
                raise ValueError("该图像不支持此传输格式")
            from .star_processing import encode16
            # encode16 owns its output. Keep the byte view alive for the
            # socket, independent of any later deletion of the input map.
            return memoryview(encode16(band)).cast('B')

    def basis_band(self, key, end, y, rows, mode=None):
        from .star_processing import star_basis_band, star_basis_changes
        # Serialize packing with other stripes, never wait for a new job.
        with self.basis_lock:
            if not self.worker.acquire(blocking=False):
                raise ValueError("预览缓存正在更新")
            try:
                basis = self.basis
                if not basis or basis['image'] != key:
                    raise ValueError("预览缓存已失效")
                params = basis['params']
                if mode is not None and mode != params['mode']:
                    params = basis.get('joint' if mode == 'joint' else 'alternate')
                    if not params or mode != params['mode']:
                        raise ValueError("未准备该预览模式")
                image = self.get(basis['source'])
                limit = 2**21 if end == 'changes' else 2_000_000
                if (end not in (0, 1, 'changes') or y < 0 or rows <= 0 or y+rows > image.shape[0]
                        or rows*image.shape[1] > limit):
                    raise ValueError("无效预览范围")
                if end == 'changes':
                    if not basis.get('changes') or params['mode'] != 'reduction':
                        raise ValueError("不支持此预览格式")
                    changes = star_basis_changes(image, self.processing_cache, params, slice(y, y+rows))
                    # One uint32 count. 0 means unchanged, 0xffffffff selects full bands.
                    if changes is None:
                        return b'\xff'*4
                    return len(changes).to_bytes(4, 'little')+changes.tobytes()
                return star_basis_band(image, self.processing_cache, params, end, slice(y, y+rows))
            finally:
                self.worker.release()

    def status(self, key, wait):
        job = self.jobs[key]
        if wait in ('region', 'done'):
            # Do not hold the worker or a pixel lock while waiting for the
            # next useful frame. A timeout still updates progress and pan.
            with self.changed:
                self.changed.wait_for(lambda: job['state'] not in ('queued', 'running') or
                                      (wait == 'region' and 'region' in job), timeout=.15)
        return job.copy()

    def signal_job(self, key, *, cancel=False):
        with self.changed:
            job = self.jobs[key]
            if cancel:
                job['cancel'] = True
            job.pop('deferFull', None)
            self.changed.notify_all()

    def release_job(self, key):
        # The panel has parsed the response. Drop its large previews, never the image handles.
        with self.changed:
            job = self.jobs.get(key)
            if not job or job['state'] not in ('done', 'error', 'canceled'):
                return False
            del self.jobs[key]
            return True

    def job(self, request):
        if not isinstance(request, dict) or not isinstance(request.get("op"), str) or not request["op"].strip():
            raise ValueError("作业请求必须为对象，且包含非空字符串 op")
        operation = request["op"]
        key = uuid.uuid4().hex
        job = {"id": key, "state": "queued", "progress": 0}
        if operation == 'processStars' and request.get('waitForPreview') is True and request.get('deferFull') is True:
            job['deferFull'] = True
            deadline = time.monotonic()+.245
        self.jobs[key] = job

        def run():
            try:
                with self.worker, self._job_inputs(job) as read:
                    if operation == "stack" and job.get("cancel"):
                        job["state"] = "canceled"
                        return
                    job["state"] = "running"
                    def progress(x):
                        job["progress"] = round(float(x), 3)
                    if operation in ("stack", "stackInspect"):
                        from .stacking import stack, inspect
                        if operation == "stackInspect":
                            job["message"] = "读取基准帧预览…"
                            job["result"] = inspect(request["paths"],request.get("reference"))
                        else:
                            def message(text):
                                job["message"] = text
                            job["result"] = stack(request,self.path,progress,message,lambda:job.get("cancel",False))
                    elif operation == "stackCrop":
                        from .stack_crop import crop_stack
                        job["message"] = "校验母版并保存裁剪副本…"
                        job["result"] = crop_stack(request,progress,lambda:job.get("cancel",False))
                    elif operation in ("fitsInspect", "fitsImport"):
                        from .fits_import import inspect_fits, import_fits
                        job["message"] = "检查单张FITS数据…" if operation == "fitsInspect" else "保存独立32位线性TIFF…"
                        canceled = lambda: job.get("cancel", False)
                        job["result"] = (inspect_fits(request, progress, canceled) if operation == "fitsInspect"
                                         else import_fits(request, progress, canceled))
                    elif operation in ("prepareInspect", "prepareLinear"):
                        from .linear_preparation import inspect_master, prepare_master
                        job["message"] = "检查线性母版…" if operation == "prepareInspect" else "创建独立的32位范围准备副本…"
                        canceled = lambda: job.get("cancel", False)
                        job["result"] = (inspect_master(request["path"], progress, canceled) if operation == "prepareInspect"
                                         else prepare_master(request, progress, canceled))
                    elif operation in ("stretchInspect", "stretchCheck", "stretchRender", "stretchSave"):
                        from .protected_stretch import inspect_input, input_data, check_source, render_stretch, save_stretch
                        canceled = lambda: job.get("cancel", False)
                        job["message"] = {"stretchInspect": "读取线性准备副本并建议参数…", "stretchCheck": "检查准备副本是否变化…",
                                          "stretchRender": "计算受保护拉伸…", "stretchSave": "保存独立32位拉伸副本…"}[operation]
                        if operation == "stretchInspect":
                            info = inspect_input(request["path"], request.get("confirmedLinear"), progress, canceled)
                            image_id = None
                            try:
                                with input_data(info["path"], info.get("inputKind")) as (image, record):
                                    image_id = self.save(image)
                                check_source(info)
                                if canceled():
                                    raise InterruptedError("读取已取消")
                                self.stretch_sources[image_id] = info
                                job["result"] = dict(info, image=image_id)
                            except Exception:
                                if image_id:
                                    self.delete(image_id)
                                raise
                        elif operation == "stretchCheck":
                            if request["image"] not in self.stretch_sources:
                                raise ValueError("线性来源快照已失效，请重新读取准备副本。")
                            check_source(self.stretch_sources[request["image"]])
                            job["result"] = {"ok": True}
                        elif operation == "stretchRender":
                            source_id = request["image"]
                            if source_id not in self.stretch_sources:
                                raise ValueError("线性来源快照已失效，请重新读取准备副本。")
                            source, info = read(source_id), self.stretch_sources[source_id]
                            output_id = self.create(source.shape[1], source.shape[0], 3)
                            try:
                                entry = self.images[output_id]
                                details = render_stretch(source, info, entry["data"], request["settings"], progress, canceled)
                                entry["data"].flush()
                                entry.update(ready=True, rows=source.shape[0])
                                self.stretch_results[output_id] = dict(source=source_id, details=details)
                                job["result"] = dict(details, image=output_id)
                            except Exception:
                                self.delete(output_id)
                                raise
                        else:
                            result_id = request["image"]
                            result = self.stretch_results.get(result_id)
                            if not result or result["source"] not in self.stretch_sources:
                                raise ValueError("拉伸结果或来源已失效，请重新预览后保存。")
                            job["result"] = save_stretch(read(result_id), self.stretch_sources[result["source"]],
                                                         result["details"], request["output"], canceled)
                    elif operation in ("backgroundFit", "backgroundRender"):
                        from .background import fit_background, render_background
                        image_id = request["image"]
                        image = read(image_id)
                        canceled = lambda: job.get("cancel", False)
                        job["message"] = "生成背景取样与稳健平面…" if operation == "backgroundFit" else "渲染完整尺寸背景预览…"
                        if operation == "backgroundFit":
                            self.background_models.pop(image_id, None)
                            model = fit_background(image,
                                read(request["protection"]) if request.get("protection") else None,
                                read(request["sampling"]) if request.get("sampling") else None, progress, canceled)
                            self.background_models[image_id] = model
                            job["result"] = model
                        else:
                            if image_id not in self.background_models:
                                raise ValueError("背景模型已失效，请重新生成建议。")
                            output_id = self.create(image.shape[1], image.shape[0], image.shape[2])
                            try:
                                entry = self.images[output_id]
                                stats = render_background(image, self.background_models[image_id], entry["data"],
                                                          request["strength"], request.get("view", "result"), progress, canceled)
                                entry["data"].flush()
                                entry.update(ready=True, rows=image.shape[0])
                                job["result"] = {"image": output_id, "stats": stats}
                            except Exception:
                                self.delete(output_id)
                                raise
                    elif operation in ("denoiseFit", "denoiseRender"):
                        from .background_denoise import noise_model, filter_delta, mix_denoise
                        from .star_processing import number
                        image_id = request["image"]
                        image = read(image_id, "denoise-source")
                        canceled = lambda: job.get("cancel", False)
                        if canceled():raise InterruptedError("背景降噪已取消")
                        if operation == "denoiseFit":
                            previous = self.denoise_models.pop(image_id, None)
                            if previous and previous.get("candidate"):
                                self.delete(previous["candidate"]["image"])
                            scope, target = request.get("scope", "selection"), request.get("target")
                            if scope == "selection" and not target:
                                raise ValueError("请先读取背景作用选区")
                            if scope not in ("selection", "starless") or (scope == "starless" and request.get("confirmedStarless") is not True):
                                raise ValueError("整层处理需明确确认为无星背景")
                            target = target if scope == "selection" else None
                            job["message"] = "估计背景局部噪声…"
                            model = noise_model(image, read(target) if target else None, progress, canceled)
                            self.denoise_models[image_id] = dict(model=model, target=target)
                            job["result"] = model
                        else:
                            if image_id not in self.denoise_models:
                                raise ValueError("噪声模型已失效，请重新读取生成")
                            entry = self.denoise_models[image_id];options = request["options"]
                            detail = number(options, "detail", .5, 0, 1)
                            strength = number(options, "strength", .5, 0, 1)
                            correlated = options.get("correlated", False)
                            if not isinstance(correlated, bool):raise ValueError("相关色噪选项必须为布尔值")
                            model = dict(entry["model"], sigma=entry["model"]["backgroundSigma"] if correlated else entry["model"]["sigma"])
                            if options.get("mode", "chroma") not in ("chroma", "joint") or (color_count(image) == 1 and options.get("mode", "chroma") != "joint"):
                                raise ValueError("灰度请使用亮度降噪；RGB可选择仅色噪或联合模式")
                            view = request.get("view", "result")
                            target = read(entry["target"]) if entry["target"] else None
                            cached = entry.get("candidate")
                            reused = bool(cached and cached["detail"] == detail and cached["sigma"] == model["sigma"])
                            computed = False
                            if strength and model["sigma"] and view == "result" and not reused:
                                job["message"] = "按背景小块计算NLM；取消在当前块完成后生效…"
                                candidate_id = self.create(image.shape[1], image.shape[0], color_count(image), "denoise-delta", dtype="<f8")
                                try:
                                    candidate = self.images[candidate_id]
                                    details = filter_delta(image, model, candidate["data"], detail, target, lambda x:progress(.85*x), canceled)
                                    candidate["data"].flush();candidate.update(ready=True, rows=image.shape[0])
                                    entry["candidate"] = dict(image=candidate_id, sigma=model["sigma"], **details)
                                except Exception:
                                    self.delete(candidate_id);raise
                                if cached:self.delete(cached["image"])
                                cached = entry["candidate"];computed = True
                            job["message"] = "混合完整尺寸降噪预览…"
                            output_id = self.create(image.shape[1], image.shape[0], image.shape[2])
                            try:
                                output = self.images[output_id]
                                stats = mix_denoise(image, model, read(cached["image"], "denoise-delta") if cached else None,
                                    output["data"], options, target, view, lambda x:progress(.85+.15*x if computed else x), canceled)
                                output["data"].flush();output.update(ready=True, rows=image.shape[0])
                                job["result"] = dict(image=output_id, stats=stats, filterReused=reused)
                            except Exception:
                                self.delete(output_id);raise
                    elif operation in ("colorFit", "colorRender"):
                        from .sky_color import fit_color, render_color
                        image_id = request["image"]
                        image = read(image_id, "color-source")
                        canceled = lambda: job.get("cancel", False)
                        if operation == "colorFit":
                            self.color_models.pop(image_id, None)
                            job["message"] = "分析指定天空背景颜色…"
                            protection = request.get("protection")
                            model = fit_color(image, read(request["sampling"]), read(protection) if protection else None, progress, canceled)
                            self.color_models[image_id] = dict(model=model, protection=protection)
                            job["result"] = model
                        else:
                            job["message"] = "计算完整尺寸受保护颜色…"
                            if image_id not in self.color_models:
                                raise ValueError("颜色模型已失效，请重新生成取样建议")
                            cached = self.color_models[image_id]
                            output_id = self.create(image.shape[1], image.shape[0], image.shape[2])
                            try:
                                entry = self.images[output_id]
                                stats = render_color(image, cached["model"], entry["data"], request["options"],
                                                     read(cached["protection"]) if cached["protection"] else None,
                                                     request.get("view", "result"), progress, canceled)
                                entry["data"].flush()
                                entry.update(ready=True, rows=image.shape[0])
                                job["result"] = dict(image=output_id, stats=stats)
                            except Exception:
                                self.delete(output_id)
                                raise
                    elif operation in ("maskGenerate", "maskSave"):
                        from .protection_masks import make_mask, save_mask
                        canceled = lambda: job.get("cancel", False)
                        if operation == "maskGenerate":
                            job["message"] = "生成完整尺寸保护蒙版…"
                            options = request["options"]
                            purpose = "image" if options.get("mode") == "subject" else "mask-source"
                            image, details = make_mask(read(request["image"], purpose), options, progress, canceled)
                            output_id = self.save(image)
                            if canceled():
                                self.delete(output_id)
                                raise InterruptedError("蒙版生成已取消")
                            self.protection_masks[output_id] = details
                            job["result"] = dict(details, image=output_id)
                        else:
                            job["message"] = "保存32位灰度蒙版副本…"
                            image_id = request["image"]
                            if image_id not in self.protection_masks:
                                raise ValueError("蒙版结果已失效，请重新生成")
                            job["result"] = save_mask(read(image_id), self.protection_masks[image_id], request["output"], canceled)
                    elif operation == "enhance":
                        from .sky_detail import reference_tiff
                        from .sky_signal import local_enhance, reference_enhance
                        source = read(request['image'])
                        if source.shape[2] != 4 or not self.images[request['image']].get('opaque16'):
                            raise ValueError('云气增强需要完全不透明的 16 位 RGB 无星底图。')
                        mode = request.get('mode', 'milkyway')
                        reference = request.get('source')
                        layers = {} if request.get('layers') is True else None
                        options = dict(strength=request.get('strength', .35), progress=progress, layers=layers,
                                       canceled=lambda: job.get('cancel', False))
                        weights = None
                        mask = request.get('protection')
                        if mask == request['image']:
                            raise ValueError('请使用单独的保护选区。')
                        if (mode == 'siril' or reference is not None) and not reference:
                            raise ValueError('请指定 Siril 无星参考图。')
                        options['protection'] = read(mask) if mask else None
                        if reference:
                            job['message'] = '核对 Siril 无星图配准并提取信号…'
                            with reference_tiff(reference) as (pixels, meta):
                                output, weights, details = reference_enhance(
                                    source, pixels, mode, auto_align=request.get('autoAlign', True), **options)
                            details['alignment']['sourceICC'] = (meta['icc'] or {}).get('name')
                        else:
                            job['message'] = '分析无星底图的局部信号…'
                            output, weights, stats = local_enhance(source, mode, **options)
                            details = dict(signal=stats)
                        if layers is None and request.get('difference') is True:
                            # A second clipped effect adds only its own change in Linear Light.
                            # Preserve the original source and its alpha for later adjustments.
                            for y in range(0, len(output), 128):
                                if job.get('cancel'):
                                    raise InterruptedError('云气增强已取消。')
                                rgb = output[y:y+128, :, :3]
                                rgb -= source[y:y+128, :, :3]
                                rgb *= .5
                                rgb += .5
                            details['difference'] = True
                        if layers is not None:
                            del output
                            job['message'] = '分层写入灰底线性光…'
                            saved, details['layers'] = self.save_detail_layers(source, layers, job)
                            layers.clear()
                        else:
                            saved = self.save_star_result(output)
                            self.images[saved]['packed16'] = True
                        job['result'] = dict(image=saved, packed16=True, **details)
                        if weights is not None:
                            key_mask = self.save(weights[..., None])
                            self.images[key_mask].update(weights=True, packed16=True)
                            self.images[saved]['weightImage'] = job['result']['weightImage'] = key_mask
                        if job.get('cancel'):
                            raise InterruptedError('云气增强已取消。')
                    elif operation == "processStars":
                        import cv2
                        from .star_processing import process_stars, curve_values, processing_source, star_basis, preview_region
                        if job.get("cancel"):
                            job["state"] = "canceled"
                            return
                        job["message"] = "正在加工星点…"
                        scale = float(request.get("scale", 1))
                        encoding = request.get("starEncoding", "black")
                        self.basis = None
                        processing_source(self.processing_cache, request["image"], scale, encoding)
                        options = {"encoding": encoding} if encoding != "black" else {}
                        options["canceled"] = lambda: job.get("cancel", False)
                        def cataloging(done=None, total=0, crowded=False):
                            if done is None:
                                job.pop('cataloging', None)
                                job['message'] = '正在加工星点…'
                                return
                            title = '正在识别密集星点' if crowded else '正在识别星点'
                            if total:
                                title += f' · {done}/{total} 块'
                                # The remaining catalog work and full render follow.
                                progress(max(job['progress'], .2*done/total))
                            job.update(cataloging=True, message=title)
                        options["cataloging"] = cataloging
                        purpose = "star-source" if encoding == "signed" and self.images[request["image"]]["purpose"] == "star-source" else "image"
                        pixels = read(request["image"], purpose)
                        if encoding in ('black', 'gray') and self.images[request["image"]].get('opaque16'):
                            self.processing_cache['opaque16'] = pixels
                        mode = 'glow' if request.get("glowBasis") is True else 'reduction'
                        gray_basis = (encoding == 'gray' and request.get('packed16') is True
                                      and self.processing_cache.get('opaque16') is pixels)
                        want_basis = request.get(mode+"Basis") is True and (encoding == 'black' or gray_basis) and scale == 1
                        box = request.get('previewRegion')
                        split = request.get('splitGlow') is True
                        if request.get('selectionOnly') is True:
                            if request.get('preview') is not True or split or want_basis or box is not None:
                                raise ValueError('筛选图仅用于预览。')
                            options['selection_only'] = True
                        if split:
                            if (encoding not in ('black', 'gray') or scale != 1 or request.get('preview') or want_basis or
                                    box is not None or pixels.shape[2] != 4 or
                                    self.processing_cache.get('opaque16') is not pixels):
                                raise ValueError('独立辉光需要完全不透明的 16 位 RGB 星点。请取消单独输出后重试。')
                            options['glow_output'] = np.empty((*pixels.shape[:2], 3), 'f4')
                        native_view = (request.get('waitForPreview') is True and scale == 1
                                       and self.processing_cache.get('opaque16') is pixels)
                        if (want_basis or native_view) and request.get('packed16') is True and box is not None:
                            try:
                                patch = preview_region(pixels, box, request['settings'], self.path,
                                                       self.processing_cache, options['canceled'], encoding)
                            except (ValueError, MemoryError, cv2.error):
                                patch = None  # A stale or costly view must not prevent full processing.
                            if patch is not None and not job.get('cancel'):
                                self.star_regions[key] = patch
                                with self.changed:
                                    job['region'] = box
                                    self.changed.notify_all()
                            del patch
                        try:
                            # A live radius edit can supersede the full render.
                            # Never wait beyond the deadline, or without a patch.
                            with self.changed:
                                if 'region' in job and job.get('deferFull') and not job.get('cancel'):
                                    remaining = deadline-time.monotonic()
                                    if remaining > 0:
                                        self.changed.wait_for(lambda: not job.get('deferFull') or job.get('cancel'),
                                                              timeout=remaining)
                                job.pop('deferFull', None)
                            if job.get('cancel'):
                                raise InterruptedError('星点加工已取消')
                            output, details = process_stars(pixels, request["settings"],
                                                           self.path, scale, progress, self.processing_cache, **options)
                        finally:
                            job.pop('region', None)
                            self.star_regions.pop(key, None)
                        if job.get("cancel"):
                            job["state"] = "canceled"
                            return
                        curve = curve_values(np.linspace(0, 1, 256), request["settings"].get("curve", {})).tolist()
                        save = self.save_star_result if request.get("resident") is True else self.save
                        job["result"] = {"image": save(output), **details, "curve": curve}
                        if split:
                            light = save(options.pop('glow_output'))
                            self.images[job['result']['image']]['glowImage'] = light
                            self.images[light]['packed16'] = True
                            job['result']['glowImage'] = light
                            if job.get('cancel'):
                                raise InterruptedError('星点加工已取消')
                        # Keep the canonical output float32. Only the final PS16
                        # transfer may use the same rounding as the UXP writer.
                        if request.get("packed16") is True and encoding in ("black", "gray") and scale == 1:
                            stored = self.images[job["result"]["image"]]
                            stored["packed16"] = True
                            job["result"]["packed16"] = True
                            # process_stars preserves alpha. Only the verified
                            # full-range upload may vouch for every pixel.
                            if encoding == 'black' and pixels.shape[2] == 4 and self.processing_cache.get('opaque16') is pixels:
                                stored["rgb16"] = job["result"]["rgb16"] = True
                        if want_basis:
                            # Both controls use the same exact image and cache. Only
                            # describe the alternate endpoints, never render them here.
                            result = job['result']
                            modes = [mode]
                            if request.get('alternateBasis') is True and result.get('packed16'):
                                modes.append('glow' if mode == 'reduction' else 'reduction')
                            for name in modes:
                                try:
                                    basis = star_basis(pixels, request["settings"], self.processing_cache, name,
                                                       options['canceled'], curved=request.get('glowCurve') is True)
                                except (MemoryError, cv2.error):
                                    break  # Keep the exact result.
                                if job.get("cancel"):
                                    raise InterruptedError("星点加工已取消")
                                if basis is None:
                                    break
                                if gray_basis:
                                    basis['gray'] = True
                                if name == mode:
                                    self.basis = dict(image=result['image'], source=request['image'], params=basis)
                                else:
                                    self.basis['alternate'] = basis
                                    result['alternateBasis'] = name
                                result[name+'Basis'] = basis.get('interval', True)
                                if 'curve' in basis:
                                    result['glowCurve'] = basis['curve']
                                if not gray_basis and name == 'reduction' and request.get('basisChanges') is True and result.get('packed16'):
                                    self.basis['changes'] = result['basisChanges'] = True
                                if name == 'reduction' and basis['glow'] is not None:
                                    result['haloReuseLimit'] = basis['maxDelta']
                            if not gray_basis and request.get('jointBasis') is True and 'alternateBasis' in result and 'glowCurve' in result:
                                from .star_processing import joint_basis
                                try:
                                    shared = joint_basis(pixels, request['settings'], self.processing_cache,
                                                         result['glowBasis'], options['canceled'])
                                except (MemoryError, cv2.error):
                                    shared = None
                                if shared:
                                    self.basis['joint'] = shared
                                    result.update(jointBasis=shared['width'], jointLimit=shared['maxDelta'],
                                                  jointCurve=result['glowCurve'])
                                    result.pop('basisChanges', None)
                        if request.get("preview") and not options.get('selection_only'):
                            import base64
                            rgb = output[..., :color_count(output)].copy()
                            if output.shape[2] != rgb.shape[2]:
                                rgb *= output[..., -1:]
                            if rgb.shape[2] == 1:
                                rgb = np.repeat(rgb, 3, axis=2)
                            buffer = io.BytesIO()
                            Image.fromarray(np.rint(rgb*255).astype(np.uint8)).save(buffer, format="PNG")
                            job["result"]["preview"] = "data:image/png;base64,"+base64.b64encode(buffer.getvalue()).decode()
                        if job.get("cancel"):
                            self.delete(job.pop("result")["image"])
                            job["state"] = "canceled"
                            return
                    elif operation == "extract":
                        def canceled():
                            return job.get('cancel', False)
                        if canceled():
                            raise InterruptedError()
                        original = read(request["image"])
                        validate_image(original)
                        colors = np.asarray(original[..., :color_count(original)])
                        if request.get("engine", "starnet") != "starnet":
                            raise ValueError("星点分离仅支持 StarNet++；请在星点提取模型中配置程序位置。")
                        folder = self.path / key
                        folder.mkdir()
                        timings = {}
                        def engine_report(state):
                            timings.update({name: value for name, value in state.items() if name.endswith("Seconds")})
                            job.update({name: value for name, value in state.items() if name in ("message", "provider")})
                        try:
                            bg = starnet(colors, folder, request.get("executable", str(ROOT / "engines/starnet/starnet++.exe")),
                                         int(request.get("stride", 256)), progress, request.get("license_sha256"), engine_report, canceled)
                        finally:
                            # Only disposable engine pixels in this unique job directory. Keep the log.
                            for name in ('input.tif', 'input.fits', 'starless.tif', 'starless.fits'):
                                try:
                                    (folder/name).unlink(missing_ok=True)
                                except OSError as error:
                                    print('StarNet temporary file cleanup:', error, flush=True)
                        if canceled():
                            raise InterruptedError()
                        job["message"] = "生成背景和星点图层…"
                        separate_started = time.perf_counter()
                        preserve_model = request.get("preserveModelBackground", False)
                        encoding = request.get("starEncoding", "gray") if preserve_model else "black"
                        bg, stars = separate(original, bg, request.get("mode", "screen"), preserve_model, encoding)
                        saved = {}
                        try:
                            for name, data in (('background', bg), ('stars', stars)):
                                if canceled():
                                    raise InterruptedError()
                                saved[name] = self.save(data)
                            if canceled():
                                raise InterruptedError()
                        except Exception:
                            for image_id in saved.values():
                                self.delete(image_id)
                            raise
                        job["result"] = {**saved, "starEncoding": encoding,
                                         "timings": timings, "provider": job.get("provider", "CPU（旧版）")}
                        source = self.images[request["image"]]
                        if request.get("packed16") is True and source.get("upload16") and encoding != "signed":
                            # Both results inherit the full source alpha, including cropped layers.
                            transfer = dict(packed16=True, rgb16=original.shape[2] == 4 and source.get('opaque16', False))
                            job["result"].update(transfer)
                            for image_id in saved.values():
                                self.images[image_id].update(transfer)
                        timings["separateSeconds"] = time.perf_counter()-separate_started
                    elif operation == "mix":
                        b = read(request["background"])
                        s = read(request["stars"])
                        if b.shape != s.shape:
                            raise ValueError("图层尺寸或通道不一致")
                        result = np.empty_like(b)
                        for y in range(0, b.shape[0], 128):
                            result[y:y+128] = combine(sequence(b[y:y+128], request.get("bchain", []), request["bp"]),
                                                     sequence(s[y:y+128], request.get("schain", []), request["sp"]), request["mode"])
                            progress(min(1, (y+128)/b.shape[0]))
                        job["result"] = {"image": self.save(result)}
                    else:
                        raise ValueError("未知操作")
                    job.update(state="done", progress=1)
            except Exception as e:
                if operation in ("processStars", "enhance") and "result" in job:
                    failed = job.pop("result")["image"]
                    if failed in self.images:
                        self.delete(failed)
                if operation in ("fitsInspect", "fitsImport", "denoiseFit", "denoiseRender", "colorFit", "colorRender", "maskGenerate", "maskSave", "stackCrop", "processStars", "enhance", "extract", "prepareInspect", "prepareLinear", "backgroundFit", "backgroundRender", "stretchInspect", "stretchRender", "stretchSave") and job.get("cancel"):
                    job["state"] = "canceled"
                elif operation == "stack" and isinstance(e, InterruptedError) and job.get("cancel"):
                    job["state"] = "canceled"
                else:
                    if operation == "stack" and getattr(e,"failed_file",None):
                        job.update(failedFile=e.failed_file,alignment=e.alignment)
                    job.update(state="error", error=str(e))
            finally:
                if operation == "processStars":
                    with self.changed:
                        job.pop('deferFull', None)
                        self.changed.notify_all()
        threading.Thread(target=run, daemon=True).start()
        return key


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Do not log tokens, image bytes, or full query strings.
        print(f"{self.command} {urlparse(self.path).path} {args[1] if len(args)>1 else ''}", flush=True)

    def reply(self, data, status=200, kind="application/json"):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8") if kind == "application/json" else data
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(payload)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Star-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.end_headers()

    def do_GET(self):
        self.handle_api()

    def do_POST(self):
        self.handle_api()

    def do_DELETE(self):
        self.handle_api()

    def handle_api(self):
        if not secrets.compare_digest(self.headers.get("X-Star-Token", ""), self.server.token):
            self.reply({"error": "本地服务认证失败"}, 403)
            return
        try:
            self.server.last_activity = time.monotonic()
            store = self.server.store
            path = urlparse(self.path)
            parts = path.path.strip("/").split("/")
            q = {k: v[0] for k, v in parse_qs(path.query).items()}
            if self.command == "GET" and parts == ["health"]:
                self.reply({"ok": True, "version": VERSION, "session": store.session})
                return
            length = int(self.headers.get("Content-Length", 0))
            if length < 0 or length > 64*1024*1024:
                raise ValueError("请求过大，请分块上传")
            body = self.rfile.read(length) if self.command == "POST" else b""
            image_purposes = {"images": "image", "mask-sources": "mask-source", "color-sources": "color-source", "denoise-sources": "denoise-source", "star-sources": "star-source"}
            if self.command == "POST" and len(parts) == 1 and parts[0] in image_purposes:
                r = json.loads(body)
                components = int(r["components"])
                key = store.create(int(r["width"]), int(r["height"]), components, image_purposes[parts[0]])
                reply = {"id": key}
                if parts[0] == "images" and r.get("upload16") is True and components in (2, 4):
                    reply["upload16"] = store.images[key]["upload16"] = True
                self.reply(reply)
            elif len(parts) == 2 and parts[0] in image_purposes:
                key = parts[1]
                purpose = image_purposes[parts[0]]
                if store.images[key]["purpose"] != purpose:
                    raise ValueError("图像来源类型与入口不符")
                if self.command == "POST":
                    self.reply({"ready": store.upload_band(key, purpose, q, body)})
                elif self.command == "GET":
                    y, rows = int(q.get("y", 0)), int(q.get("rows", 128))
                    self.reply(store.image_band(key, purpose, y, rows, q.get("format", "f32")),
                               kind="application/octet-stream")
                elif self.command == "DELETE":
                    store.delete(key)
                    self.reply({"ok": True})
            elif self.command == "GET" and len(parts) == 2 and parts[0] == "star-basis":
                end = 'changes' if q["end"] == 'changes' else int(q["end"])
                band = store.basis_band(parts[1], end, int(q["y"]), int(q["rows"]), q.get('mode'))
                self.reply(memoryview(band).cast('B'), kind="application/octet-stream")
            elif self.command == "POST" and parts == ["starnet-info"]:
                self.reply(starnet_info(json.loads(body)["executable"]))
            elif self.command == "POST" and parts == ["starnet-discover"]:
                from .starnet_install import discover_starnet
                self.reply(discover_starnet(json.loads(body).get("current", "")))
            elif self.command == "POST" and parts == ["jobs"]:
                request = json.loads(body)
                created = {"id": store.job(request)}
                if request['op'] == 'processStars' and request.get('waitForPreview') is True:
                    created['waitForPreview'] = True
                    if request.get('deferFull') is True:
                        created['deferFull'] = True
                self.reply(created)
            elif self.command == "POST" and len(parts) == 3 and parts[0] == "jobs" and parts[2] == "finish":
                store.signal_job(parts[1])
                self.reply({"ok": True})
            elif self.command == "POST" and len(parts) == 3 and parts[0] == "jobs" and parts[2] == "release":
                self.reply({"released": store.release_job(parts[1])})
            elif self.command == "GET" and len(parts) == 3 and parts[0] == "jobs" and parts[2] == "region":
                region = store.star_regions.get(parts[1])
                if region is None or store.jobs[parts[1]].get("cancel"):
                    raise ValueError("当前视野已失效")
                self.reply(memoryview(region).cast('B'), kind="application/octet-stream")
            elif len(parts) == 2 and parts[0] == "jobs" and self.command in ("GET", "DELETE"):
                if self.command == "DELETE":
                    store.signal_job(parts[1], cancel=True)
                self.reply(store.status(parts[1], q.get('wait') if self.command == 'GET' else None))
            elif self.command == "POST" and parts == ["preview"]:
                r = json.loads(body)
                b, s = store.get(r["background"]), store.get(r["stars"])
                step = max(1, int(np.ceil(max(b.shape[:2])/1600)))
                b, s = sequence(b[::step, ::step], r.get("bchain", []), r["bp"]), sequence(s[::step, ::step], r.get("schain", []), r["sp"])
                mix = combine(b, s, r["mode"])
                def png(a):
                    import base64
                    rgb = a[..., :color_count(a)]
                    if rgb.shape[2] == 1:
                        rgb = np.repeat(rgb, 3, axis=2)
                    f = io.BytesIO()
                    Image.fromarray(np.rint(rgb*255).astype(np.uint8)).save(f, format="PNG")
                    return "data:image/png;base64," + base64.b64encode(f.getvalue()).decode()
                def hist(a):
                    n = color_count(a)
                    visible = a[..., n] > 0 if n != a.shape[2] else np.ones(a.shape[:2], dtype=bool)
                    return [np.histogram(a[..., k][visible], bins=256, range=(0, 1))[0].tolist() for k in range(n)]
                canvas = {"id":store.preview(mix), "width":mix.shape[1], "height":mix.shape[0], "components":mix.shape[2]} if r.get("canvas") else None
                self.reply({"background": png(b), "stars": png(s), "mix": png(mix), "canvas":canvas,
                            "bh": hist(b), "sh": hist(s),
                            "bc": stretch_curve_list(r["bp"]), "sc": stretch_curve_list(r["sp"])})
            elif self.command == "POST" and parts == ["sample"]:
                r = json.loads(body)
                a = store.get(r["image"])
                x, y = int(float(r["u"])*a.shape[1]), int(float(r["v"])*a.shape[0])
                if not (0 <= x < a.shape[1] and 0 <= y < a.shape[0]):
                    raise ValueError("请在图像范围内取样")
                a = sequence(a[max(0,y-1):y+2,max(0,x-1):x+2], r.get("chain", []), {})
                n = color_count(a)
                visible = a[..., n]>0 if n!=a.shape[2] else np.ones(a.shape[:2], dtype=bool)
                if not visible.any():
                    raise ValueError("取样位置是透明区域")
                rgb = a[..., :n][visible].mean(axis=0)
                lum = float(rgb[0] if n==1 else rgb @ np.array([.2126,.7152,.0722]))
                self.reply({"value": lum})
            else:
                self.reply({"error": "路径不存在"}, 404)
        except (ValueError, KeyError, TypeError, OSError) as e:
            self.reply({"error": str(e)}, 400)
        except Exception as e:
            self.reply({"error": str(e)}, 500)


def stretch_curve_list(p):
    from .algorithms import stretch_curve
    return stretch_curve(np.linspace(0, 1, 256), p).tolist()


class LoopbackServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer normally calls getfqdn(), which can block for tens of seconds
        # on offline Macs. Our client always connects to this numeric loopback IP.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--idle-seconds", type=float, default=90)
    parser.add_argument("--config", type=Path, default=ROOT / "plugin/bridge.json")
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    folder = ROOT / "artifacts/jobs" / time.strftime("%Y%m%d-%H%M%S")
    server = LoopbackServer(("127.0.0.1", args.port), Handler)
    # server_close must wait for any last image read/upload before unmapping.
    server.daemon_threads = False
    Handler.timeout = max(10, args.idle_seconds)
    server.token = config["token"]
    server.store = Store(folder)
    server.last_activity = time.monotonic()
    def idle_exit():
        while True:
            time.sleep(min(5, args.idle_seconds))
            working = any(j["state"] in ("running", "queued") for j in list(server.store.jobs.values()))
            if not working and time.monotonic()-server.last_activity > args.idle_seconds:
                print("Panel disconnected; stopping idle component.", flush=True)
                server.shutdown()
                return
    threading.Thread(target=idle_exit, daemon=True).start()
    print(f"Star Layers bridge listening on 127.0.0.1:{args.port}", flush=True)
    server.serve_forever()
    server.server_close()
    server.store.release_images()


if __name__ == "__main__":
    main()
