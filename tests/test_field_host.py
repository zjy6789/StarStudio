"""Run the generated field checks against stub documents, never an installed host."""
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import tifffile
from PIL import ImageCms

from tools.field_host import generate


@pytest.fixture(scope='module')
def field(tmp_path_factory):
    folder = tmp_path_factory.mktemp('field')
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    sky = np.full((512, 640, 3), 13000, dtype=np.uint16)
    sky[100:244, :, 0] += 8500
    sky[:, 240:348, :] += 4200
    stars = np.zeros_like(sky)
    stars[6::40, 10::40] = [48000, 59000, 61500]
    for name, pixels in [('StarStudio-P0-sky', sky), ('stars', stars)]:
        tifffile.imwrite(folder/(name+'.tif'), pixels, iccprofile=profile, photometric='rgb')
    generate(folder, folder/'预演')
    return folder/'预演'


@pytest.mark.skipif(not shutil.which('node'), reason='UXP fixture checks require Node.js')
def test_field_separation_and_layered_cloud_roundtrip(field):
    script = Path(__file__).with_name('field_host.js').resolve()
    subprocess.run(['node', str(script)], cwd=field, check=True, timeout=15)


def test_field_includes_separate_rgb16_cloud_layers_and_scopes(field):
    for name in ('structure', 'texture', 'airglow-red', 'milkyway-weights', 'airglow-red-weights'):
        pixels = np.fromfile(field/(name+'.bin'), dtype='<u2').reshape(512, 640, 3)
        assert pixels.max() > pixels.min()
        if name.endswith('-weights'):
            assert np.array_equal(pixels[..., 0], pixels[..., 2])
