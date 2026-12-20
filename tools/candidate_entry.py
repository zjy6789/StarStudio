"""Windows panel entry point. Channel and expected panel are fixed at build time."""
from hashlib import sha256
import json
import secrets
import sys
import zipfile

from backend.paths import ROOT

QA_NUMBER = None  # Only set by an explicit, isolated QA build.
STABLE = False  # Only enabled by the stable Windows build.
PANEL_ID = f'local.astro.starstudioqa{QA_NUMBER}' if QA_NUMBER else 'local.astro.starstudiocandidate'
PANEL_NAME = f'Star Studio QA {QA_NUMBER}' if QA_NUMBER else 'Star Studio 试用版'
MUTEX = 'Local\\StarStudioQABridge' if QA_NUMBER else 'Local\\StarStudioCandidateBridge'
PORT = 18766 if QA_NUMBER else 18765
URL = f'http://127.0.0.1:{PORT}'
CCX = 'StarStudio-Candidate.ccx'
if STABLE:
    PANEL_ID, PANEL_NAME = 'local.astro.starlayers', 'Star Studio'
    MUTEX, PORT = 'Local\\AstroStarLayersBridge', 8765
    URL, CCX = f'http://127.0.0.1:{PORT}', 'StarStudio.ccx'
INSTALLER = '安装面板.cmd' if STABLE else '安装试用面板.cmd'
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
        raise ValueError('面板身份不符，已停止。')
    if EXPECTED_PANEL and panel_digest(root/'plugin') != EXPECTED_PANEL:
        raise ValueError('面板与处理组件不匹配或文件已变动。请把同一个 ZIP 完整解压到新文件夹。')
    return manifest['version']


def prepare(root, *, quiet=False):
    version = panel_version(root)
    plugin = root/'plugin'
    path = plugin/'bridge.json'
    launcher = root/'tools/StarStudioLauncher.exe'
    if not launcher.is_file() or not (root/'runtime/StarStudioBridge.exe').is_file():
        raise ValueError('请先完整解压安装包。')
    config = dict(url=URL, token=secrets.token_hex(32), launcher=str(launcher), starnet='')
    if path.exists():
        previous = json.loads(path.read_text(encoding='utf8'))
        if previous.get('url') != URL or not previous.get('token'):
            raise ValueError('目录内配置与当前版本不匹配，已停止。')
        config['token'] = previous['token']
    with zipfile.ZipFile(root/(CCX+'.tmp'), 'w', zipfile.ZIP_DEFLATED) as z:
        for item in sorted(plugin.iterdir()):
            if item.is_file() and item.name != path.name:
                z.write(item, item.name)
        z.writestr(path.name, json.dumps(config, ensure_ascii=False))
    path.write_text(json.dumps(config, ensure_ascii=False), encoding='utf8')
    (root/(CCX+'.tmp')).replace(root/CCX)
    if quiet:
        return
    print(f'已生成 {PANEL_NAME} {version}，尚未安装。')
    print(root/CCX)
    print(f'双击 CCX 安装。如提示没有兼容的应用程序，可运行「{INSTALLER}」。')


def setup_panel(root):
    """Interactive upgrade of this build's panel. Never remove an existing installation."""
    import subprocess
    from backend.cli import photoshop_doctor, upia_path

    version = panel_version(root)
    if not sys.stdin or not sys.stdin.isatty():
        print('仅支持本人在终端确认安装。未安装。')
        return 2
    info = photoshop_doctor(root)
    agent = upia_path()
    print(f'{PANEL_NAME} {version} · {root}')
    if info['panelMatch'] != 'same':
        if not agent or info['hostCheck'] != 'meetsMinimum':
            print(f'未能通过 Adobe UPIA 确认 Photoshop {info["minVersion"]} 或更高版本。'
                  f'（{info["hostCheck"]}）未安装。请查看使用说明.md 的「面板安装排查」。')
            return 4
        if info['panelMatch'] == 'different':
            print('已检测到同版面板，但安装文件或目录不同。未更新，请核对原目录和面板版本。')
            return 4
        print(f'将使用 Adobe UPIA 安装未签名的「{PANEL_NAME}」面板并更新同一入口的旧版本。请保留此目录。')
        if STABLE:
            print('此操作会升级旧日用版 Star Studio，试用版保持独立。建议先保存工程并关闭 Photoshop。')
        else:
            print('不会卸载日用版或关闭 Photoshop。若 PS 正在运行，安装后可能需要自行保存并重启。')
        if input('确认安装请输入 Y，直接回车取消。 ').strip().upper() != 'Y':
            print('已取消，未安装。')
            return 2
        prepare(root, quiet=True)
        result = subprocess.run([str(agent), '/install', str(root/CCX)], capture_output=True)
        code = result.returncode
        if code:
            code = code-2**32 if code >= 2**31 else code
            print(f'Adobe UPIA 返回 {code}。请查看使用说明.md 的「面板安装排查」。')
            if code == -456:
                print('请先自行保存工作并正常退出相关 Adobe 应用后重试。')
            return 4
        if photoshop_doctor(root)['panelMatch'] != 'same':
            print('Adobe 已返回，但未能确认面板与当前目录一致。请勿重复安装，先查看使用说明.md。')
            return 4
    print(f'面板文件与本目录一致。请在增效工具中打开「{PANEL_NAME}」，确认顶栏显示「面板与后台 {version}」。')
    return 0


def main():
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(encoding='utf8')
    try:
        panel_version(ROOT)
    except (ValueError, KeyError, OSError) as error:
        message = str(error) if type(error) == ValueError else '面板文件缺失或不可读，请重新完整解压。'
        if '--json' in sys.argv:
            print(json.dumps(dict(ok=False, outputs=[], error=dict(code='DEPENDENCY',message=message,retryable=False),
                                  nextActions=['unpack']), ensure_ascii=False))
        else:
            print(message, file=sys.stderr)
        return 4
    if sys.argv[1:] == ['--prepare']:
        prepare(ROOT)
    elif sys.argv[1:] == ['--setup-panel']:
        try:
            return setup_panel(ROOT)
        except (EOFError, KeyboardInterrupt):
            print('已中断。若 Adobe 已启动安装，请先核对安装状态。')
            return 2
        except (ValueError, OSError) as error:
            print(f'无法准备或安装面板。{error}')
            return 4
    elif sys.argv[1:]:
        from backend.cli import main as cli
        return cli()
    else:
        config = json.loads((ROOT/'plugin/bridge.json').read_text(encoding='utf8'))
        if config.get('url') != URL or not config.get('token'):
            raise ValueError('请在当前版本目录内重新准备面板。')
        from tools.start_bridge import main as start
        sys.argv += ['--port', str(PORT)]
        start(mutex_name=MUTEX)


if __name__ == '__main__':
    from multiprocessing import freeze_support
    freeze_support()
    sys.exit(main())
