"""Locate resources beside the source checkout or the packaged runtime."""
import os
from pathlib import Path
import shutil
import sys

ROOT = Path(sys.executable).resolve().parent.parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[1]


def rename_new(source, target):
    """Publish a file or directory without replacing a concurrently created target."""
    if sys.platform != 'darwin':
        return source.rename(target)
    # Plain POSIX rename can overwrite a file or an empty directory. Fail closed
    # if the destination volume does not implement Darwin's RENAME_EXCL.
    import ctypes
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(os.fsencode(source), os.fsencode(target), 0x00000004):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(target))
    return target


def siril_path():
    if sys.platform == 'darwin':
        return Path(shutil.which('siril-cli') or '/Applications/Siril.app/Contents/MacOS/siril-cli')
    candidates = [ROOT / 'engines/siril/bin/siril-cli.exe',
                  Path(os.environ.get('PROGRAMFILES', r'C:\Program Files')) / 'Siril/bin/siril-cli.exe']
    return next((p for p in candidates if p.is_file()), Path(shutil.which('siril-cli') or candidates[0]))
