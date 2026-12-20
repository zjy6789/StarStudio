"""Read-only CLI inspection. Do not interpret a photograph as a star layer."""
from contextlib import contextmanager
from hashlib import sha256
import io
from pathlib import Path
import re
import secrets
import shutil

from .paths import rename_new

TIFF = {'.tiff', '.tif'}
LOCAL_MODES = ('milkyway', 'nebula', 'airglow-green', 'airglow-red')


class UsageError(ValueError):
    """A parameter error containing no user paths or data."""


class InvalidInput(ValueError):
    """Actionable, path-free validation error for the CLI."""


def profile_info(data):
    from PIL import ImageCms
    if not data:
        return None
    try:
        profile = ImageCms.ImageCmsProfile(io.BytesIO(data))
        name = ImageCms.getProfileName(profile).strip()
        space = profile.profile.xcolor_space.strip()
    except (OSError, ValueError, TypeError):
        return {'valid': False}
    return dict(valid=True, name=name, space=space, sha256=sha256(data).hexdigest())


def describe_tiff(file):
    import numpy as np
    page = file.pages[0]
    profile = profile_info(page.tags.valueof(34675))
    w, h = page.imagewidth, page.imagelength
    reasons = []
    if len(file.pages) != 1 or page.tags.get(330) or page.tags.get(37724):
        reasons.append('single_flat_image_required')
    if (page.photometric.name != 'RGB' or page.shape != (h, w, 3)
            or page.planarconfig != 1 or page.extrasamples):
        reasons.append('opaque_chunky_rgb_required')
    if page.dtype != np.dtype('uint16'):
        reasons.append('uint16_required')
    if page.tags.valueof(274, 1) != 1:
        reasons.append('upright_orientation_required')
    if not profile or profile.get('space') != 'RGB':
        reasons.append('embedded_rgb_icc_required')
    if not page.is_memmappable:
        reasons.append('uncompressed_contiguous_required')
    if w*h > 250_000_000 or max(w, h) > 65536:
        reasons.append('size_limit')
    return dict(format='TIFF', width=w, height=h, channels=page.samplesperpixel,
                bits=page.bitspersample, dtype=page.dtype.name, icc=profile,
                orientation=int(page.tags.valueof(274, 1)), compression=page.compression.name,
                starInputIssues=reasons, activeArea=None)


def _inspect_linear_dng(path):
    import tifffile
    from .stack_io import linear_dng_page
    with tifffile.TiffFile(path) as image:
        page = linear_dng_page(image)
        if page is None:
            return None
        w, h = page.imagewidth, page.imagelength
        top, left, bottom, right = page.tags.valueof(50829, (0, 0, h, w))
        white = page.tags.valueof(50717)
        if isinstance(white, tuple) and len(set(white)) == 1:
            white = white[0]
        return dict(format='RAW', linearDng=True, width=w, height=h, channels=3,
                    bits=page.bitspersample, dtype=page.dtype.name, whiteLevel=white, icc=None,
                    orientation=page.tags.valueof(274, image.pages[0].tags.valueof(274, 1)),
                    activeArea=[left, top, right-left, bottom-top],
                    starInputIssues=['raw_requires_development_and_separation'])


def inspect_file(path):
    import tifffile
    from .stack_io import RAW_EXTENSIONS, exposure_metadata
    suffix = path.suffix.lower()
    data = _inspect_linear_dng(path) if suffix == '.dng' else None
    if suffix in TIFF:
        with tifffile.TiffFile(path) as image:
            data = describe_tiff(image)
    elif suffix in RAW_EXTENSIONS and data is None:
        import rawpy
        try:
            with rawpy.imread(str(path)) as raw:
                size = raw.sizes
                data = dict(format='RAW', width=size.width, height=size.height, channels=None,
                            bits=None, whiteLevel=raw.white_level, icc=None,
                            activeArea=[size.left_margin, size.top_margin, size.width, size.height],
                            starInputIssues=['raw_requires_development_and_separation'])
        except rawpy.LibRawError as e:
            raise ValueError('无法读取 RAW 数据。') from e
    elif data is None:
        raise ValueError('只支持 RAW 或 TIFF 检查。')
    metadata = exposure_metadata(path, include_time=True)
    data['capture'] = {k: metadata.get(k) for k in ('model', 'iso', 'exposure', 'aperture', 'focalLength', 'captured')}
    return data


def inspect_path(path):
    from .stack_io import RAW_EXTENSIONS
    if path.is_dir():
        files = [p for p in path.iterdir() if p.suffix.lower() in RAW_EXTENSIONS | TIFF and p.is_file()]
        files.sort(key=lambda p: [int(s) if s.isdigit() else s.casefold() for s in re.split(r'(\d+)', p.name)])
    else:
        files = [path]
    if not files:
        raise InvalidInput('未找到可检查的文件。')
    rows = []
    for p in files:
        try:
            rows.append(dict(file=p.name, **inspect_file(p)))
        except (OSError, ValueError, IndexError, KeyError, TypeError):
            rows.append(dict(file=p.name, issue='unreadable_or_unsupported'))
    readable = [row for row in rows if 'issue' not in row]
    issues = []
    if len(readable) < len(rows):
        issues.append('unreadable_or_unsupported')
    for field in ('format', 'width', 'height', 'bits', 'orientation', 'icc'):
        if readable and any(r.get(field) != readable[0].get(field) for r in readable):
            issues.append('mixed_'+field)
    for field in ('model', 'iso', 'exposure', 'aperture', 'focalLength'):
        values = {r['capture'][field] for r in readable} - {None}
        if len(values) > 1:
            issues.append('mixed_'+field)
    times = sorted(r['capture']['captured'] for r in readable if r['capture']['captured'])
    return dict(files=rows, count=len(rows), compatibilityIssues=issues,
                captureRange=[times[0], times[-1]] if times else None, knownTimes=len(times))


def check_destination(path):
    if path.exists() or path.is_symlink() or not path.parent.is_dir():
        raise FileExistsError('请指定已有父目录下的新目录。')


@contextmanager
def staging(out):
    """Only publish a complete new directory. Refuse a competing writer."""
    check_destination(out)
    # Windows tempfile.mkdtemp retries PermissionError as a name collision
    # even if every candidate is denied. Request one private directory.
    parent = out.parent.resolve()
    path = parent/('.starstudio-'+secrets.token_hex(16))
    path.mkdir(mode=0o700)
    try:
        yield path
        check_destination(out)
        rename_new(path, out)
    except BaseException:
        if path.is_dir() and path.resolve() == path and path.parent == parent:
            shutil.rmtree(path)
        raise


@contextmanager
def star_input(path, *, allow_untagged=False):
    import numpy as np
    import tifffile
    with tifffile.TiffFile(path) as image:
        meta = describe_tiff(image)
        missing = meta['starInputIssues'] == ['embedded_rgb_icc_required'] and 34675 not in image.pages[0].tags
        if meta['starInputIssues'] and not (allow_untagged and missing):
            raise InvalidInput('星点输入不兼容。'+', '.join(meta['starInputIssues']))
        pixels = image.pages[0].asarray(out='memmap')
        try:
            if not isinstance(pixels, np.memmap):
                raise InvalidInput('无法直接映射输入 TIFF。')
            pixels.flags.writeable = False
            yield pixels, image.pages[0].tags.valueof(34675), meta
        finally:
            if isinstance(pixels, np.memmap):
                pixels._mmap.close()
