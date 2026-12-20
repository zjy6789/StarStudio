"""Rebuild SEP 1.4.1 for the optional Windows x64 candidate, without installing it.

From a Windows project venv with NumPy, Cython and setuptools plus MSVC, run
python build_sep.py third-party-sources.zip NEW_DIR
The native module and the complete edited C input stay in NEW_DIR.
"""
from hashlib import sha256
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from zipfile import ZipFile


# Upstream PyPI sdist, also supplied in licenses/third-party-sources.zip.
SOURCE_SHA256 = 'a0c8324ab66ee716080472cb212e4303e6c3e33b0d43763075b20d4cab793b25'

# SEP's addobjdeep grows two potentially multi-megabyte buffers per object.
# Reserve slack without changing its counts, initialization, or arithmetic.
RESERVE = """/* Star Studio, 2026-12-20. Bounded capacity growth, Windows UCRT. */
#include <malloc.h>
static void *reserve_catalog(void *address, size_t bytes) {
  if (bytes < 65536 || !address) return realloc(address, bytes);
  size_t capacity = _msize(address);
  if (capacity == (size_t)-1) return realloc(address, bytes);
  if (capacity >= bytes) return address;
  size_t slack = bytes / 8;
  if (slack > 4194304) slack = 4194304;
  if (bytes > SIZE_MAX - slack) return realloc(address, bytes);
  void *area = realloc(address, bytes + slack);
  return area ? area : realloc(address, bytes);
}
"""


def catalog_digest():
    import numpy as np
    import sep

    if sep.__version__ != '1.4.1' or (sys.argv[2] and Path(sep.__file__).parent != Path(sys.argv[2])):
        raise ValueError('Unexpected SEP module')
    rng = np.random.default_rng(42)
    image = rng.normal(0, .001, (768, 1024)).astype('f4')
    image[::12, ::12] += rng.uniform(.1, 1, image[::12, ::12].shape)
    for shift in ((1, 0), (0, 1), (2, 1)):
        image += .55*np.roll(image, shift, axis=(0, 1))
    background = sep.Background(image)
    background.subfrom(image)
    digest = sha256()
    for threshold, options in [(5., {'err': background.rms()}), (.02, {}), (.05, {'filter_kernel': None})]:
        objects, labels = sep.extract(image, threshold, minarea=4, segmentation_map=True, **options)
        if len(objects) < 1000:
            raise ValueError('Insufficient SEP test sources')
        digest.update(objects)
        digest.update(labels)
    return digest.hexdigest()


def verify(dest):
    cmd = [sys.executable, '-I', str(Path(__file__).resolve()), '--digest']
    stock = subprocess.check_output(cmd+[''])
    if subprocess.check_output(cmd+[str(dest)]) != stock:
        raise ValueError('SEP catalog or segmentation changed')
    print('SEP verified:', stock.decode().strip())


def build(archive, dest):
    with ZipFile(archive) as z:
        raw = z.read('sep-1.4.1.tar.gz')
    if sha256(raw).hexdigest() != SOURCE_SHA256:
        raise ValueError('SEP 1.4.1 source SHA-256 mismatch')
    if sys.platform != 'win32' or sys.prefix == sys.base_prefix:
        raise RuntimeError('Use a dedicated Windows x64 build environment.')
    import numpy
    from Cython.Build import cythonize
    from setuptools import Extension, setup

    dest.mkdir()
    os.chdir(dest)
    Path('src').mkdir()
    with tarfile.open(fileobj=io.BytesIO(raw)) as source:
        for item in source:
            path = Path(*Path(item.name).parts[1:])
            if item.isfile() and (path == Path('sep.pyx') or
                                  path.parent == Path('src') and path.suffix in ('.c', '.h', '.i')):
                path.write_bytes(source.extractfile(item).read())
    extract = Path('src/extract.c')
    text = extract.read_text('utf8')
    for before, after in [
        ('#include "sepcore.h"', '#include "sepcore.h"\n\n'+RESERVE),
        ('objl2obj = realloc(', 'objl2obj = reserve_catalog('),
        ('plist2 = realloc(', 'plist2 = reserve_catalog('),
    ]:
        if text.count(before) != 1:
            raise ValueError('Unexpected SEP extraction source layout')
        text = text.replace(before, after)
    extract.write_text(text, encoding='utf8')
    module = Extension('sep', ['sep.pyx']+sorted(str(p) for p in Path('src').glob('*.c')),
                       include_dirs=[numpy.get_include(), 'src'],
                       define_macros=[('_USE_MATH_DEFINES', '1'),
                                      ('NPY_NO_DEPRECATED_API', 'NPY_2_0_API_VERSION'),
                                      ('SEP_VERSION_STRING', '"1.4.1"')])
    setup(name='sep', version='1.4.1', ext_modules=cythonize([module], language_level=3),
          script_args=['build_ext', '--inplace'])
    verify(Path.cwd())


if __name__ == '__main__':
    if sys.argv[1] == '--digest':
        if sys.argv[2]:
            sys.path.insert(0, sys.argv[2])
        print(catalog_digest())
    else:
        build(Path(sys.argv[1]), Path(sys.argv[2]))
