"""Build a portable, side-by-side candidate. Does not contact or install into PS."""
import argparse
from hashlib import sha256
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
from tools.candidate_entry import PANEL_ID, PORT


def panel(dest):
    dest.mkdir()
    tracked = subprocess.check_output(['git', 'ls-files', 'plugin'], cwd=ROOT, text=True).splitlines()
    for file in tracked:
        if Path(file).name != 'bridge.json':
            shutil.copy2(ROOT/file, dest/Path(file).name)
    manifest = dest/'manifest.json'
    spec = json.loads(manifest.read_text(encoding='utf8'))
    spec.update(id=PANEL_ID, name='Star Studio 试用版')
    spec['entrypoints'][0].update(id='starStudioCandidate', label={'default': spec['name']})
    manifest.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding='utf8')
    script = dest/'main.js'
    code = script.read_text(encoding='utf8')
    if "127.0.0.1:8765" not in code or code.count("const info=await api('/health');") != 1:
        raise ValueError('检查试用版后台连接与版本校验。')
    code = code.replace('127.0.0.1:8765', f'127.0.0.1:{PORT}')
    code = code.replace("const info=await api('/health');",
                        "const info=await api('/health');\n  if(info.version!=='"+spec['version']+
                        "') throw new Error('试用面板与后台版本不符。');")
    script.write_text(code, encoding='utf8')
    return spec['version']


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


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--number', type=int, required=True)
    p.add_argument('--skip-freeze', action='store_true')
    p.add_argument('--sources', type=Path, help='Reuse a matching third-party source archive')
    args = p.parse_args()
    if sys.platform != 'win32' or sys.prefix == sys.base_prefix or args.number < 1:
        p.error('请在项目独立 Windows 环境指定正数候选序号。')
    build = BUILD/'candidate'
    build.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(exist_ok=True)
    if not args.skip_freeze:
        freeze(build, 'candidate_entry.py', console=True)
    with tempfile.TemporaryDirectory(dir=build) as temp:
        stage = Path(temp)
        version = panel(stage/'plugin')
        name = f'StarStudio-{version}-RC{args.number}-Windows-x64'
        dest = DIST/name
        packed = DIST/(name+'.zip')
        if dest.exists() or packed.exists():
            raise FileExistsError('请使用新的候选序号。')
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
        shutil.copy2(ROOT/'docs/CANDIDATE.md', stage/'使用说明.md')
        for guide in ('AGENT_GUIDE.md', 'CLI_REFERENCE.md', 'WORKFLOW_SCHEMA.md'):
            shutil.copy2(ROOT/'docs'/guide, stage/guide)
        (stage/'examples/workflows').mkdir(parents=True)
        shutil.copy2(ROOT/'examples/workflows/sky-stars.json', stage/'examples/workflows')
        cli = '@echo off\nchcp 65001 >nul\n"%~dp0runtime\\StarStudioBridge.exe" '
        (stage/'starstudio.cmd').write_text(
            '@echo off\nchcp 65001 >nul\nif "%~1"=="" (\n"%~dp0runtime\\StarStudioBridge.exe" --help\n) else (\n'
            '"%~dp0runtime\\StarStudioBridge.exe" %*\n)\nexit /b %errorlevel%\n', encoding='ascii')
        (stage/'准备面板.cmd').write_text(cli+'--prepare\npause\n', encoding='ascii')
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
