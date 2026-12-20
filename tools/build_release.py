"""Build a self-contained Windows installer without installing or launching Photoshop."""
import argparse
import hashlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / 'dist'
BUILD = ROOT / 'build'


def fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'StarStudio-build'})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def compiler():
    return Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'


def compile_cs(source, output, extra=()):
    subprocess.run([str(compiler()), '/nologo', '/codepage:65001', '/target:winexe', f'/out:{output}',
                    *extra, str(ROOT / 'tools' / source)], check=True)


def archive(source, target):
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for file in sorted(source.rglob('*')):
            if file.is_file():
                z.write(file, file.relative_to(source).as_posix())


def freeze(build, entry, *, console=False):
    extra = []
    if console:
        for package in ('numpy', 'Pillow', 'scipy', 'tifffile', 'opencv-python-headless', 'ExifRead', 'rawpy', 'sep'):
            extra.extend(['--copy-metadata', package])
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
                    '--onedir', '--console' if console else '--windowed', '--name', 'StarStudioBridge',
                    '--paths', str(ROOT), '--distpath', str(build / 'frozen'),
                    '--workpath', str(build / 'pyinstaller'), '--specpath', str(build),
                    '--collect-all', 'rawpy', '--hidden-import', 'pywt',
                    '--additional-hooks-dir', str(ROOT / 'tools/hooks'),
                    '--exclude-module', 'pytest', '--exclude-module', 'pip',
                    '--exclude-module', 'Cython', '--exclude-module', 'cython',
                    '--exclude-module', 'tkinter', '--exclude-module', 'matplotlib',
                    '--exclude-module', 'colour', '--exclude-module', 'colour_demosaicing',
                    *extra, str(ROOT / 'tools' / entry)], check=True, cwd=ROOT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    version = json.loads((ROOT / 'plugin/manifest.json').read_bytes())['version']
    parser.add_argument('--tag', default='v'+version)
    parser.add_argument('--skip-freeze', action='store_true')
    parser.add_argument('--sources', type=Path, help='Use a previously verified third-party source archive')
    args = parser.parse_args()
    if args.tag != 'v'+version or sys.platform != 'win32' or sys.prefix == sys.base_prefix:
        parser.error('Build the matching stable version in a Windows x64 virtual environment.')
    command = [sys.executable, '-m', 'tools.build_candidate', '--stable', '--optimized-sep']
    if args.sources:
        command.extend(['--sources', str(args.sources.resolve())])
    if args.skip_freeze:
        command.append('--skip-freeze')
    name = f'StarStudio-{version}-Windows-x64'
    setup = DIST/(name+'-Setup.exe')
    if setup.exists():
        raise FileExistsError(setup)
    subprocess.run(command, cwd=ROOT, check=True)
    # Embed the exact same tested ZIP, including CLI entry, pinned panel, source
    # notices, metadata and optimized SEP. No local bridge.json is distributable.
    payload = DIST/(name+'.zip')
    with zipfile.ZipFile(payload) as package:
        manifest = json.loads(package.read('plugin/manifest.json'))
        if (manifest['id'] != 'local.astro.starlayers' or manifest['version'] != version or
                any(f.endswith(('bridge.json', '.ccx')) for f in package.namelist())):
            raise ValueError('Unexpected Windows payload')
        sources = DIST/f'StarStudio-{version}-third-party-sources.zip'
        sources.write_bytes(package.read('licenses/third-party-sources.zip'))
    compile_cs('Setup.cs', setup, ['/reference:System.IO.Compression.dll',
               '/reference:System.IO.Compression.FileSystem.dll', '/reference:System.Web.Extensions.dll',
               '/reference:System.Windows.Forms.dll', f'/resource:{payload},payload.zip'])
    print(f'Built {setup.name} and {payload.name} for {args.tag}.')


def runtime_licenses(stage):
    # Retain each installed runtime dependency's original license/notices, including
    # native libraries mentioned in wheel licenses. Development-only packages excluded.
    excluded = {'pip', 'pytest', 'iniconfig', 'pluggy', 'colorama', 'pygments', 'colour-science', 'colour-demosaicing', 'cython'}
    components = []
    components.append({'name': 'Python', 'version': sys.version.split()[0], 'source': 'https://www.python.org/downloads/'})
    base = Path(sys.base_prefix)
    python_license = next((p for p in (base / 'LICENSE_PYTHON.txt', base / 'LICENSE.txt') if p.is_file()), None)
    if python_license:
        shutil.copy2(python_license, stage / 'licenses/PYTHON-LICENSE.txt')
    else:
        (stage / 'licenses/PYTHON-LICENSE.txt').write_bytes(fetch(
            f'https://raw.githubusercontent.com/python/cpython/v{sys.version.split()[0]}/LICENSE'))
    # A build using Conda Python also has independently licensed support DLLs.
    native = {'python', 'openssl', 'libffi', 'bzip2', 'liblzma', 'libexpat', 'expat',
              'libzlib', 'zlib', 'ucrt', 'vc14_runtime'}
    for record in (base / 'conda-meta').glob('*.json'):
        details = json.loads(record.read_text(encoding='utf-8'))
        if details['name'] in native:
            location = Path(details['link']['source']) / 'info/licenses'
            if not location.is_dir():
                raise FileNotFoundError('Missing native library licenses: ' + details['name'])
            shutil.copytree(location, stage / 'licenses/native' / details['name'])
            components.append({'name': details['name'], 'version': details['version'],
                               'license': details.get('license'), 'source': details.get('url', '')})
    for distribution in sorted(metadata.distributions(), key=lambda d: d.metadata['Name'].lower()):
        name = distribution.metadata['Name']
        if name.lower() in excluded:
            continue
        components.append({'name': name, 'version': distribution.version,
                           'source': f'https://pypi.org/project/{name}/{distribution.version}/'})
        for file in distribution.files or []:
            if '.dist-info/' in str(file) and any(word in str(file).lower() for word in ('license', 'copying', 'notice', 'authors')):
                destination = stage / 'licenses' / str(file)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(distribution.locate_file(file), destination)
    return components


def third_party_sources(sources):
    import rawpy
    libraw_version = '.'.join(map(str, rawpy.libraw_version))
    source_index = []
    # Include the actual LGPL source releases beside the binary download. rawpy's
    # source archive also carries the build scripts for its bundled LibRaw binding.
    with zipfile.ZipFile(sources, 'w', zipfile.ZIP_DEFLATED) as z:
        for package in ('sep', 'rawpy'):
            package_version = metadata.version(package)
            info = json.loads(fetch(f'https://pypi.org/pypi/{package}/{package_version}/json'))
            source = next(f for f in info['urls'] if f['packagetype'] == 'sdist')
            data = fetch(source['url'])
            if hashlib.sha256(data).hexdigest() != source['digests']['sha256']:
                raise ValueError('Source checksum mismatch: ' + package)
            z.writestr(source['filename'], data)
            source_index.append({'file': source['filename'], 'url': source['url'], 'sha256': hashlib.sha256(data).hexdigest()})
        url = f'https://www.libraw.org/data/LibRaw-{libraw_version}.tar.gz'
        data = fetch(url)
        z.writestr(f'LibRaw-{libraw_version}.tar.gz', data)
        source_index.append({'file': f'LibRaw-{libraw_version}.tar.gz', 'url': url, 'sha256': hashlib.sha256(data).hexdigest()})
        z.writestr('sources.json', json.dumps(source_index, indent=2))
    return source_index


if __name__ == '__main__':
    main()
