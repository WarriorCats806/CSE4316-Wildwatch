"""Hailo step 1: parse the simplified NanoDetector ONNX into a Hailo archive (.har).

The graph is cut at the three Detect-head convolutions; box decoding and NMS are added later
by the model script (Hailo's YOLOv5 post-processing). Output: ~/hailo_build/nanodetector_parsed.har
"""
from pathlib import Path

from hailo_sdk_client import ClientRunner

ONNX = str(Path(__file__).resolve().parents[2] / "models" / "NanoDetector_YOLOv5m_v1.sim.onnx")
BUILD = Path.home() / "hailo_build"
BUILD.mkdir(exist_ok=True)
END_NODES = ["/model.24/m.0/Conv", "/model.24/m.1/Conv", "/model.24/m.2/Conv"]

runner = ClientRunner(hw_arch="hailo8")
runner.translate_onnx_model(
    ONNX, "nanodetector",
    start_node_names=["images"], end_node_names=END_NODES,
    net_input_shapes={"images": [1, 3, 640, 640]},
)
out = BUILD / "nanodetector_parsed.har"
runner.save_har(str(out))

hn = runner.get_hn_dict()
layers = hn["layers"]
outputs = [name for name, layer in layers.items() if layer["type"] == "output_layer"]
print("saved", out)
print("layers:", len(layers))
for o in outputs:
    src = layers[o]["input"][0]
    print(f"output {o} <- {src}  shape {layers[src].get('output_shapes')}  original {layers[src].get('original_names')}")
