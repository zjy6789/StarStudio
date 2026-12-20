"""Run on an isolated macOS CI runner with a freshly unpacked source release."""
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
import time
from zipfile import ZipFile

import numpy as np
from PIL import ImageCms
import tifffile


def cli(*arguments, code=0):
    p = subprocess.run([binary, *arguments, '--json'], cwd=root.parent, capture_output=True,
                       text=True, timeout=90)
    assert p.returncode == code, (p.returncode, p.stdout[-500:], p.stderr[-500:])
    result = json.loads(p.stdout)
    assert result['ok'] == (code == 0)
    return result


root = Path(sys.argv[1]).resolve()
folder = root/'dist/macos'
binary = folder/'starstudio'
assert sys.platform == 'darwin'
assert cli('doctor')['isolated']
version = cli('info')['coreVersion']
with ZipFile(folder/'StarStudio-Mac.ccx') as z:
    assert z.testzip() is None
    assert json.loads(z.read('manifest.json'))['version'] == version
    assert z.read('bridge.json') == (folder/'bridge.json').read_bytes()
    config = json.loads(z.read('bridge.json'))
    subprocess.run(['node', '--check'], input=z.read('main.js'), check=True)
print('Local CCX, JS and matching isolated CLI verified.', flush=True)
source = root/'示例 星点.tif'
y, x = np.mgrid[:320, :512]
pixels = np.zeros((320, 512, 3), np.float32)
for a, b, rgb in [(180, 100, (.9, .6, .3)), (362, 270, (.3, .7, .98)), (300, 130, (.5, .45, .4))]:
    pixels += np.exp(-((y-b)**2+(x-a)**2)/12)[..., None] * rgb
pixels = np.rint(pixels*65535).astype(np.uint16)
icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
tifffile.imwrite(source, pixels, photometric='rgb', metadata=None, iccprofile=icc)
original = sha256(source.read_bytes()).digest()
target = root/'星点 调整'
args = ['process', source, '--encoding', 'black', '--strength', '0.35', '--glow', '1', '--glow-color', '1',
        '--selection', '0.78', '--split-glow', '--output', target]
cli(*args, '--dry-run')
assert not target.exists()
cli(*args)
for name in ('stars.tif', 'glow.tif'):
    with tifffile.TiffFile(target/name) as t:
        page = t.pages[0]
        assert page.tags[34675].value == icc
        result = page.asarray()
        assert result.dtype == np.uint16 and result.shape == pixels.shape and result.max() > 0
before = sha256((target/'stars.tif').read_bytes()).digest()
cli(*args, code=5)
assert sha256((target/'stars.tif').read_bytes()).digest() == before
clouds = root/'银河 候选'
cli('enhance', source, '--mode', 'milkyway', '--layers', '--output', clouds)
assert all((clouds/name).is_file() for name in ['enhanced.tif', 'structure.tif', 'texture.tif'])
assert sha256(source.read_bytes()).digest() == original
print('RGB16, ICC, star/glow, galaxy layers, Unicode and no-overwrite verified.', flush=True)

# Launch exactly the local .app named in the private UXP connection file.
app = Path(config['launcher'])
subprocess.run(['plutil', '-lint', app/'Contents/Info.plist'], check=True)
subprocess.run(['/usr/bin/open', '-g', app], check=True, timeout=15)
def health(token):
    conn = HTTPConnection('127.0.0.1', 18767, timeout=1)
    try:
        conn.request('GET', '/health', headers={'X-Star-Token': token})
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


for _ in range(60):
    try:
        status, data = health(config['token'])
        assert status == 200 and data['version'] == version and data['ok']
        break
    except OSError:
        time.sleep(.25)
else:
    log = folder/'bridge.log'
    raise AssertionError(log.read_text()[-480:] if log.is_file() else 'LaunchServices did not start the app')
assert health('invalid')[0] == 403
print('macOS open, private local health check, version and rejection of invalid tokens verified.')
