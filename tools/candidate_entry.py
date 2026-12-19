"""Isolated Windows candidate. Never installs or configures the daily panel."""
import json
import secrets
import sys
import zipfile

from backend.paths import ROOT

PANEL_ID = 'local.astro.starstudiocandidate'
PORT = 18765
URL = f'http://127.0.0.1:{PORT}'
CCX = 'StarStudio-Candidate.ccx'


def panel_version(root):
    manifest = json.loads((root/'plugin/manifest.json').read_text(encoding='utf8'))
    if manifest['id'] != PANEL_ID:
        raise ValueError('候选包身份不符，已停止。')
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
    print(f'已生成 Star Studio 试用版 {version}，尚未安装。')
    print(root/CCX)


def main():
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(encoding='utf8')
    panel_version(ROOT)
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
        start(mutex_name='Local\\StarStudioCandidateBridge')


if __name__ == '__main__':
    sys.exit(main())
