"""Authoritative settings for the panel, bridge and offline star processing."""
import json
import math
from numbers import Real

from .paths import ROOT


SPEC = json.loads((ROOT/'plugin/star-parameters.json').read_text(encoding='utf8'))
if SPEC['version'] != 1:
    raise ValueError('不支持的星点参数版本。')


def normalize_tool(name, options):
    """Resolve defaults without rounding away precision from numeric inputs."""
    if name not in SPEC['tools'] or not isinstance(options, dict):
        raise ValueError('无法识别星点工具或参数格式。')
    params = SPEC['tools'][name]['parameters']
    if options.keys() - params.keys() - {'enabled'}:
        raise ValueError(f'{name} 包含未知参数。')
    if not isinstance(options.get('enabled', False), bool):
        raise ValueError('enabled 必须是布尔值。')
    if not options.get('enabled'):
        return {'enabled': False}
    result = {'enabled': True}
    for key, p in params.items():
        value = options.get(key, p['default'])
        if (isinstance(value, bool) or not isinstance(value, Real) or not p['min'] <= value <= p['max']
                or not math.isfinite(value)):
            raise ValueError(f"{name}.{key} 必须在 {p['min']}..{p['max']} 之间。")
        result[key] = float(value)
    if name == 'glow':
        if result['adaptive'] not in (0, 1):
            raise ValueError('glow.adaptive 必须为 0 或 1。')
        if not result['adaptive'] and result['lower'] >= result['upper']:
            raise ValueError('辉光亮度下限必须小于上限。')
    if name == 'curve' and not result['shadows'] <= result['midtones'] <= result['highlights']:
        raise ValueError('亮度曲线需满足：暗部 ≤ 中间调 ≤ 亮部。')
    return result


def normalize_settings(settings):
    if not isinstance(settings, dict):
        raise ValueError('星点参数必须是对象。')
    result = {}
    for name, options in settings.items():
        params = normalize_tool(name, options)
        if params['enabled']:
            result[name] = params
    return result
