"""Prepare an offline .psjs run over a crop of project test copies, never originals."""
import argparse
import json
from pathlib import Path

import numpy as np
import tifffile

from backend.cli import parser
from backend.cli_stars import scan_settings
from backend.paths import ROOT
from backend.star_processing import process_stars, encode16
from backend.sky_detail import linear_light_bands
from backend.sky_signal import local_enhance


def generate(fixtures, output):
    frames = [fixtures/name for name in ['StarStudio-P0-sky.tif','stars.tif']]
    sky, stars = [tifffile.memmap(p, mode='r') for p in frames]
    if sky.dtype != np.uint16 or stars.dtype != sky.dtype or sky.shape != stars.shape or sky.ndim != 3 or sky.shape[2] != 3:
        raise ValueError('Requires matching RGB16 copies')
    with tifffile.TiffFile(frames[0]) as image, tifffile.TiffFile(frames[1]) as other:
        profile=image.pages[0].tags.valueof(34675)
        if not profile or profile!=other.pages[0].tags.valueof(34675):
            raise ValueError('Match the profiles first')
    output.mkdir(parents=True,exist_ok=False)
    h,w=sky.shape[:2]
    box=np.s_[h//2-256:h//2+256,w//2-320:w//2+320]
    tifffile.imwrite(output/'sky.tif',sky[box],photometric='rgb',iccprofile=profile,metadata=None)
    params=parser().parse_args(['process','stars.tif','--encoding','black','--strength','.35',
                                '--glow','.9','--glow-color','1.2','--selection','.78','--output','unused'])
    settings=scan_settings(params)[0][1]
    pixels=stars[box].astype('f4')/65535
    def rgba(name, data):
        values=np.full((*data.shape[:2],4),65535,'<u2')
        values[...,:3]=encode16(data)
        values.tofile(output/(name+'.bin'))
    rgba('input',pixels)
    halo=np.empty_like(pixels)
    effect,_=process_stars(pixels,settings,output)
    rgba('effect',effect)
    separate,_=process_stars(pixels,settings,output,glow_output=halo)
    rgba('separate',separate)
    encode16(halo).tofile(output/'halo.bin')
    # Same real stars re-encoded as signed differences with known negative corrections.
    values=.5+pixels*.5
    values[1::8,1::8]=[.48,.472,.453]
    rgba('gray',values)
    combined,_=process_stars(values,settings,output,encoding='gray')
    rgba('grayEffect',combined)
    gray,_=process_stars(values,settings,output,encoding='gray',glow_output=halo)
    rgba('grayStars',gray)
    encode16(halo).tofile(output/'grayHalo.bin')
    original=sky[box].astype('f4')/65535
    for mode in ('milkyway','airglow-red'):
        layers={}
        enhanced,weight,_=local_enhance(original,mode,1,layers=layers)
        if mode=='milkyway':
            rgba('enhanced',enhanced)
        for role,field in layers.items():
            with (output/(role+'.bin')).open('wb') as stream:
                for _,band in linear_light_bands(original,role,field):
                    band.tofile(stream)
        encode16(np.repeat(weight[...,None],3,axis=2)).tofile(output/(mode+'-weights.bin'))
    source=(ROOT/'tools/field_host.psjs').read_text(encoding='utf8')
    for name in ('host','framing','sky-detail'):
        source=source.replace('/* '+name+' */',(ROOT/'plugin'/(name+'.js')).read_text(encoding='utf8'))
    panel=(ROOT/'plugin/main.js').read_text(encoding='utf8')
    format_of=panel[panel.index('function formatOf('):panel.index('function visibleSky(')]
    start=panel.index('async function extract(')
    end=panel.index("\nfor (const id of ['decomposition','stride'])", start)
    source=source.replace('/* extract */', format_of+panel[start:end])
    source=source.replace('/* root */null',json.dumps('file:/'+output.resolve().as_posix(),ensure_ascii=False))
    (output/'field.psjs').write_text(source,encoding='utf8')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder',type=Path)
    p.add_argument('out',type=Path)
    args=p.parse_args()
    generate(args.folder,args.out)
