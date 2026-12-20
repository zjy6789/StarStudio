"""Build a portable stable or isolated Windows package. Never installs into PS."""
import argparse
import base64
from hashlib import sha256
from importlib.machinery import EXTENSION_SUFFIXES
import importlib.metadata as metadata
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from tools.build_release import (ROOT, BUILD, DIST, archive, compile_cs, freeze,
                                 runtime_licenses, third_party_sources)
from tools.candidate_entry import PANEL_ID, PANEL_NAME, PORT, panel_digest


def panel(dest, qa=None, *, stable=False):
    if stable and qa is not None:
        raise ValueError('正式版不能共用测试版身份。')
    dest.mkdir()
    tracked = subprocess.check_output(['git', 'ls-files', 'plugin'], cwd=ROOT, text=True).splitlines()
    for file in tracked:
        if Path(file).name != 'bridge.json':
            shutil.copy2(ROOT/file, dest/Path(file).name)
    manifest = dest/'manifest.json'
    spec = json.loads(manifest.read_text(encoding='utf8'))
    if stable:
        if spec['id'] != 'local.astro.starlayers' or spec['name'] != 'Star Studio':
            raise ValueError('正式版插件身份不匹配。')
        return spec['version']
    spec.update(id=f'local.astro.starstudioqa{qa}' if qa else PANEL_ID,
                name=f'Star Studio QA {qa}' if qa else PANEL_NAME)
    spec['entrypoints'][0].update(id=f'starStudioQA{qa}' if qa else 'starStudioCandidate', label={'default': spec['name']})
    manifest.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding='utf8')
    script = dest/'main.js'
    code = script.read_text(encoding='utf8')
    if "127.0.0.1:8765" not in code or "if(info.version!==version)" not in code:
        raise ValueError('检查试用版后台连接与版本校验。')
    code = code.replace('127.0.0.1:8765', f'127.0.0.1:{18766 if qa else PORT}')
    script.write_text(code, encoding='utf8')
    return spec['version']


def candidate_guide(version, qa=None):
    guide = (ROOT/'docs/CANDIDATE.md').read_text(encoding='utf8').replace('本包版本号', version)
    if qa:
        guide = guide.replace('Star Studio 试用版', f'Star Studio QA {qa}').replace('标准 RC', '独立 QA 版')
        guide = guide.replace('18765', '18766').replace(PANEL_ID, f'local.astro.starstudioqa{qa}')
    return guide


def licenses(stage, sources):
    import rawpy
    folder = stage/'licenses'
    components = runtime_licenses(stage)
    (folder/'components.json').write_text(json.dumps(components, indent=2), encoding='utf8')
    target = folder/'third-party-sources.zip'
    if not sources:
        third_party_sources(target)
        return
    with zipfile.ZipFile(sources) as z:
        expected = {k+'-'+metadata.version(k)+'.tar.gz' for k in ('rawpy', 'sep')}
        expected.add('LibRaw-'+'.'.join(map(str, rawpy.libraw_version))+'.tar.gz')
        rows = json.loads(z.read('sources.json'))
        if {item['file'] for item in rows} != expected or any(
                sha256(z.read(r['file'])).hexdigest() != r['sha256'] for r in rows):
            raise ValueError('第三方源码不匹配。')
    shutil.copy2(sources, target)


def optimized_sep(stage):
    """Compile in a separate process. The venv and reusable frozen tree stay pristine."""
    folder = stage/'licenses'
    script = folder/'build_sep.py'
    shutil.copy2(ROOT/'tools/build_sep.py', script)
    internal = stage/'runtime/_internal'
    module = internal/('sep'+EXTENSION_SUFFIXES[0])
    record = internal/'sep-1.4.1.dist-info/RECORD'
    rows = record.read_text(encoding='utf8').splitlines()
    row, = (i for i, line in enumerate(rows) if line.startswith(module.name+','))
    with tempfile.TemporaryDirectory(prefix='sep-build-', dir=stage.parent) as work:
        dest = Path(work)/'source'
        subprocess.run([sys.executable, str(script), str(folder/'third-party-sources.zip'), str(dest)], check=True)
        shutil.copy2(dest/module.name, module)
    digest = sha256(module.read_bytes())
    encoded = base64.urlsafe_b64encode(digest.digest()).decode('ascii').rstrip('=')
    rows[row] = f'{module.name},sha256={encoded},{module.stat().st_size}'
    record.write_text('\n'.join(rows)+'\n', encoding='utf8')
    index = folder/'components.json'
    components = json.loads(index.read_bytes())
    sep, = (component for component in components if component['name'].lower() == 'sep')
    sep.update(modified='Star Studio Windows allocation, 2026-12-20', build='build_sep.py', sha256=digest.hexdigest())
    index.write_text(json.dumps(components, indent=2), encoding='utf8')


def build_runtime(build, plugin, reuse, qa=None, *, stable=False):
    entry = build/'candidate_entry.py'
    template = (ROOT/'tools/candidate_entry.py').read_text(encoding='utf8')
    stamp = "EXPECTED_PANEL = ''"
    if template.count(stamp) != 1:
        raise ValueError('请核对试用后台的面板检查。')
    source = template.replace(stamp, "EXPECTED_PANEL = '"+panel_digest(plugin)+"'")
    if stable:
        if qa is not None or source.count('STABLE = False') != 1:
            raise ValueError('请核对正式版身份。')
        source = source.replace('STABLE = False', 'STABLE = True')
    if qa:
        if source.count('QA_NUMBER = None') != 1:
            raise ValueError('请核对独立验收版身份。')
        source = source.replace('QA_NUMBER = None', f'QA_NUMBER = {int(qa)}')
    digest = sha256(source.encode('utf8'))
    for path in [ROOT/'tools/start_bridge.py', ROOT/'tools/build_release.py', *sorted((ROOT/'backend').rglob('*.py'))]:
        digest.update(path.read_bytes())
    key = build/'runtime-source.sha256'
    if reuse:
        if not key.is_file() or key.read_text(encoding='ascii') != digest.hexdigest():
            raise ValueError('面板或后台已变动，请去掉 --skip-freeze 后完整打包。')
        return
    key.unlink(missing_ok=True)
    entry.write_text(source, encoding='utf8')
    freeze(build, entry.resolve(), console=True)
    key.write_text(digest.hexdigest(), encoding='ascii')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    channel = p.add_mutually_exclusive_group(required=True)
    channel.add_argument('--number', type=int)
    channel.add_argument('--stable', action='store_true', help='Build the daily Star Studio panel on port 8765')
    p.add_argument('--qa', action='store_true', help='Build a uniquely named QA panel on port 18766')
    p.add_argument('--skip-freeze', action='store_true')
    p.add_argument('--optimized-sep', action='store_true', help='Build SEP with bounded allocation growth (MSVC and Cython)')
    p.add_argument('--sources', type=Path, help='Reuse a matching third-party source archive')
    args = p.parse_args()
    if sys.platform != 'win32' or sys.prefix == sys.base_prefix:
        p.error('请在项目独立 Windows 环境中打包。')
    if (args.stable and args.qa) or (args.number is not None and args.number < 1):
        p.error('正式版、候选版和 QA 版须分开构建，候选序号须为正数。')
    qa = args.number if args.qa else None
    build = BUILD/('stable' if args.stable else 'candidate-qa' if qa else 'candidate')
    build.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as temp:
        stage = Path(temp)
        version = panel(stage/'plugin', qa, stable=args.stable)
        label = '' if args.stable else f'-{"QA" if qa else "RC"}{args.number}'
        name = f'StarStudio-{version}{label}-Windows-x64'
        dest = DIST/name
        packed = DIST/(name+'.zip')
        if dest.exists() or packed.exists():
            raise FileExistsError('同名版本已经存在，请先核对输出目录。')
        build_runtime(build, stage/'plugin', args.skip_freeze, qa, stable=args.stable)
        for folder in ('tools', 'artifacts', 'licenses', 'backend'):
            (stage/folder).mkdir()
        for file in ('LICENSE', 'THIRD_PARTY.md', 'backend/star_processing.py',
                     'backend/star_catalog.py', 'backend/star_parameters.py',
                     'backend/sky_signal.py', 'backend/sky_detail.py', 'backend/cli_detail.py'):
            shutil.copy2(ROOT/file, stage/file)
        shutil.copytree(ROOT/'vendor', stage/'vendor')
        shutil.copytree(build/'frozen/StarStudioBridge', stage/'runtime')
        compile_cs('BridgeLauncher.cs', stage/'tools/StarStudioLauncher.exe')
        licenses(stage, args.sources)
        if args.optimized_sep:
            optimized_sep(stage)
        if args.stable:
            shutil.copy2(ROOT/'docs/WINDOWS.md', stage/'使用说明.md')
        else:
            (stage/'使用说明.md').write_text(candidate_guide(version, qa), encoding='utf8')
        for guide in ('AGENT_GUIDE.md', 'CLI_REFERENCE.md', 'WORKFLOW_SCHEMA.md'):
            shutil.copy2(ROOT/'docs'/guide, stage/guide)
        (stage/'examples/workflows').mkdir(parents=True)
        shutil.copy2(ROOT/'examples/workflows/sky-stars.json', stage/'examples/workflows')
        cli = '@echo off\nchcp 65001 >nul\n"%~dp0runtime\\StarStudioBridge.exe" '
        (stage/'starstudio.cmd').write_text(
            '@echo off\nchcp 65001 >nul\nif "%~1"=="" (\n"%~dp0runtime\\StarStudioBridge.exe" --help\n) else (\n'
            '"%~dp0runtime\\StarStudioBridge.exe" %*\n)\nexit /b %errorlevel%\n', encoding='ascii')
        (stage/'准备面板.cmd').write_text(cli+'--prepare\npause\n', encoding='ascii')
        installer = '安装面板.cmd' if args.stable else '安装试用面板.cmd'
        (stage/installer).write_text(
            cli+'--setup-panel\nset "rc=%errorlevel%"\npause\nexit /b %rc%\n', encoding='ascii')
        head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        (stage/'BUILD.txt').write_text(name+'\n'+head+'\n', encoding='ascii')
        archive(stage, stage.parent/(stage.name+'.zip'))
        (stage.parent/(stage.name+'.zip')).rename(packed)
        stage.rename(dest)
    digest = sha256()
    with packed.open('rb') as f:
        for block in iter(lambda: f.read(1024*1024), b''):
            digest.update(block)
    (DIST/(name+'.sha256')).write_text(digest.hexdigest()+'  '+packed.name+'\n', encoding='ascii')
    print(packed)


if __name__ == '__main__':
    main()
