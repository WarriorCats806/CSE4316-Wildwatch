#!/bin/bash
# Create ~/hailo_dfc_venv and install the Hailo Dataflow Compiler 3.33.0 + HailoRT 4.23.0 wheels into it.
# Usage: bash install_dfc.sh /mnt/c/Users/<you>/Downloads
# Everything is logged to ~/hailo_dfc_install.log. Touches nothing outside ~/hailo_dfc_venv.
set -euo pipefail
LOG=~/hailo_dfc_install.log
exec > >(tee "$LOG") 2>&1
DL=${1:?usage: install_dfc.sh <folder with the two Hailo .whl files>}
DFC=$DL/hailo_dataflow_compiler-3.33.0-py3-none-linux_x86_64.whl
RT=$DL/hailort-4.23.0-cp310-cp310-linux_x86_64.whl
echo "start: $(date)"
if [ -e ~/hailo_dfc_venv ]; then echo "~/hailo_dfc_venv already exists - not touching it"; exit 1; fi
python3.10 -m venv ~/hailo_dfc_venv
~/hailo_dfc_venv/bin/python -m pip install --upgrade --quiet pip wheel setuptools
~/hailo_dfc_venv/bin/python -m pip install --progress-bar off "$RT" "$DFC"
echo "--- check:"
~/hailo_dfc_venv/bin/pip check || true
~/hailo_dfc_venv/bin/hailo --version || true
du -sh ~/hailo_dfc_venv
echo "end: $(date)"
