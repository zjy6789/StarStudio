"""Create a deterministic source-only Mac ZIP from committed content, never local credentials."""
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import tarfile
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
ITEMS = ('backend', 'vendor', 'plugin', 'tools/prepare_mac.py', 'tools/starstudio.py',
         'docs/MACOS.md', 'docs/CLI_REFERENCE.md', 'docs/WORKFLOW_SCHEMA.md',
         'examples/workflows/sky-stars.json', 'setup-macos.sh', 'requirements.txt',
         'LICENSE', 'THIRD_PARTY.md')


def main():
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    data = subprocess.check_output(['git', 'archive', '--format=tar', head, '--', *ITEMS], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(data)) as tree:
        version = json.load(tree.extractfile('plugin/manifest.json'))['version']
        name = f'StarStudio-{version}-macOS-source-preview.1'
        dest = ROOT/'dist'/(name+'.zip')
        dest.parent.mkdir(exist_ok=True)
        with ZipFile(dest, 'w') as z:
            def put(key, contents):
                info = ZipInfo(name+'/'+key)
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                z.writestr(info, contents)
            for item in tree:
                if item.isdir():
                    continue
                if not item.isfile() or item.name.endswith(('bridge.json', 'local.json', '.ccx', '.pyc')):
                    raise ValueError('Unexpected package entry: '+item.name)
                put(item.name, tree.extractfile(item).read())
            put('README.md', tree.extractfile('docs/MACOS.md').read())
            put('BUILD.txt', (name+'\n'+head+'\n').encode())
    print(sha256(dest.read_bytes()).hexdigest()+'  '+dest.name)


if __name__ == '__main__':
    main()
