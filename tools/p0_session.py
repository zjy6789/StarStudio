"""Serve a temporary UDT source copy. Never installs, loads or starts Photoshop."""
import argparse
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import shutil
import tempfile
import threading
import time

from tools.p0_flow import FlowHandler, FlowStore

ROOT = Path(__file__).resolve().parents[1]


class PanelHandler(FlowHandler):
    timeout = 15


def panel(folder, port, token):
    """Generate only in a new folder. Never read a local plugin/bridge.json."""
    if not 1024 <= port <= 65535 or port == 8765:
        raise ValueError('Choose a separate development port')
    source = ROOT/'plugin'
    url = f'http://127.0.0.1:{port}'
    manifest = json.loads((source/'manifest.json').read_text(encoding='utf8'))
    entry, = manifest['entrypoints']
    manifest.update(id='local.astro.starstudiop0.run'+secrets.token_hex(6), name='Star Studio P0',
                    requiredPermissions=dict(network=dict(domains=[url]), localFileSystem='request'))
    entry.update(id='starStudioP0', label=dict(default='Star Studio P0'))
    folder.mkdir()
    for path in [*source.glob('*.js'), *source.glob('icon*.png'), source/'style.css', source/'star-parameters.json']:
        if path.name not in ('main.js', 'star-processing.js', 'host.js'):
            shutil.copyfile(path, folder/path.name)
    host = (source/'host.js').read_text(encoding='utf8')
    for method in ('imaging.getPixels', 'imaging.putPixels', 'core.redrawDocument', 'core.executeAsModal'):
        if method+'(' not in host:
            raise ValueError('Check the native timing hooks before using this source')
        host = host.replace(method+'(', 'measured.'+method.split('.')[1]+'(')
    (folder/'host.js').write_text(host+"\nconst measured=require('./p0_probe.js').nativeCalls(core,imaging);\n",
                                  encoding='utf8')
    controller = (source/'star-processing.js').read_text(encoding='utf8')
    hook = ".addEventListener('input',()=>{$(id).value=$(id+'_range').value;parameterChanged();});"
    release = ".addEventListener('pointerup',released);"
    if controller.count(hook) != 1 or controller.count(release) != 1:
        raise ValueError('Check the range input handler before timing')
    controller = controller.replace(hook, ".addEventListener('input',()=>{const event=probe.input(id);"
                                    "$(id).value=$(id+'_range').value;parameterChanged();probe.handled(event);});")
    controller = controller.replace(release, ".addEventListener('pointerup',()=>{probe.release(id);released();});")
    (folder/'star-processing.js').write_text("const probe=require('./p0_probe.js');\n"+controller, encoding='utf8')
    shutil.copyfile(ROOT/'tools/p0_probe.js', folder/'p0_probe.js')
    for filename, data in [('manifest.json', manifest), ('bridge.json', dict(url=url, token=token))]:
        (folder/filename).write_text(json.dumps(data), encoding='utf8')

    # Retain the real pickers, panel timers, controller and host. Fail closed
    # if a future bootstrap change makes the isolated entry point ambiguous.
    main = (source/'main.js').read_text(encoding='utf8')
    begin = main.index('async function ensureService()')
    end = main.index('function showPage(page)', begin)
    startup = main.index('run(async()=>{\n  const userPath=await restoreModelSettings()', end)
    main = main[:begin]+'async function ensureService() { await connectService(); }\n'+main[end:startup]
    main = main.replace('return host.documentInfo(doc);',
                        "if(!doc.title.startsWith('StarStudio-P0-')) throw Error('请使用 StarStudio-P0- 测试副本。');\n"
                        '  return host.documentInfo(doc);')
    main = main.replace('127.0.0.1:8765', f'127.0.0.1:{port}').replace(
        'processUI=require(', "const probe=require('./p0_probe.js');\napi=probe.watch(host,api);\nprocessUI=require(")
    if ('shell.openPath' in main or 'config.launcher' in main or main.count('probe.watch(') != 1
            or main.count("doc.title.startsWith('StarStudio-P0-')") != 1
            or main.count("config.url !== '"+url+"'") != 1):
        raise ValueError('Check the development entry point before using this source')
    main += "probe.bind();\nshowPage('process');\nrun(async()=>{});\n"
    (folder/'main.js').write_text(main, encoding='utf8')
    index = (source/'index.html').read_text(encoding='utf8')
    toolbar = ('<div class="row"><label>仅测试副本 · P0</label>'
               '<button id="p0Start">开始计时</button><button id="p0Save">导出计时</button></div>')
    (folder/'index.html').write_text(index.replace('</header>', '</header>'+toolbar), encoding='utf8')
    with (folder/'style.css').open('a', encoding='utf8') as css:
        css.write('\n.tabs,#startOptions,#startSettings,#useLastSeparation,#viewStarless {display:none;}\n')
    return folder/'manifest.json'


@contextmanager
def session(root):
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix='p0-') as tmp, \
            ThreadingHTTPServer(('127.0.0.1', 0), PanelHandler) as server:
        server.daemon_threads = False
        server.token = secrets.token_hex(32)
        manifest = panel(Path(tmp)/'panel', server.server_port, server.token)
        store = server.store = FlowStore(Path(tmp)/'pixels')
        store.full_bands = False
        store.requests = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield manifest
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
            for job in store.jobs.values():
                job['cancel'] = True
            while any(job['state'] in ('running', 'queued') for job in store.jobs.values()):
                time.sleep(.05)
            store.release_images()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serve', action='store_true', required=True, help='Serve until Enter. No host automation.')
    parser.parse_args()
    with session(ROOT/'artifacts') as path:
        print('Development source only. Use disposable RGB16 copies. No installation or automatic loading.')
        print(path)
        input('Unload the temporary panel in UDT, then press Enter to close this session. ')
