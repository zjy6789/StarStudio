"""Offline Star Studio tools. Optional host discovery uses Adobe's read-only list command."""
import argparse
from hashlib import sha256
from importlib import metadata
from importlib.util import find_spec
import json
from pathlib import Path
import sys
from time import perf_counter
import uuid

from .paths import ROOT, siril_path
from .star_parameters import SPEC
from .cli_files import inspect_path, InvalidInput, UsageError, LOCAL_MODES


VERSION = json.loads((ROOT/'plugin/manifest.json').read_text(encoding='utf8'))['version']
ENHANCE_MODES = ('siril', *LOCAL_MODES)
COMMANDS = dict(info='查询可用能力和参数', doctor='只读检查本机依赖与可选引擎',
                inspect='读取单图或目录的 RAW / TIFF 元数据',
                stack='天空对齐堆栈，可同时另存多帧地景',
                ground='独立地景降噪，默认固定机位不插值',
                separate='调用指定 StarNet CLI 分离已显影 RGB16 TIFF，生成星点、无星底图和工作流',
                process='RGB16 星点 TIFF 自然缩星和亮星辉光，另存 stars.tif',
                enhance='增强银河、红色星云或气辉，可选 Siril 无星参考图',
                run='运行本地 JSON 工作流，批量输出星点、无星背景和合成对照',
                benchmark='比较冷算、复用、改变强度、半径及换源的离线时间',
                compare='为黑底 RGB16 星点 TIFF 输出缩星候选和相同位置的原像素对照')


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError('参数错误，请使用 --help 查看命令格式。')


def parser():
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument('--json', action='store_true', help='标准输出只写一个 JSON 对象')
    common.add_argument('--dry-run', action='store_true', help='仅检查参数与输入，不运行算法或生成文件')
    common.add_argument('--progress', action='store_true', help='进度以 JSON 行写入标准错误')
    root = Parser(prog='starstudio', description='Star Studio 本地工具，不启动 Photoshop。', parents=[common],
                  allow_abbrev=False)
    operations = root.add_subparsers(dest='command', required=True)
    for cmd, help_text in COMMANDS.items():
        p = operations.add_parser(cmd, help=help_text, description=help_text, parents=[common], allow_abbrev=False)
        if cmd == 'info':
            p.add_argument('--parameters', action='store_true', help='附加完整参数规格')
        if cmd == 'doctor':
            p.add_argument('--photoshop', action='store_true', help='只读核对 Windows Adobe 宿主登记和面板副本，不安装')
        if cmd in ('stack','ground'):
            from .cli_stack import arguments
            arguments(p, cmd)
        if cmd == 'run':
            p.add_argument('input', type=Path, help='UTF-8 工作流 JSON，素材路径相对该文件')
            p.add_argument('--output', type=Path, required=True, help='全新结果目录')
            p.add_argument('--reuse', type=Path, help='只读复用上次同版本、相同素材及参数的分支')
        if cmd in ('inspect', 'process', 'compare', 'benchmark', 'enhance', 'separate'):
            p.add_argument('input', type=Path, help='输入照片或星点文件，inspect 也可用目录')
        if cmd == 'separate':
            p.add_argument('--engine', type=Path, required=True, help='StarNet CLI 程序，Windows 用 starnet2.exe 或 starnet++.exe，macOS 用 starnet2')
            p.add_argument('--stride', type=int, choices=(64,128,256,384), default=256, help='默认 256，384 仅限新版')
            p.add_argument('--encoding', choices=['black','gray'], default='black', help='默认黑底滤色。gray 保留模型背景，用灰底线性光修正')
            p.add_argument('--license-sha256', help='新版需由用户先阅读并接受对应许可，再指定该版许可文件的 SHA-256')
        if cmd in ('process', 'compare', 'benchmark'):
            p.add_argument('--encoding', choices=['black', 'gray'] if cmd=='process' else ['black'], required=True,
                           help='black 黑底滤色星点，gray 灰底线性光星点' if cmd=='process' else '只接受黑底星点层')
            if cmd != 'process':
                p.add_argument('--crop', nargs=4, type=int, metavar=('X', 'Y', 'W', 'H'), help='原图左上角坐标和宽高，默认中央 512×512')
            for name, tool, key in [('radius','reduction','radius'), ('threshold','reduction','threshold'),
                                    ('protect','reduction','protect'), ('dim','reduction','dim'), ('bright','reduction','bright'),
                                    ('glow','glow','strength'), ('glow-radius','glow','radius'),
                                    ('selection','glow','selection'), ('glow-color','glow','color')]:
                spec = SPEC['tools'][tool]['parameters'][key]
                initial = spec.get('initial', spec['default']) if cmd == 'process' else spec['default']
                default = '默认关闭' if name == 'glow' else f"默认 {initial}"
                p.add_argument('--'+name, type=float, help=f"{spec['label']} {spec['min']}..{spec['max']}，{default}")
        if cmd in ('compare', 'process', 'enhance', 'separate'):
            p.add_argument('--output', type=Path, required=True, help='全新目录，父目录必须存在')
        if cmd in ('process', 'enhance', 'separate'):
            p.add_argument('--allow-untagged', action='store_true', help='允许输入底图无 ICC，输出保留无配置状态')
        if cmd == 'enhance':
            p.add_argument('--mode', choices=ENHANCE_MODES, default='milkyway', help='默认 milkyway。兼容旧 siril 配方（需 --source）')
            p.add_argument('--source', type=Path, help='各模式可选 Siril 参考图，未压缩 RGB16 无星 TIFF')
            p.add_argument('--strength', type=float, default=.35, help='增强强度 0..1，默认 0.35')
            p.add_argument('--aligned-only', action='store_true', help='只核对现有对齐，禁止自动重采样参考图')
            p.add_argument('--layers', action='store_true', help='另存灰底线性光 RGB16 分层，组不透明度使用增强强度')
            p.add_argument('--protect-mask', type=Path, help='同尺寸灰度 TIFF 保护地景。白色保护，黑色允许增强，灰色渐变。支持 8/16 位或 0..1 浮点 32 位')
        if cmd == 'process':
            p.add_argument('--split-glow', action='store_true', help='将辉光单独输出为 glow.tif，需要 --glow')
            p.add_argument('--strength', type=float, help='缩星强度 0..1，默认 0.35，只做辉光时指定 0')
            p.set_defaults(crop=None, baseline=None)
        if cmd == 'compare':
            p.add_argument('--baseline', type=Path, help='先前 compare 的只读结果目录，需同一输入及相同参数')
            p.add_argument('--strengths', type=float, nargs='+', default=[.15, .35, .55],
                           help='缩星强度 0..1，默认 0.15 0.35 0.55')
        if cmd == 'benchmark':
            p.add_argument('--second', type=Path, help='同尺寸与 ICC 的第二张星点图')
            p.add_argument('--full', action='store_true', help='测试全图，默认只测原像素裁切')
    return root


def doctor():
    from .starnet_install import discover_starnet
    deps = {}
    for name, module in [('numpy','numpy'), ('Pillow','PIL'), ('scipy','scipy'), ('tifffile','tifffile'),
                         ('opencv-python-headless','cv2'), ('ExifRead','exifread'), ('rawpy','rawpy'), ('sep','sep')]:
        try:
            deps[name] = metadata.version(name) if find_spec(module) else None
        except metadata.PackageNotFoundError:
            deps[name] = None
    engine = discover_starnet()
    starnet = dict(found=bool(engine.get('executable')), product=engine.get('product'),
                   licenseFile=bool(engine.get('installation', {}).get('licensePath')), consent='notChecked')
    return dict(python=sys.version.split()[0], isolated=bool(getattr(sys, 'frozen', False) or sys.prefix != sys.base_prefix),
                dependencies=deps, optional=dict(sirilFound=siril_path().is_file(), starNet=starnet))


def upia_path():
    import os
    common = os.environ.get('COMMONPROGRAMFILES')
    if not common:
        return None
    agent = Path(common)/'Adobe/Adobe Desktop Common/RemoteComponents/UPI/UnifiedPluginInstallerAgent/UnifiedPluginInstallerAgent.exe'
    return agent if agent.is_absolute() and agent.is_file() else None


def photoshop_doctor(root):
    import os
    import re
    import subprocess

    plugin = root/'plugin'
    spec = json.loads((plugin/'manifest.json').read_bytes())
    minimum = spec['host']['minVersion']
    info = dict(minVersion=minimum, panelVersion=spec['version'], listedVersions=[],
                hostCheck='missingUPIA', panelMatch='notFound', installedVersions=[], loadedPanel='unverified')
    data = os.environ.get('APPDATA')
    if data:
        external = Path(data)/'Adobe/UXP/Plugins/External'/(spec['id']+'_'+spec['version'])
        # These are registrations on disk. A running Photoshop can still
        # hold a previous version, even when the newest files match exactly.
        prefix = spec['id']+'_'
        try:
            info['installedVersions'] = sorted(
                p.name[len(prefix):] for p in external.parent.glob(prefix+'*')
                if p.is_dir() and re.fullmatch(r'\d+\.\d+\.\d+', p.name[len(prefix):]))
        except OSError:
            pass
        if external.is_dir():
            try:
                # Same-version installs can still point at a different unpacked copy.
                bridge = json.loads((plugin/'bridge.json').read_bytes())
                launcher = root/'tools/StarStudioLauncher.exe'
                matches = (Path(bridge['launcher']) == launcher and launcher.is_file() and
                           all(f.read_bytes() == (external/f.name).read_bytes() for f in plugin.iterdir() if f.is_file()))
                info['panelMatch'] = 'same' if matches else 'different'
            except (OSError, ValueError, KeyError, TypeError):
                info['panelMatch'] = 'different'
    agent = upia_path()
    if not agent:
        return info
    try:
        check = subprocess.run([str(agent), '/list', 'all'], capture_output=True, timeout=10)
    except subprocess.TimeoutExpired:
        info['hostCheck'] = 'timeout'
        return info
    except OSError:
        info['hostCheck'] = 'listFailed'
        return info
    if check.returncode:
        info['hostCheck'] = 'listFailed'
        return info
    # Extract only version numbers from product headers, never return the plugin inventory.
    versions = re.findall(r'Photoshop[^\r\n(]*\([^\d\r\n]*(\d+\.\d+(?:\.\d+)*)\)',
                          check.stdout.decode('utf8', 'ignore'), re.I)
    info['listedVersions'] = sorted(set(versions))
    info['hostCheck'] = 'unconfirmed'
    if versions:
        def parts(value):
            return (tuple(map(int, value.split('.'))) + (0,))[:3]
        info['hostCheck'] = 'meetsMinimum' if max(map(parts, versions)) >= parts(minimum) else 'belowMinimum'
    return info


def execute(args, result):
    def progress(done, total):
        if args.progress:
            unit = 'percent' if args.command in ('enhance','stack','ground','separate') else 'branches' if args.command == 'run' else 'rows'
            print(json.dumps(dict(requestId=result['requestId'], unit=unit, done=done, total=total)),
                  file=sys.stderr, flush=True)

    if args.command == 'info':
        result.update(commands=COMMANDS, requiresPhotoshop=False, parameterVersion=SPEC['version'],
                      workflowVersion=1,
                      processEncodings=['black', 'gray'],
                      scanInput='black, upright, single, uncompressed, tagged chunky RGB16 TIFF')
        if args.parameters:
            from .cli_stack import MODES, FORMATS
            result['stack'] = dict(modes=MODES, formats=FORMATS, defaultMode='mean',
                                   siril=dict(format='fits32',rowOrder='BOTTOM-UP',default=False),
                                   reference='middle', groundStart=dict(min=10,max=95,default=70,unit='%'))
            result['parameters'] = SPEC['tools']
            result['separate'] = dict(format='developed RGB16 TIFF', engineRequired=True,
                                      stride=[64,128,256,384], legacyMaxStride=256, defaultStride=256,
                                      encodings=['black','gray'], defaultEncoding='black')
            result['enhance'] = dict(strength=dict(min=0, max=1, default=.35, unit='ratio'),
                                     autoAlign=True, format='RGB16 TIFF', source='starless',
                                     modes=ENHANCE_MODES, defaultMode='milkyway', layers='linearLight',
                                     optionalReferenceModes=LOCAL_MODES, legacyMode='siril',
                                     protectMask=dict(format='grayscale TIFF', dtype=['uint8','uint16','float32'],
                                                      whiteMeans='protect'))
    elif args.command == 'doctor':
        result.update(doctor())
        if args.photoshop:
            host = result['photoshop'] = photoshop_doctor(ROOT)
            if host['hostCheck'] != 'meetsMinimum':
                result['warnings'].append('未能从 Adobe UPIA 确认满足最低版本的 Photoshop。可继续使用离线命令。')
            if host['panelMatch'] != 'same':
                result['warnings'].append('未核实已安装面板与此目录一致。请查看使用说明中的面板安装排查。')
            elif len(host['installedVersions']) > 1:
                result['warnings'].append('磁盘上存在多个版本。请核对 Photoshop 面板上显示的版本，必要时保存工程后重启 Photoshop。')
        if not all(result['dependencies'].values()):
            raise ImportError('Missing dependency')
    elif args.command == 'inspect':
        result.update(inspect_path(args.input))
        if 'unreadable_or_unsupported' in result['compatibilityIssues']:
            raise InvalidInput('部分文件不受支持或无法读取，请检查 files。')
    elif args.command in ('stack','ground'):
        from .cli_stack import run_stack
        run_stack(args, result, progress)
    elif args.command == 'separate':
        from .cli_separate import run_separate
        run_separate(args, result, progress)
    elif args.command == 'enhance':
        from .cli_detail import run_detail
        run_detail(args, result, progress)
    elif args.command == 'run':
        from .workflow import run_workflow
        run_workflow(args, result, progress)
    else:
        from .cli_stars import run_scan
        run_scan(args, result, progress)


def main(argv=None):
    started = perf_counter()
    argv = list(sys.argv[1:] if argv is None else argv)
    digest = sha256()
    for path in ('backend/star_processing.py', 'backend/star_catalog.py', 'backend/star_parameters.py', 'plugin/star-parameters.json'):
        digest.update((ROOT/path).read_bytes())
    result = dict(schemaVersion=1, cliVersion=1, coreVersion=VERSION, starCoreSha256=digest.hexdigest(),
                  parameterVersion=SPEC['version'], requestId=uuid.uuid4().hex,
                  ok=False, outputs=[], warnings=[], timings={}, cache={}, error=None, nextActions=[])
    code = 0
    try:
        args = parser().parse_args(argv, namespace=argparse.Namespace(json=False, dry_run=False, progress=False))
        result.update(command=args.command, dryRun=args.dry_run)
        execute(args, result)
        result['ok'] = True
    except (Exception, KeyboardInterrupt) as exc:
        if isinstance(exc, (KeyboardInterrupt, InterruptedError)):
            code, reason, msg = 130, 'CANCELED', '已取消，未发布未完成的候选。'
        elif isinstance(exc, UsageError):
            code, reason, msg = 2, 'ARGUMENT', str(exc)
        elif isinstance(exc, ImportError):
            code, reason, msg = 4, 'DEPENDENCY', '项目环境缺少可用依赖，请检查 doctor。'
        elif isinstance(exc, FileExistsError):
            code, reason, msg = 5, 'OUTPUT_CONFLICT', '请选择已存在父目录下的全新输出目录。'
        elif isinstance(exc, (ValueError, FileNotFoundError, IndexError)):
            code, reason, msg = 3, 'INPUT', '输入不兼容，请检查图像格式、参数与坐标。'
            if isinstance(exc, InvalidInput):
                msg = str(exc)
        elif isinstance(exc, PermissionError):
            code, reason = 5, 'IO'
            msg = f"无法访问文件或创建输出目录，请检查读写权限（错误 {getattr(exc, 'winerror', None) or exc.errno}）。"
        elif isinstance(exc, OSError):
            code, reason, msg = 5, 'IO', '读写失败，请检查文件是否可用、空间是否足够。'
        else:
            code, reason, msg = 6, 'PROCESSING', '计算失败，请核对环境和输入。'
        result['error'] = dict(code=reason, message=msg, retryable=reason in ('IO','CANCELED'))
        result['nextActions'] = {2:['--help'], 3:['inspect','info --parameters'], 4:['doctor'],
                                 5:['checkOutput'], 6:['doctor'], 130:['retry']}[code]
    result['timings']['totalMs'] = round((perf_counter()-started)*1000, 3)
    if '--json' in argv:
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    elif code:
        print(result['error']['message'], file=sys.stderr)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return code


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding='utf8')
    sys.exit(main())
