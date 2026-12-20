import cv2
import numpy as np
import pytest
import tifffile
from PIL import Image, ImageCms, ImageOps

from backend.stack_io import PROPHOTO_XYZ, SRGB_XYZ, linear_profile, read_frame, write_result
from backend.stacking import inspect, register, reduce_tile, stack, star_catalog, stationary_points, moving_points, warp_tile


def stars(seed=52, size=384):
    rng = np.random.default_rng(seed)
    y,x = np.mgrid[:size,:size]
    image = np.full((size,size),.04,dtype=np.float32)
    for sx,sy,amplitude in zip(rng.uniform(25,size-25,70),rng.uniform(25,size-25,70),rng.uniform(.15,.7,70)):
        image += (amplitude*np.exp(-((x-sx)**2+(y-sy)**2)/3)).astype(np.float32)
    return np.repeat(image[...,None],3,axis=2)


def test_raw_normalization_preserves_all_codes_with_one_float_frame(monkeypatch):
    import tracemalloc
    from contextlib import nullcontext
    from types import SimpleNamespace
    import rawpy

    codes = np.arange(65536, dtype=np.uint16).reshape(256, 256)
    pixels = np.tile(codes[..., None], (4, 4, 3))
    pixels.flags.writeable = False
    raw = SimpleNamespace(white_level=16383, postprocess=lambda **kw: pixels)
    monkeypatch.setattr(rawpy, 'imread', lambda path: nullcontext(raw))
    monkeypatch.setattr('backend.stack_io._raw_metadata', lambda *args: {'space':'camera'})
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        initial = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        frame, _ = read_frame('sample.nef')
        allocated = tracemalloc.get_traced_memory()[1] - initial
    finally:
        if not tracing:
            tracemalloc.stop()
    assert frame.dtype == np.float32
    np.testing.assert_array_equal(frame, pixels.astype(np.float32)/65535)
    assert allocated < frame.nbytes*1.5


def test_dng_keeps_float_range_matrix_and_whitebalance(tmp_path):
    a=np.array([[[-.002,.1234567,1.8]]],dtype=np.float32)
    path=tmp_path/'result.dng'
    meta={'space':'camera','matrix':np.linalg.inv(PROPHOTO_XYZ).tolist(),'neutral':[.5,1,.8], 'illuminant':23,'camera':'Test'}
    write_result(path,a,meta,'dng')
    b,metadata=read_frame(path)
    np.testing.assert_array_equal(a,b)
    np.testing.assert_allclose(metadata['matrix'],meta['matrix'],atol=1e-6)
    np.testing.assert_array_equal(metadata['neutral'],meta['neutral'])
    with tifffile.TiffFile(path) as f:
        assert f.pages[0].samplesperpixel==3
        assert f.pages[0].dtype==np.float32
        assert f.pages[0].tags[274].value==1
        assert f.pages[0].tags[254].value==0
        assert 338 not in f.pages[0].tags
        assert f.pages[0].photometric==34892


def test_linear_dng_orientation_used_for_mask_preview_and_pixels(tmp_path):
    a = np.linspace(-.2,1.8,24*50*3,dtype='f4').reshape(24,50,3)
    paths = [tmp_path/'a.dng',tmp_path/'b.dng']
    for path in paths:
        write_result(path,a,{'space':'prophoto'},'dng')
        with tifffile.TiffFile(path,mode='r+') as f:
            f.pages[0].tags[274].overwrite(8)
    preview = inspect(paths)
    assert (preview['height'],preview['width']) == (50,24)
    actual,_ = read_frame(paths[0])
    np.testing.assert_array_equal(actual,np.rot90(a))


@pytest.mark.parametrize('orientation', range(1,9))
def test_tiff_orientation_matches_pillow_without_rounding_hdr_pixels(tmp_path, orientation):
    ids = np.arange(35,dtype='u1').reshape(5,7)
    layout = Image.fromarray(ids)
    layout.getexif()[274] = orientation
    order = np.asarray(ImageOps.exif_transpose(layout))
    colors = np.linspace(-.25,1.5,ids.size*3,dtype='f4').reshape(-1,3)
    path = tmp_path/'portrait.tif'
    tifffile.imwrite(path,colors[ids],photometric='rgb',extratags=[(274,'H',1,orientation,False)])
    actual,_ = read_frame(path)
    np.testing.assert_array_equal(actual.view('u4'),colors[order].view('u4'))


@pytest.mark.parametrize('channels', [1, 3, 4])
def test_png16_keeps_shadow_codes_and_rgb_order(tmp_path, channels):
    path=tmp_path/'冬季 银河.png'
    levels=np.arange(64,dtype='u2').reshape(8,8)+1280
    rgb=np.stack([levels,levels+4100,levels+17000],axis=2)
    encoded=levels if channels==1 else rgb[...,::-1]
    if channels==4:
        encoded=np.dstack((encoded,np.full_like(levels,65535)))
    cv2.imencode('.png',encoded)[1].tofile(path)
    actual,_=read_frame(path)
    expected=(np.repeat(levels[...,None],3,axis=2) if channels==1 else rgb).astype('f4')/65535
    linear=np.where(expected<=.04045,expected/12.92,((expected+.055)/1.055)**2.4)
    np.testing.assert_allclose(actual,linear@np.linalg.solve(PROPHOTO_XYZ,SRGB_XYZ).T,atol=2e-8)
    assert np.unique(actual[...,0]).size==64


@pytest.mark.parametrize('kind', ['rgba16','grayscale','palette','rgba8'])
def test_stack_rejects_transparency_in_png_even_one_code_below_opaque(tmp_path,kind):
    path=tmp_path/'masked.png'
    if kind.startswith('rgba'):
        dtype=np.uint16 if kind=='rgba16' else np.uint8
        pixels=np.full((8,9,4),np.iinfo(dtype).max,dtype=dtype)
        pixels[2,5,3]-=1
        cv2.imencode('.png',pixels)[1].tofile(path)
    else:
        Image.new('P' if kind=='palette' else 'L',(8,9)).save(path,transparency=0)
    with pytest.raises(ValueError,match='透明'):
        read_frame(path)


def test_png16_matches_tagged_tiff_even_when_exif_follows_the_image_data(tmp_path):
    import struct
    import zlib
    def chunk(key,data):
        return struct.pack('>I',len(data))+key+data+struct.pack('>I',zlib.crc32(key+data))
    pixels=np.arange(7*8*3,dtype='u2').reshape(7,8,3)*357
    exif=Image.Exif()
    exif[274]=6
    icc=ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    png=cv2.imencode('.png',pixels[...,::-1])[1].tobytes()
    path=tmp_path/'16-bit.png'
    path.write_bytes(png[:33]+chunk(b'iCCP',b'sRGB\0\0'+zlib.compress(icc))+
                     png[33:-12]+chunk(b'eXIf',exif.tobytes()[6:])+png[-12:])
    tif=tmp_path/'same.tiff'
    tifffile.imwrite(tif,np.rot90(pixels,-1),photometric='rgb',iccprofile=icc)
    np.testing.assert_array_equal(read_frame(path)[0],read_frame(tif)[0])


def test_png_preserves_orientation_and_color_profile(tmp_path):
    path=tmp_path/'rotated.png'
    image=np.arange(4*5*3,dtype='u1').reshape(4,5,3)
    exif=Image.Exif()
    exif[274]=6
    Image.fromarray(image).save(path,icc_profile=linear_profile(),exif=exif)
    actual,_=read_frame(path)
    np.testing.assert_array_equal(actual,np.rot90(image,-1).astype('f4')/255)


@pytest.mark.parametrize('kind', ['separated', 'palette', 'cielab'])
def test_stack_never_interprets_other_tiff_models_as_rgb_or_intensity(tmp_path, kind):
    path=tmp_path/'not-rgb.tif'
    if kind=='palette':
        tifffile.imwrite(path,np.arange(48,dtype='u1').reshape(6,8),photometric=kind,
                         colormap=np.zeros((3,256),dtype='u2'))
    else:
        channels=4 if kind=='separated' else 3
        image=np.full((6,8,channels),255,dtype='u1')
        image[...,0]=12
        tifffile.imwrite(path,image,photometric=kind)
    with pytest.raises(ValueError,match='RGB.*灰度'):
        read_frame(path)


def test_white_is_zero_tiff_matches_an_equivalent_black_is_zero_grayscale(tmp_path):
    codes=np.arange(48,dtype='u2').reshape(6,8)*1300
    for kind, image in [('minisblack',codes),('miniswhite',65535-codes)]:
        path=tmp_path/(kind+'.tif')
        tifffile.imwrite(path,image,photometric=kind)
        actual,_=read_frame(path)
        np.testing.assert_array_equal(actual,np.repeat(codes[...,None],3,axis=2).astype('f4')/65535)


def test_linear_icc_and_tiff_preserve_precision(tmp_path):
    profile=ImageCms.ImageCmsProfile(__import__('io').BytesIO(linear_profile()))
    assert 'Star Studio Linear ProPhoto' in ImageCms.getProfileDescription(profile)
    a=np.array([[[-.05,.271828,1.5]]],dtype=np.float32)
    path=tmp_path/'output.tif'
    write_result(path,a,{'space':'prophoto'},'tiff32')
    b,_=read_frame(path)
    np.testing.assert_allclose(a,b,atol=4e-5)
    encoding=write_result(path,a,{'space':'prophoto'},'tiff16')
    assert encoding['scale']==1.5 and encoding['clipped']==1
    assert tifffile.imread(path).dtype==np.uint16


def test_natural_sort_middle_reference_and_manual_mask(tmp_path):
    image=stars()
    files=[]
    for name in ['frame10.tif','frame1.tif','frame2.tif']:
        path=tmp_path/name;write_result(path,image,{'space':'prophoto'},'tiff32');files.append(str(path))
    info=inspect(files)
    assert info['name']=='frame2.tif' and info['reference']==1
    catalog=star_catalog(image,[])
    masked=star_catalog(image,[{'radius':.02,'points':[[.5,.5],[.5,1],[1,1],[1,.5]]}])
    assert len(masked)<len(catalog)
    # A whole-image brush must not silently revert to unmasked star points.
    assert len(star_catalog(image,[{'radius':1,'points':[[.5,.5]]}]))==0


def test_landscape_static_lights_are_not_alignment_target():
    rng=np.random.default_rng(74)
    sky=rng.uniform([20,20],[360,200],(40,2));ground=rng.uniform([20,260],[360,360],(35,2))
    reference=np.concatenate([sky,ground]);first=np.concatenate([sky+[10,4],ground]);last=np.concatenate([sky+[-10,-4],ground])
    fixed=stationary_points(reference,first,last)
    assert len(fixed)==len(ground)
    matrix,info=register(moving_points(first,fixed),moving_points(reference,fixed))
    np.testing.assert_allclose(matrix,np.array([[1,0,-10],[0,1,-4],[0,0,1]]),atol=2e-5)
    assert info['rms']<1e-5
    assert len(stationary_points(reference,reference,reference))==0


def test_warp_preserves_values_and_marks_missing_coverage():
    image=np.full((32,40,3),1.5,dtype=np.float32)
    matrix=np.array([[1.,0.,8.],[0.,1.,0.]])
    a,valid=warp_tile(image,matrix,0,32)
    assert not valid[:,:10].any()
    np.testing.assert_allclose(a[valid],1.5,atol=1e-6)
    original,mask=warp_tile(image,np.eye(3)[:2],0,32)
    assert np.shares_memory(original,image) and mask.all()


def test_sigma_removes_outlier_without_zero_padding_bias():
    data=np.array([1.,1.,1.,1.,1.,20.,np.nan],dtype=np.float32).reshape(7,1,1,1)
    assert reduce_tile(data,'median').item()==1
    assert reduce_tile(data,'sigma').item()==1


@pytest.mark.parametrize('mode',['mean','median','sigma','maximum','minimum'])
def test_all_stack_modes_register_and_save(tmp_path,mode):
    original=stars()
    files=[]
    for i in range(3):
        matrix=cv2.getRotationMatrix2D((192,192),(i-1)*.2,1)
        matrix[:,2]+=[(i-1)*4,(i-1)*-3]
        image=cv2.warpAffine(original,matrix,(384,384),flags=cv2.INTER_LANCZOS4)
        path=tmp_path/f'frame{i}.tif';write_result(path,image,{'space':'prophoto'},'tiff32');files.append(str(path))
    output=tmp_path/'stack.tif'
    result=stack({'paths':files,'mode':mode,'format':'tiff32','output':str(output)},tmp_path,lambda _:None,lambda _:None)
    assert result['reference']==files[1]
    assert result['coverageMax']==3 and result['coverageMin']==1
    assert max(a['rms'] for a in result['alignment'])<.15
    actual=tifffile.imread(output)
    np.testing.assert_allclose(actual[40:-40,40:-40],original[40:-40,40:-40],atol=.025)
    assert not list(tmp_path.glob('stack-*'))


def test_cancel_does_not_create_partial_output(tmp_path):
    files=[]
    for i in range(2):
        p=tmp_path/f'{i}.tif';write_result(p,stars(),{'space':'prophoto'},'tiff32');files.append(str(p))
    output=tmp_path/'cancelled.tif'
    with pytest.raises(InterruptedError,match='取消'):
        stack({'paths':files,'output':str(output),'format':'tiff32'},tmp_path,lambda _:None,lambda _:None,lambda:True)
    assert not output.exists() and not list(tmp_path.glob('stack-*'))
