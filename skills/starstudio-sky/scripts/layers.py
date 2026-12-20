"""Read individual PSD pixels and compose a new document from confirmed Star Studio CLI outputs."""
import argparse
import hashlib
from importlib import import_module
import io
import json
import os
from pathlib import Path
import sys
import tempfile

import numpy as np
from PIL import Image, ImageCms
from psd_tools import PSDImage
from psd_tools.constants import BlendMode, ColorMode, Resource, Tag
from psd_tools.psd.image_resources import ImageResource
import tifffile as tf

SKY = {'milkyway': ('银河细节', ['structure', 'texture']),
       'nebula': ('发射星云候选', ['nebula']),
       'airglow-green': ('绿色气辉候选', ['airglow-green']),
       'airglow-red': ('红色气辉候选', ['airglow-red'])}
LABELS = {'structure': '银河明暗与暗带', 'texture': '云气细纹理', 'nebula': '红色星云候选',
          'airglow-green': '绿色气辉候选', 'airglow-red': '红色气辉候选'}


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def profile(psd):
    return psd.image_resources.get_data(Resource.ICC_PROFILE) or None


def entries(group, prefix='', path=()):
    for i, layer in enumerate(group):
        key = f'{prefix}.{i}' if prefix else str(i)
        names = [*path, layer.name]
        yield key, names, layer
        if layer.is_group():
            yield from entries(layer, key, names)


def layer_info(entry):
    key, names, layer = entry
    # is_visible() follows eye icons only. Studio archives can have visible eyes at 0%.
    current = layer
    effective = layer.is_visible()
    while effective and current.parent is not None:
        effective = current.opacity > 0
        current = current.parent
    return dict(key=key, path=names, kind=layer.kind, id=layer.layer_id,
                visible=layer.visible, effective=effective, opacity=layer.opacity,
                blend=layer.blend_mode.name, bounds=list(layer.bbox),
                mask=layer.has_mask() or layer.has_vector_mask(), clipped=layer.clipping,
                effects=layer.has_effects(), fill=layer.fill_opacity)


def read_psd(args):
    before = args.file.stat()
    doc = PSDImage.open(args.file)
    icc = profile(doc)
    result = dict(size=doc.size, depth=doc.depth, mode=doc.color_mode.name,
                  iccSha256=hashlib.sha256(icc).hexdigest() if icc else None,
                  bytes=before.st_size, modifiedNs=before.st_mtime_ns)
    rows = list(entries(doc))
    if args.op == 'list':
        result['layers'] = [layer_info(row) for row in rows]
    else:
        require(doc.depth == 16 and doc.color_mode == ColorMode.RGB, '仅支持已显影 RGB16。请在 PS 副本处理其他位深。')
        matches = [row for row in rows if row[2].name == args.name and
                   (args.key is None or args.key == row[0])]
        require(len(matches) == 1, '层名不唯一或已变化，先 list，核对层路径后指定 --key 和 --name。')
        layer = matches[0][2]
        info = layer_info(matches[0])
        require(layer.kind == 'pixel' and layer.bbox == (0, 0, *doc.size),
                '需要覆盖整幅的普通像素层，其他类型请在 Photoshop 副本中导出。')
        require(not info['mask'] and not info['effects'] and not layer.clipping
                and layer.opacity == layer.fill_opacity == 255, '该层的效果、蒙版、剪贴或透明度需在 PS 副本确认。')
        alpha = layer.toarray('shape')
        require(alpha is None or np.all(alpha == 1), '存在透明像素，未自动填底。')
        del alpha
        data = np.rint(layer.toarray('color')*65535).astype('uint16')
        require(data.shape == (doc.height, doc.width, 3), 'RGB 通道不匹配。')
        result.update(layer=info, rawPixels=True, clippedAdjustmentsExcluded=layer.has_clip_layers())
    after = args.file.stat()
    require((before.st_mtime_ns, before.st_size)==(after.st_mtime_ns, after.st_size), '读取期间工程有变化，请重新检查。')
    if args.op == 'extract':
        def write(path):
            tf.imwrite(path, data, photometric='rgb', iccprofile=icc, metadata=None)
            with tf.TiffFile(path) as t:
                require(t.pages[0].tags.valueof(34675) == icc and
                        np.array_equal(data, t.asarray(out='memmap')), 'TIFF 复读与源层不一致。')
        result.update(publish(args.output, write, ('.tif', '.tiff')))
    return result


def publish(file, write, suffixes):
    require(file.suffix.lower() in suffixes, '输出扩展名不正确。')
    require(not file.exists() and not file.is_symlink(), '输出已存在，换一个新文件名。')
    file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=file.parent) as folder:
        temp = Path(folder)/('candidate'+file.suffix)
        write(temp)
        # A concurrent writer must never be overwritten.
        if os.name == 'nt':
            temp.rename(file)
        else:
            os.link(temp, file)
    return dict(output=str(file.resolve()), sha256=digest(file))


def read_tiff(path):
    with tf.TiffFile(path) as f:
        page = f.pages[0]
        require(len(f.pages)==1 and page.photometric.name=='RGB' and page.dtype==np.uint16
                and len(page.shape)==3 and page.shape[2]==3 and page.tags.valueof(274,1)==1
                and page.compression==1, '需要单页、正向、无压缩 RGB16 TIFF。')
        return tf.memmap(path, mode='r'), page.tags.valueof(34675)


def proof(args):
    rgb, icc = read_tiff(args.file)
    if args.crop:
        x,y,w,h = args.crop
        require(0<=x<x+w<=rgb.shape[1] and 0<=y<y+h<=rgb.shape[0], '裁切范围超出画布。')
        sample = rgb[y:y+h,x:x+w]
    else:
        import cv2
        scale = min(1,1600/max(rgb.shape))
        sample = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    view = Image.fromarray(np.rint(sample.astype('f4')/257).astype('uint8'))
    if icc:
        view = ImageCms.profileToProfile(view, ImageCms.ImageCmsProfile(io.BytesIO(icc)), ImageCms.createProfile('sRGB'))
    return dict(size=view.size, tagged=bool(icc), proofOnly=True,
                **publish(args.output, lambda p: view.save(p), ('.png',)))


def report(folder, command, source):
    record = json.loads((folder/'report.json').read_text(encoding='utf8'))
    require(record.get('command')==command and record.get('ok') and not record.get('dryRun')
            and record['inputHashes'][0]==digest(source), '报告未完成、命令或输入指纹不匹配。')
    return record


def assemble(args):
    # psd-tools otherwise logs and skips rendering when these optional dependencies are missing.
    try:
        for module in ('aggdraw', 'scipy', 'psd_tools.composite'):
            import_module(module)
    except ImportError as error:
        raise ValueError('合成依赖不完整，请安装技能 requirements.txt。') from error
    base, icc = read_tiff(args.file)
    h,w = base.shape[:2]
    require(max(h,w)<=30000, '大幅面请使用 Photoshop PSB 副本。')
    require(args.sky or args.stars, '指定至少一项 --sky 或 --stars。')
    require(args.stars or not (args.star_input or args.encoding), '星点输入及编码需配合 --stars。')
    require(not args.stars or (args.star_input and args.encoding), '星点需同时提供 --star-input 和 --encoding。')
    require(not args.stars or digest(args.star_input) != digest(args.file), '无星背景与星点请使用不同的输入。')
    require(not args.reveal or len(args.sky)==1, '单独指定一组天空效果来添加显示蒙版。')
    doc = PSDImage.new('RGB',(w,h),depth=16)
    if icc:
        doc.image_resources[Resource.ICC_PROFILE]=ImageResource(key=Resource.ICC_PROFILE,data=icc)
    mask = None
    if args.reveal:
        with tf.TiffFile(args.reveal) as f:
            p=f.pages[0]
            require(len(f.pages)==1 and p.shape==(h,w) and p.dtype in (np.uint16,np.uint8)
                    and p.photometric.name=='MINISBLACK' and p.tags.valueof(274,1)==1,
                    '显示蒙版须为同尺寸、黑底白显、单页正向灰度 8/16 位 TIFF。')
            mask = p.asarray()
            if mask.dtype==np.uint8:
                mask=mask.astype('u2')*257
    checks = []

    def add(parent, file, label, blend, hashes=None, reveal=None):
        if hashes is not None:
            require(digest(file)==hashes[file.name], '效果层文件和报告摘要不一致。')
        raw, embedded = read_tiff(file)
        require(raw.shape==base.shape and embedded==icc, '图层尺寸或 ICC 不匹配。')
        layer = parent.create_pixel_layer_from_array(raw, blend_mode=blend)
        layer.name = label
        if reveal is not None:
            layer.create_mask_from_array(reveal, top=0, left=0)
        checks.append((file,reveal))

    add(doc,args.file,'原无星底图',BlendMode.NORMAL)
    # Photoshop stores high-bit-depth layer records in the Lr16 block.
    if Tag.LAYER_16 not in doc.tagged_blocks:
        doc.tagged_blocks.set_data(Tag.LAYER_16)
    seen = set()
    for folder in args.sky:
        rec = report(folder,'enhance',args.file)
        mode = rec['mode']
        if mode=='siril':
            mode='milkyway'
        require(mode in SKY and mode not in seen,'增强内容未知或重复。')
        seen.add(mode)
        title, roles = SKY[mode]
        spec = rec['layers']
        require(spec['bottomToTop']==roles and spec['blend']=='linearLight' and
                0<=spec['opacity']<=1, '请使用 enhance --layers 的分层结果。')
        group = doc.create_group(opacity=round(255*spec['opacity']),blend_mode=BlendMode.PASS_THROUGH)
        group.name = '云气增强 · '+title
        for role in roles:
            add(group,folder/(role+'.tif'),LABELS[role],BlendMode.LINEAR_LIGHT,rec['hashes'],mask)
    if args.stars:
        row = report(args.stars,'process',args.star_input)
        require(row['encoding']==args.encoding and row['scope']=='full','星点编码不符或结果只含局部。')
        raw, embedded = read_tiff(args.star_input)
        require(raw.shape==base.shape and embedded==icc, '原星点尺寸或 ICC 不匹配。')
        split = 'glow.tif' in row['hashes']
        gray = args.encoding=='gray'
        require(not split or row['glowBlend']==('linearDodge' if gray else 'screen'), '辉光混合模式与星点编码不符。')
        blend = BlendMode.LINEAR_LIGHT if gray else BlendMode.SCREEN
        parent = doc
        if split:
            parent=doc.create_group(blend_mode=blend)
            parent.name='星点 · 星点加工合成'
        add(parent,args.stars/'stars.tif','星点_processed',BlendMode.NORMAL if split else blend,row['hashes'])
        if split:
            add(parent,args.stars/'glow.tif','星点_glow',BlendMode.LINEAR_DODGE if gray else BlendMode.SCREEN,row['hashes'])
    expected = [layer_info(row) for row in entries(doc)]

    def write(path):
        doc.save(path)
        require(path.stat().st_size < 2_000_000_000, '接近 PSD 大小限制，请改用 Photoshop PSB 副本。')
        verify = PSDImage.open(path)
        require(Tag.LAYER_16 in verify.tagged_blocks and verify.has_preview(), 'PSD 缺少 16 位分层信息或兼容合成。')
        require(verify.size==doc.size and verify.depth==16 and profile(verify)==icc, 'PSD 尺寸、位深或 ICC 变化。')
        layers = list(entries(verify))
        actual = [layer_info(row) for row in layers]
        for key in ('path','blend','kind','opacity','mask','visible'):
            require([s[key] for s in actual]==[s[key] for s in expected], 'PSD 分层复读失败。'+key)
        pixels = [l for _,_,l in layers if l.kind=='pixel']
        require(len(checks)==len(pixels), '图层数不匹配。')
        for l,(file,reveal) in zip(pixels,checks):
            loaded = np.rint(l.toarray('color')*65535).astype('u2')
            require(np.array_equal(loaded,read_tiff(file)[0]), 'PSD 和 TIFF 像素不一致。')
            if reveal is not None:
                require(np.array_equal(np.rint(l.toarray('mask')[:,:,0]*65535),reveal),'蒙版复读失败。')
    return dict(layers=expected, depth=16, size=doc.size, **publish(args.output,write,('.psd',)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='op',required=True)
    for name in ('list','extract','proof','assemble'):
        p = sub.add_parser(name)
        p.add_argument('file',type=Path,help='PSD/PSB for list/extract, RGB16 TIFF for proof/assemble')
        if name!='list':
            p.add_argument('--output',type=Path,required=True)
        if name=='extract':
            p.add_argument('--name', required=True)
            p.add_argument('--key',help='Exact index path from list, required for duplicate names')
        if name=='proof':
            p.add_argument('--crop',nargs=4,type=int,metavar=('X','Y','WIDTH','HEIGHT'))
        if name=='assemble':
            p.add_argument('--sky',action='append',type=Path,default=[],help='Completed enhance --layers directory')
            p.add_argument('--reveal',type=Path,help='White reveals the enhancement. Black hides it.')
            p.add_argument('--stars',type=Path,help='Completed process directory')
            p.add_argument('--star-input',type=Path)
            p.add_argument('--encoding',choices=('gray','black'))
    args = parser.parse_args()
    try:
        result = dict(list=read_psd,extract=read_psd,proof=proof,assemble=assemble)[args.op](args)
        print(json.dumps(dict(ok=True,**result),ensure_ascii=False))
    except (OSError,KeyError,IndexError,ValueError,TypeError,RuntimeError,OverflowError,ImageCms.PyCMSError) as error:
        print(json.dumps(dict(ok=False,error=str(error)),ensure_ascii=False))
        return 3
    return 0


if __name__=='__main__':
    sys.exit(main())
