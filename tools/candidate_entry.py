"""Isolated Windows candidate. Never installs or configures the daily panel."""
from hashlib import sha256
import json
import secrets
import sys
import zipfile

from backend.paths import ROOT

QA_NUMBER = None  # Only set by an explicit, isolated QA build.
PANEL_ID = f'local.astro.starstudioqa{QA_NUMBER}' if QA_NUMBER else 'local.astro.starstudiocandidate'
PANEL_NAME = f'Star Studio QA {QA_NUMBER}' if QA_NUMBER else 'Star Studio 试用版'
MUTEX = 'Local\\StarStudioQABridge' if QA_NUMBER else 'Local\\StarStudioCandidateBridge'
PORT = 18766 if QA_NUMBER else 18765
URL = f'http://127.0.0.1:{PORT}'
CCX = 'StarStudio-Candidate.ccx'
EXPECTED_PANEL = ''  # Set in the frozen entry point during packaging.


def panel_digest(plugin):
    digest = sha256()
    for path in sorted(plugin.iterdir()):
        if path.name != 'bridge.json' and path.is_file():
            digest.update(path.name.encode('utf8')+b'\0'+sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def panel_version(root):
    manifest = json.loads((root/'plugin/manifest.json').read_text(encoding='utf8'))
    if manifest['id'] != PANEL_ID:
        raise ValueError('候选包身份不符，已停止。')
    if EXPECTED_PANEL and panel_digest(root/'plugin') != EXPECTED_PANEL:
        raise ValueError('试用面板与处理组件不匹配或文件已变动。请把同一个 ZIP 完整解压到新文件夹。')
    return manifest['version']


def prepare(root):
    version = panel_version(root)
    plugin = root/'plugin'
    path = plugin/'bridge.json'
    launcher = root/'tools/StarStudioLauncher.exe'
    if not launcher.is_file() or not (root/'runtime/StarStudioBridge.exe').is_file():
        raise ValueError('请先解压完整候选包。')
    config = dict(url=URL, token=secrets.token_hex(32), launcher=str(launcher), starnet='')
    if path.exists():
        previous = json.loads(path.read_text(encoding='utf8'))
        if previous.get('url') != URL or not previous.get('token'):
            raise ValueError('目录内配置不属于试用版，已停止。')
        config['token'] = previous['token']
    with zipfile.ZipFile(root/(CCX+'.tmp'), 'w', zipfile.ZIP_DEFLATED) as z:
        for item in sorted(plugin.iterdir()):
            if item.is_file() and item.name != path.name:
                z.write(item, item.name)
        z.writestr(path.name, json.dumps(config, ensure_ascii=False))
    path.write_text(json.dumps(config, ensure_ascii=False), encoding='utf8')
    (root/(CCX+'.tmp')).replace(root/CCX)
    print(f'已生成 {PANEL_NAME} {version}，尚未安装。')
    print(root/CCX)
    print('双击 CCX 安装。若 Adobe 提示没有兼容的应用程序，请查看使用说明.md 的「面板安装排查」。')


def main():
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(encoding='utf8')
    try:
        panel_version(ROOT)
    except (ValueError, KeyError, OSError) as error:
        message = str(error) if type(error) == ValueError else '试用面板文件缺失或不可读，请重新完整解压。'
        if '--json' in sys.argv:
            print(json.dumps(dict(ok=False, outputs=[], error=dict(code='DEPENDENCY',message=message,retryable=False),
                                  nextActions=['unpack']), ensure_ascii=False))
        else:
            print(message, file=sys.stderr)
        return 4
    if sys.argv[1:] == ['--prepare']:
        prepare(ROOT)
    elif sys.argv[1:]:
        from backend.cli import main as cli
        return cli()
    else:
        config = json.loads((ROOT/'plugin/bridge.json').read_text(encoding='utf8'))
        if config.get('url') != URL or not config.get('token'):
            raise ValueError('请在独立目录内重新准备试用版。')
        from tools.start_bridge import main as start
        sys.argv += ['--port', str(PORT)]
        start(mutex_name=MUTEX)


if __name__ == '__main__':
    from multiprocessing import freeze_support
    freeze_support()
    sys.exit(main())
