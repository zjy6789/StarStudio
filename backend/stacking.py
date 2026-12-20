"""Star registration and bounded-memory, scene-linear stacking."""
import shutil
import tempfile
import time
import warnings
from contextlib import ExitStack
from pathlib import Path

import astroalign
import cv2
import numpy as np
import sep
from scipy.spatial import cKDTree

from .stack_io import ordered_paths, read_frame, preview_png, RAW_EXTENSIONS
from .calibration import Calibration, selected_paths
from .stack_layers import layer_targets, save_layers, save_single
from .stack_quality import coverage_report, composition_preview, file_sha256
from .ground_alignment import prepare_ground, register_ground
from .linear_preparation import fingerprint

MODES = {'mean', 'median', 'sigma', 'maximum', 'minimum'}
cv2.setNumThreads(min(8, cv2.getNumberOfCPUs()))


class FrameAlignmentError(ValueError):
    def __init__(self, file, reason, records):
        super().__init__(f'{Path(file).name} 对齐失败：{reason}')
        self.failed_file = file
        self.alignment = list(records)


def selected_reference(files, reference):
    if reference is None:
        return len(files)//2
    if isinstance(reference,str):
        selected = str(Path(reference).resolve()).casefold()
        for index, file in enumerate(files):
            if file.casefold() == selected:
                return index
    raise ValueError('基准帧必须是本组所选照片之一。')


def inspect(paths, reference=None):
    files = ordered_paths(paths)
    index = selected_reference(files,reference)
    image, meta = read_frame(files[index])
    h, w = image.shape[:2]
    return {'paths':files, 'reference':index, 'name':Path(files[index]).name, 'width':w, 'height':h,
            'raw':all(Path(p).suffix.lower() in RAW_EXTENSIONS for p in files),
            'preview':preview_png(image, meta), 'cacheGB':round(len(files)*h*w*3*4/1024**3, 2)}


def star_catalog(image, strokes):
    """SEP centroids at full resolution; compact sources exclude terrain edges."""
    mono = np.ascontiguousarray(image.mean(axis=2), dtype=np.float32)
    background = sep.Background(mono, bw=64, bh=64)
    mono -= background.back()
    objects = sep.extract(mono, 5., err=background.rms(), minarea=4)
    good = (objects['a'] < 12) & (objects['b'] > .45) & (objects['a']/np.maximum(objects['b'],.1) < 1.8) & (objects['flag'] < 8)
    objects = objects[good]
    objects = objects[np.argsort(objects['flux'])[::-1]]
    points = np.column_stack([objects['x'], objects['y']])
    h, w = image.shape[:2]
    # Brush segments are specified in reference coordinates, and applied to every frame.
    keep = np.ones(len(points), dtype=bool)
    for stroke in strokes:
        radius = float(stroke['radius'])*max(h,w)
        brush = np.asarray(stroke['points'], dtype=float)*[w,h]
        for i, start in enumerate(brush):
            end = brush[min(i+1,len(brush)-1)]
            vector = end-start
            t = np.clip(((points-start)@vector)/max(float(vector@vector),1e-12),0,1)
            distance = np.linalg.norm(points-(start+t[:,None]*vector),axis=1)
            keep &= distance > radius
    return points[keep][:300]


def stationary_points(reference, first, last, tolerance=1.2):
    """Keep only candidates static at both temporal extremes; never mask an immobile sky."""
    if min(len(reference),len(first),len(last)) < 8:
        return np.empty((0,2))
    d1 = cKDTree(first).query(reference)[0]
    d2 = cKDTree(last).query(reference)[0]
    fixed = (d1 < tolerance) & (d2 < tolerance)
    moving = (~fixed) & (np.maximum(d1,d2) > 2*tolerance)
    return reference[fixed] if moving.sum() >= 8 else np.empty((0,2))


def moving_points(points, fixed):
    return points[cKDTree(fixed).query(points)[0] > 1.5] if len(fixed) else points


def register(points, reference):
    if min(len(points),len(reference)) < 6:
        raise ValueError('有效星点不足 6 个；请调整画笔蒙版或更换素材。')
    transform, (source, target) = astroalign.find_transform(points, reference, max_control_points=100)
    # Refine using all detected stars after triangle matching; enforce credible pixel residuals.
    from skimage.transform import estimate_transform
    for _ in range(2):
        distances, indices = cKDTree(reference).query(transform(points))
        good = distances < 2
        if good.sum() >= 6:
            source, target = points[good], reference[indices[good]]
            transform = estimate_transform('similarity', source, target)
    matrix = transform.params
    # A rotating wide sky is projective. Refine star correspondences, never terrain corners.
    distances, indices = cKDTree(reference).query(transform(points))
    good = distances < 8
    if good.sum() >= 12:
        candidate, inliers = cv2.findHomography(points[good],reference[indices[good]],cv2.RANSAC,1.,maxIters=2000,confidence=.995)
        if candidate is not None and inliers.sum() >= 12:
            source = points[good][inliers.ravel().astype(bool)]
            target = reference[indices[good]][inliers.ravel().astype(bool)]
            matrix = candidate
    projected = cv2.perspectiveTransform(source[:,None,:].astype(np.float64),matrix)[:,0]
    residual = np.linalg.norm(projected-target,axis=1)
    rms = float(np.sqrt(np.mean(residual**2)))
    if len(source) < 6 or rms > 1.:
        raise ValueError(f'星点对齐可信度不足：{len(source)} 个匹配，RMS {rms:.2f} 像素。')
    return matrix, {'matches':len(source), 'rms':rms, 'matrix':matrix.tolist()}


def warp_tile(image, matrix, y, rows):
    h, w = image.shape[:2]
    if matrix.shape == (2,3):
        matrix = np.vstack([matrix,[0,0,1]])
    if np.allclose(matrix, np.eye(3), atol=1e-10):
        return image[y:y+rows], np.ones((rows,w),dtype=bool)
    local = matrix.copy()
    local[1] -= y*local[2]
    aligned = cv2.warpPerspective(image,local,(w,rows),flags=cv2.INTER_LANCZOS4,borderMode=cv2.BORDER_CONSTANT)
    inverse = np.linalg.inv(matrix)
    xx = np.arange(w)[None,:]
    yy = np.arange(y,y+rows)[:,None]
    divisor = inverse[2,0]*xx+inverse[2,1]*yy+inverse[2,2]
    sx = (inverse[0,0]*xx+inverse[0,1]*yy+inverse[0,2])/divisor
    sy = (inverse[1,0]*xx+inverse[1,1]*yy+inverse[1,2])/divisor
    valid = (sx >= 3) & (sx < w-4) & (sy >= 3) & (sy < h-4)
    return aligned, valid


def reduce_tile(data, mode):
    """NaN denotes absent coverage; zero-padded edges never darken a stack."""
    if mode == 'median':
        return np.nanmedian(data,axis=0)
    if mode == 'sigma':
        a = data.copy()
        for _ in range(3):
            center = np.nanmedian(a,axis=0)
            mad = np.nanmedian(np.abs(a-center),axis=0)*1.4826
            deviation = np.nanstd(a,axis=0)
            # A zero MAD with at least 3 values indicates a repeated, reliable signal.
            scale = np.where((mad == 0) & (np.sum(np.isfinite(a),axis=0) >= 3),0,np.maximum(mad,deviation*.1))
            a[np.abs(a-center) > 3*scale] = np.nan
        return np.nanmean(a,axis=0,dtype=np.float64).astype(np.float32)
    raise ValueError('未知分块堆栈模式。')


def stack(request, scratch, progress, message, cancelled=lambda:False, *, photoshop=True):
    siril = request.get('siril', False)
    if not isinstance(siril, bool):
        raise ValueError('Siril 母版选项必须为开关值。')
    if siril:
        if request.get('target') == 'ground' or request.get('format') == 'fits16':
            raise ValueError('Siril 母版适用于天空堆栈，请使用 DNG、TIFF 或 32 位 FITS。')
        if request.get('format') != 'fits32':
            output = Path(request['output'])
            extra = output.with_name(output.stem+'_Siril.fit')
            if extra.exists() or extra.is_symlink():
                raise ValueError(f'Siril 母版已存在：{extra}。请换用新的结果名称。')
    if request.get('target') != 'both':
        return _stack_one(request,scratch,progress,message,cancelled,photoshop=photoshop)
    if request.get('referenceGround',False):
        raise ValueError('多帧地景和参考单帧只能选择一项。')
    options = request.get('ground',{})
    if not isinstance(options,dict) or set(options)-{'paths','reference','mode','alignGround','groundStart'}:
        raise ValueError('地景堆栈设置无效。')
    started = time.monotonic()
    output = Path(request['output']).resolve()
    layer_targets(output,request.get('format','dng'),multi=True)
    sky = ordered_paths(request['paths'])
    terrain = ordered_paths(options.get('paths',sky))
    groups = selected_paths(request.get('calibration',{}),sky+terrain)
    inputs = set(sky+terrain+[p for group in groups.values() for p in group])
    versions = {Path(p):fingerprint(Path(p)) for p in inputs}
    ratio = len(terrain)/(len(terrain)+len(sky))
    # Stage on the destination volume. The final layer publication renames the float TIFF unchanged.
    with tempfile.TemporaryDirectory(prefix='.starstudio-ground-',dir=output.parent) as folder:
        req = dict(options,paths=terrain,target='ground',format='tiff32',output=str(Path(folder)/'ground.tif'),
                   mode=options.get('mode',request.get('mode','mean')),calibration=request.get('calibration',{}))
        if terrain == sky:
            req.setdefault('reference',request.get('reference'))
        try:
            ground = _stack_one(req,scratch,lambda f: progress(ratio*f),lambda s: message('地景 · '+s),cancelled)
        except FrameAlignmentError as exc:
            raise ValueError('地景组 · '+str(exc)) from exc
        return _stack_one(dict(request,target='sky'),scratch,lambda f: progress(ratio+(1-ratio)*f),
                          lambda s: message('天空 · '+s),cancelled,paired=ground,versions=versions,started=started)


def _stack_one(request, scratch, progress, message, cancelled, *, photoshop=True, paired=None, versions=None, started=None):
    files = ordered_paths(request['paths'])
    target = request.get('target','sky')
    if target not in ('sky','ground'):
        raise ValueError('请选择天空或地景。')
    ground = target == 'ground'
    adjust = request.get('alignGround',False)
    horizon = request.get('groundStart',.7)
    if not isinstance(adjust,bool) or (adjust and not ground):
        raise ValueError('轻微位移校正仅适用于独立地景堆栈。')
    if type(horizon) not in (float,int) or not .1 <= horizon <= .95:
        raise ValueError('地景配准起点应在画面高度的 10% 到 95% 之间。')
    mode = request.get('mode','mean')
    if mode not in MODES:
        raise ValueError('未知堆栈模式。')
    quality = request.get('qualityReport',False)
    if not isinstance(quality,bool):
        raise ValueError('质量报告选项必须为开关值。')
    destination = Path(request['output'])
    if destination.is_symlink():
        raise ValueError('请使用新的结果文件名。')
    output = destination.resolve()
    format = request.get('format','dng')
    if format not in {'dng','tiff16','tiff32','fits16','fits32'}:
        raise ValueError('未知保存格式。')
    suffix = '.dng' if format == 'dng' else '.fit' if format in {'fits16','fits32'} else '.tif'
    if output.suffix.lower() not in ({'.fit','.fits','.fts'} if suffix == '.fit' else {suffix}):
        raise ValueError('输出扩展名与保存格式不一致。')
    settings = request.get('calibration',{})
    groups = selected_paths(settings,files)
    calibration_files = [p for paths in groups.values() for p in paths]
    inputs = {p.casefold() for p in files+calibration_files}
    if str(output).casefold() in inputs:
        raise ValueError('输出不能覆盖堆栈素材。')
    layered = request.get('referenceGround',False)
    if not isinstance(layered,bool):
        raise ValueError('参考地景选项必须为开关值。')
    if ground and layered:
        raise ValueError('地景降噪不需要再导出单帧参考地景。')
    layered = layered or paired is not None
    layer_files = layer_targets(output,format,paired is not None) if layered else None
    if not layered and (output.exists() or output.with_suffix(output.suffix+'.json').exists()):
        raise ValueError('堆栈结果或同名报告已存在，请更换结果名称。')
    photoshop_output = output
    if format in {'fits16','fits32'} and not layered and photoshop:
        photoshop_output = Path(request.get('photoshopOutput',output.with_name(output.stem+'_PS.tif'))).resolve()
        if photoshop_output.suffix.lower() != '.tif' or not photoshop_output.parent.is_dir():
            raise ValueError('Photoshop 临时结果需要存在的文件夹与 .tif 扩展名。')
        if str(photoshop_output).casefold() in inputs or photoshop_output.exists():
            raise ValueError(f'供 Photoshop 打开的 TIFF 已存在：{photoshop_output}。请使用另一个输出名称。')
    strokes = request.get('mask',[])
    reference_index = selected_reference(files,request.get('reference'))
    started = started or time.monotonic()
    records = []
    versions = versions or {Path(p):fingerprint(Path(p)) for p in files+calibration_files}
    def check():
        if cancelled():
            raise InterruptedError('堆栈已取消。')
    with tempfile.TemporaryDirectory(prefix='stack-',dir=scratch) as work, ExitStack() as resources:
        work = Path(work)
        calibration = None
        read = read_frame
        if calibration_files:
            calibration = resources.enter_context(Calibration(settings,groups,work,message,progress,cancelled))
            message('准备传感器校准…')
            calibration.prepare(files[reference_index])
            read = calibration.read_frame
        check()
        message('读取基准帧…')
        reference, meta = read(files[reference_index])
        check()
        shape = reference.shape
        if paired and paired['shape'] != list(shape):
            raise ValueError('天空和地景尺寸不一致，请分别堆栈并在 Photoshop 中调整构图。')
        h, w, c = shape
        needed = reference.nbytes*(len(files)+3 if mode in {'median','sigma'} else 5)
        if shutil.disk_usage(work).free < needed:
            raise ValueError(f'临时磁盘空间不足；此模式约需 {needed/1024**3:.1f} GB。请释放项目所在磁盘空间或使用均值。')
        catalogs = {} if ground else {reference_index:star_catalog(reference,strokes)}
        alignment = prepare_ground(reference,horizon) if adjust else None
        fixed = np.empty((0,2))
        if not ground and request.get('landscape',False):
            message('识别固定地景特征…')
            for index in {0,len(files)-1}:
                check()
                image, _ = read(files[index])
                if image.shape != shape:
                    raise ValueError(f'照片尺寸不一致：{Path(files[index]).name}')
                catalogs[index] = star_catalog(image,strokes)
                del image
            fixed = stationary_points(catalogs[reference_index],catalogs[0],catalogs[len(files)-1])
        targets = [] if ground else moving_points(catalogs[reference_index],fixed)
        if not ground and len(targets) < 6:
            raise FrameAlignmentError(files[reference_index],'基准帧有效星点不足，请调整蒙版或检查照片。',records)
        # Map the reference for reading only. A writable full-frame mapping
        # would stay resident while decoding the frames before the midpoint.
        np.save(work/'reference.npy',reference,allow_pickle=False)
        del reference
        reference_map = np.load(work/'reference.npy',mmap_mode='r')
        accumulator = None
        if mode not in {'median','sigma'}:
            accumulator = np.lib.format.open_memmap(work/'accumulator.npy',mode='w+',dtype='<f8' if mode == 'mean' else '<f4',shape=shape)
            accumulator[:] = 0 if mode == 'mean' else -np.inf if mode == 'maximum' else np.inf
        count = np.lib.format.open_memmap(work/'coverage.npy',mode='w+',dtype='<u2',shape=(h,w))
        count[:] = 0
        cached = []
        try:
            for i, path in enumerate(files):
                check()
                label = '地景累积' if ground else '星点对齐与累积'
                message(f'{label} {i+1}/{len(files)} · {Path(path).name}')
                image, current_meta = (reference_map,meta) if i == reference_index else read(path)
                if image.shape != shape or current_meta['space'] != meta['space']:
                    raise ValueError(f'照片尺寸或颜色空间不一致：{Path(path).name}')
                if meta['space'] == 'camera' and not np.allclose(current_meta['matrix'],meta['matrix'],rtol=.002,atol=.002):
                    raise ValueError('RAW 来源相机或颜色矩阵不一致，请分别堆栈。')
                if i == reference_index or (ground and not adjust):
                    matrix = np.eye(3)
                    detail = {'matches':len(targets),'rms':0.,'matrix':np.eye(3).tolist()}
                elif ground:
                    try:
                        matrix, detail = register_ground(image,alignment)
                    except (ValueError,cv2.error) as e:
                        raise FrameAlignmentError(path,str(e),records) from e
                else:
                    points = catalogs.get(i)
                    if points is None:
                        points = star_catalog(image,strokes)
                    try:
                        matrix, detail = register(moving_points(points,fixed),targets)
                    except Exception as e:
                        raise FrameAlignmentError(path,str(e),records) from e
                records.append({'file':path,**detail})
                aligned = np.lib.format.open_memmap(work/f'frame-{i}.npy',mode='w+',dtype='<f4',shape=shape) if mode in {'median','sigma'} else None
                if aligned is not None:
                    cached.append(Path(aligned.filename))
                for y in range(0,h,128):
                    check()
                    block, valid = warp_tile(image,matrix,y,min(128,h-y))
                    count[y:y+len(block)] += valid
                    if aligned is not None:
                        aligned[y:y+len(block)] = np.where(valid[...,None],block,np.nan)
                    elif mode == 'mean':
                        accumulator[y:y+len(block)] += np.where(valid[...,None],block,0)
                    else:
                        operation = np.maximum if mode == 'maximum' else np.minimum
                        destination = accumulator[y:y+len(block)]
                        operation(destination,block,out=destination,where=valid[...,None])
                        del destination
                    progress(.15+.65*(i+(y+len(block))/h)/len(files))
                    del block, valid  # An identity transform returns a view of the whole frame.
                if aligned is not None:
                    aligned.flush()
                    aligned._mmap.close()
                del image
                if i == reference_index and (not layered or paired is not None):
                    reference_map._mmap.close()
                    reference_map = None
            result = np.lib.format.open_memmap(work/'result.npy',mode='w+',dtype='<f4',shape=shape)
            try:
                message('生成浮点堆栈结果…')
                tile_rows = max(1,min(128,128*1024*1024//(len(files)*w*c*4)))
                for y in range(0,h,tile_rows):
                    check()
                    rows = min(tile_rows,h-y)
                    if cached:
                        data = np.empty((len(cached),rows,w,c),dtype=np.float32)
                        for i, path in enumerate(cached):
                            check()
                            a = np.load(path,mmap_mode='r')
                            try:
                                data[i] = a[y:y+rows]
                            finally:
                                a._mmap.close()
                        with warnings.catch_warnings():
                            warnings.simplefilter('ignore',RuntimeWarning)
                            result[y:y+rows] = reduce_tile(data,mode)
                        del data
                    elif mode == 'mean':
                        result[y:y+rows] = accumulator[y:y+rows]/count[y:y+rows,...,None]
                    else:
                        result[y:y+rows] = accumulator[y:y+rows]
                    progress(.8+.1*(y+rows)/h)
                if accumulator is not None:
                    accumulator._mmap.close()
                    accumulator = None
                message('保存堆栈结果…')
                check()
                if any(fingerprint(p) != version for p,version in versions.items()):
                    raise ValueError('堆栈期间素材发生变化，请检查后重新选择。')
                calibration_info = calibration.summary() if calibration else None
                summary = {'output':str(output),'reference':files[reference_index],'frames':len(files),'mode':mode,
                           'format':format,'shape':list(shape),'target':target,
                           'fixedFeatures':len(fixed),'coverageMin':int(count.min()),'coverageMax':int(count.max()),
                           'alignment':records,'color':meta,
                           'resampling':'Lanczos4 once; reference is not resampled',
                           'calibration':calibration_info}
                if ground:
                    moved = sum(not np.array_equal(r['matrix'],np.eye(3)) for r in records)
                    summary.update(alignGround=adjust, groundStart=horizon if adjust else None, resampledFrames=moved,
                                   resampling='Lanczos4 once for moved frames' if moved else 'none')
                    if calibration_info:
                        calibration_info['order'] = calibration_info['order'].replace(
                            'star alignment','ground alignment' if adjust else 'fixed pixel stack')
                if quality:
                    message('生成几何覆盖与配准报告…')
                    summary['quality'] = coverage_report(count,len(files),check)
                    composition = composition_preview(result,meta,summary['quality']['crop'])
                if layered:
                    if paired:
                        summary['target'] = 'both'
                    summary = save_layers(layer_files,result,reference_map,meta,format,summary,started,check,paired,
                                          siril=request.get('siril',False))
                else:
                    save_single(output,photoshop_output,result,meta,format,summary,started,check,
                                siril=request.get('siril',False))
                if quality:
                    summary['recordSHA256'] = file_sha256(output.with_suffix(output.suffix+'.json'))
                    summary['compositionPreview'] = composition
                progress(1)
                return summary
            finally:
                result._mmap.close()
        finally:
            if isinstance(locals().get('aligned'),np.memmap) and not aligned._mmap.closed:
                aligned._mmap.close()
            for a in [reference_map,accumulator,count]:
                if a is not None:
                    a._mmap.close()
