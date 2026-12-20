"""Exercise the optional Agent PSD helper with actual CLI products, entirely in a temporary folder."""
import importlib.util
import json
from pathlib import Path
import sys

import numpy as np
import pytest
import tifffile
from PIL import ImageCms

from backend.cli import main

psd = pytest.importorskip('psd_tools', minversion='1.28.0')
tool = Path(__file__).resolve().parents[1]/'skills/starstudio-sky/scripts/layers.py'
spec = importlib.util.spec_from_file_location('agent_layers', tool)
layers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(layers)


def run(monkeypatch, capsys, *args, fail=False):
    monkeypatch.setattr(sys, 'argv', [str(tool), *map(str, args)])
    status = layers.main()
    out = json.loads(capsys.readouterr().out)
    assert status == (3 if fail else 0), out
    assert out['ok'] == (not fail)
    return out


@pytest.mark.parametrize('encoding', ['gray', 'black'])
def test_studio_to_editable_psd(tmp_path, capsys, monkeypatch, encoding):
    bg, stars, mask = [tmp_path/name for name in ['背景 原始.tif', '星点.tif', '可见.tif']]
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    rgb = np.random.default_rng(21).integers(8000, 11500, (240,256,3), dtype='uint16')
    st = np.full_like(rgb, 32768 if encoding == 'gray' else 0)
    st[70:76,128:132] = [59000, 47000, 41500]
    for path, data in [(bg,rgb), (stars,st)]:
        tifffile.imwrite(path,data,photometric='rgb',iccprofile=icc,metadata=None)
    alpha = np.arange(rgb.shape[1],dtype='u2')[None,:].repeat(rgb.shape[0],axis=0)*257
    tifffile.imwrite(mask,alpha,photometric='minisblack',metadata=None)
    sky, processed = tmp_path/'银河', tmp_path/'加工'
    for command in (['enhance',bg,'--mode','milkyway','--layers','--output',sky],
                    ['process',stars,'--encoding',encoding,'--glow','1','--split-glow','--output',processed]):
        assert main([*map(str,command),'--json']) == 0, capsys.readouterr()
        assert json.loads(capsys.readouterr().out)['ok']
    final = tmp_path/'可编辑.psd'
    args = ['assemble',bg,'--sky',sky,'--reveal',mask,'--star-input',stars,
            '--stars',processed,'--encoding',encoding,'--output']
    run(monkeypatch,capsys,*args,final)
    before = layers.digest(final)
    doc = psd.PSDImage.open(final)
    assert doc.depth == 16 and layers.profile(doc)==icc and layers.Tag.LAYER_16 in doc.tagged_blocks
    assert doc[2].blend_mode.name == ('LINEAR_LIGHT' if encoding=='gray' else 'SCREEN')
    assert doc[2][1].blend_mode.name == ('LINEAR_DODGE' if encoding=='gray' else 'SCREEN')
    assert np.array_equal(np.rint(doc[1][0].toarray('mask')[:,:,0]*65535),alpha)
    merged = np.rint(doc.toarray('color')*65535)
    assert np.max(merged[70:76,128:132])>25000
    info = run(monkeypatch,capsys,'list',final)
    assert info['layers'][0]['path']==['原无星底图']
    extracted = tmp_path/'重新提取.tif'
    run(monkeypatch,capsys,'extract',final,'--name','原无星底图','--key','0','--output',extracted)
    assert np.array_equal(tifffile.imread(extracted),rgb)
    assert layers.read_tiff(extracted)[1] == icc
    run(monkeypatch,capsys,*args,final,fail=True)
    assert layers.digest(final)==before
    bad = tmp_path/'错误.psd'
    (processed/'glow.tif').write_bytes(b'changed')
    run(monkeypatch,capsys,*args,bad,fail=True)
    assert not bad.exists()
    run(monkeypatch,capsys,'assemble',bg,'--sky',sky,'--star-input',stars,'--output',bad,fail=True)
    run(monkeypatch,capsys,'assemble',bg,'--sky',sky,'--stars',processed,
        '--star-input',bg,'--encoding',encoding,'--output',bad,fail=True)
    assert not bad.exists()


def test_ambiguous_layers_and_outside_crops_are_refused(tmp_path,monkeypatch,capsys):
    source = tmp_path/'同名.psd'
    doc = psd.PSDImage.new('RGB',(20,18),depth=16)
    for value in (5400, 7600):
        layer = doc.create_pixel_layer_from_array(np.full((18,20,3),value,'u2'))
        layer.name = '无星'
    doc.save(source)
    out = tmp_path/'裁片.tif'
    run(monkeypatch,capsys,'extract',source,'--name','无星','--output',out,fail=True)
    assert not out.exists()
    run(monkeypatch,capsys,'extract',source,'--name','无星','--key','1','--output',out)
    assert np.all(tifffile.imread(out)==7600)
    image = tmp_path/'校样.png'
    run(monkeypatch,capsys,'proof',out,'--crop',10,0,20,18,'--output',image,fail=True)
    assert not image.exists()
    proof = run(monkeypatch,capsys,'proof',out,'--crop',5,4,10,9,'--output',image)
    assert proof['size']==[10,9] and not proof['tagged']


def test_zero_opacity_archive_is_not_a_live_candidate(tmp_path, monkeypatch, capsys):
    file = tmp_path/'归档与当前.psd'
    doc = psd.PSDImage.new('RGB',(20,18),depth=16)
    for opacity in (0, 133):
        group = doc.create_group(opacity=opacity)
        group.name = '归档' if not opacity else '当前合成'
        child = group.create_group()
        child.name = '背景副本'
        pixel = child.create_pixel_layer_from_array(np.full((18,20,3),32768,'u2'))
        pixel.name = '底图'
    doc.save(file)
    rows = run(monkeypatch,capsys,'list',file)['layers']
    assert [l['visible'] for l in rows] == [True]*6
    assert [l['effective'] for l in rows] == [False]*3 + [True]*3
