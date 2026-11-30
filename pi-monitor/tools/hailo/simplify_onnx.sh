#!/bin/bash
# Simplify the exported NanoDetector ONNX with onnx-simplifier from the Hailo compiler venv.
# Writes a new file next to the original; the original export is left unchanged.
set -euo pipefail
M="$(cd "$(dirname "$0")/../.." && pwd)/models"
cd ~  # keep tool logs out of the project folder (after M is set)
IN=$M/NanoDetector_YOLOv5m_v1.onnx
OUT=$M/NanoDetector_YOLOv5m_v1.sim.onnx
[ -e "$OUT" ] && { echo "$OUT already exists - not overwriting"; exit 1; }
~/hailo_dfc_venv/bin/python -m onnxsim "$IN" "$OUT" 2>&1 | grep -vE "^\s*$" | tail -25
~/hailo_dfc_venv/bin/python - "$IN" "$OUT" <<'EOF'
import sys, onnx
for path in sys.argv[1:]:
    m = onnx.load(path)
    onnx.checker.check_model(m)
    ins = [(i.name, [d.dim_value for d in i.type.tensor_type.shape.dim]) for i in m.graph.input]
    outs = [(o.name, [d.dim_value for d in o.type.tensor_type.shape.dim]) for o in m.graph.output]
    print(path.split("/")[-1], "| opset", m.opset_import[0].version, "| nodes", len(m.graph.node), "| in", ins, "| out", outs)
EOF
