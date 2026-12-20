#!/bin/sh
# Run with /bin/sh setup-macos.sh from the unpacked source folder.
set -eu
umask 077
cd "$(dirname "$0")"
if [ "$(uname -s)" != Darwin ] || ! command -v python3.12 >/dev/null 2>&1; then
    echo "需要 macOS 和 Python 3.12，请参阅 docs/MACOS.md。" >&2
    exit 1
fi
unset PYTHONHOME PYTHONPATH
if [ ! -e .venv ] && [ ! -L .venv ]; then
    python3.12 -m venv .venv
fi
.venv/bin/python -I -c 'import platform, sys; from pathlib import Path
if sys.version_info[:2] != (3, 12) or sys.prefix == sys.base_prefix or Path(sys.prefix).resolve() != Path(".venv").resolve() or Path(".venv").is_symlink() or "include-system-site-packages = false" not in Path(".venv/pyvenv.cfg").read_text().lower():
    sys.exit("请使用新解压的目录和独立的 Python 3.12 环境。")
print("Star Studio · macOS", platform.machine())'
.venv/bin/python -I -m pip install --only-binary=:all: -r requirements.txt
.venv/bin/python -I -m pip check
.venv/bin/python -E -s -B tools/starstudio.py doctor --json
.venv/bin/python -E -s -B tools/prepare_mac.py
echo "命令行入口为 ./dist/macos/starstudio 。仅在需要面板时，双击 dist/macos/StarStudio-Mac.ccx 安装。"
