"""Keep caller-relative paths when launched from another working directory."""
from pathlib import Path
import runpy
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
runpy.run_module('backend.cli', run_name='__main__')
