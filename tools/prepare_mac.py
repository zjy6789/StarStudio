"""Build a private CCX and local bridge launcher. This never installs into Adobe."""
import json
from pathlib import Path
import platform
import plistlib
import secrets
import shlex
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PORT = 18767
NAME = 'Star Studio Mac Preview'
APP_ID = 'local.astro.starstudiomacpreview'


def prepare(root, python):
    plugin = root/'plugin'
    output = root/'dist/macos'
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    spec = json.loads((plugin/'manifest.json').read_bytes())
    spec.update(id=APP_ID, name=NAME)
    spec['entrypoints'][0].update(id='starStudioMac', label={'default': NAME})
    spec['requiredPermissions']['launchProcess']['extensions'] = ['.app']
    launcher = output/'StarStudioBridge.app'
    config_path = output/'bridge.json'
    url = f'http://127.0.0.1:{PORT}'
    token = secrets.token_hex(32)
    if config_path.exists():
        saved = json.loads(config_path.read_bytes())
        if saved.get('url') != url or not saved.get('token'):
            raise ValueError('已有配置不匹配，请使用新解压的目录。')
        token = saved['token']
    config = json.dumps(dict(url=url, token=token, launcher=str(launcher), starnet=''),
                        ensure_ascii=False).encode('utf8')
    contents = launcher/'Contents'
    binary = contents/'MacOS/StarStudioBridge'
    binary.parent.mkdir(parents=True, exist_ok=True)
    arch = platform.machine()
    (contents/'Info.plist').write_bytes(plistlib.dumps({
        'CFBundleIdentifier': APP_ID+'.bridge', 'CFBundleName': 'StarStudioBridge',
        'CFBundleExecutable': binary.name, 'CFBundlePackageType': 'APPL',
        'CFBundleVersion': spec['version'], 'CFBundleShortVersionString': spec['version'],
        'LSBackgroundOnly': True, 'LSArchitecturePriority': [arch],
    }))
    # Keep the venv interpreter path. Resolving the symlink would bypass the venv.
    # LaunchServices may start a script bundle under Rosetta even though pip
    # installed arm64 wheels. Match the interpreter that prepared this venv.
    runtime = ['/usr/bin/arch', '-'+arch, str(python), '-E', '-s', '-B']
    command = shlex.join([*runtime, '-m', 'backend.server',
                          '--port', str(PORT), '--config', str(config_path)])
    log = shlex.quote(str(output/'bridge.log'))
    binary.write_text(f'#!/bin/sh\nset -eu\numask 077\ncd {shlex.quote(str(root))}\n'
                      f'exec {command} >>{log} 2>&1\n', encoding='utf8', newline='\n')
    binary.chmod(0o700)
    cli = output/'starstudio'
    cli.write_text('#!/bin/sh\nexec '+shlex.join([*runtime,
                   str(root/'tools/starstudio.py')])+' "$@"\n', encoding='utf8', newline='\n')
    cli.chmod(0o700)
    ccx = output/'StarStudio-Mac.ccx'
    with tempfile.TemporaryDirectory(dir=output) as work:
        temp = Path(work)
        (temp/'bridge.json').write_bytes(config)
        with zipfile.ZipFile(temp/ccx.name, 'x', zipfile.ZIP_DEFLATED) as panel:
            for entry in sorted(plugin.iterdir()):
                if entry.suffix not in ('.js', '.png', '.html', '.css') and entry.name != 'star-parameters.json':
                    continue
                if not entry.is_file() or entry.is_symlink() or entry.name.startswith('.'):
                    continue
                data = entry.read_bytes()
                if entry.name == 'main.js':
                    if b'127.0.0.1:8765' not in data or b"{types:['exe']}" not in data:
                        raise ValueError('面板启动或引擎选择方式已改变，请检查适配。')
                    data = data.replace(b'127.0.0.1:8765', f'127.0.0.1:{PORT}'.encode())
                    data = data.replace(b"{types:['exe']}", b'{}')
                    data = data.replace(b'artifacts/bridge-background.log', b'dist/macos/bridge.log')
                elif entry.name == 'index.html':
                    data = data.replace('选择 starnet2.exe 或 CPU 版 starnet++.exe'.encode(), b'/usr/local/bin/starnet2')
                panel.writestr(entry.name, data)
            panel.writestr('manifest.json', json.dumps(spec, ensure_ascii=False))
            panel.writestr('bridge.json', config)
        for target in (config_path, ccx):
            path = temp/target.name
            path.chmod(0o600)
            path.replace(target)
    return ccx


if __name__ == '__main__':
    if sys.platform != 'darwin' or sys.prefix == sys.base_prefix or sys.version_info[:2] != (3, 12):
        raise SystemExit('请在 Mac 上使用 Python 3.12 独立环境运行。')
    print('已准备本机面板，尚未安装。', prepare(ROOT, Path(sys.executable)))
