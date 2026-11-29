#!/usr/bin/env python3
"""Convert raw YOLO26n ONNX (opset 12) into OpenVINO 2023.0-compatible IR v11.

Designed for openvino/model_server:2023.0-gpu (max opset11) on Intel GPU:
- Input  : NHWC UINT8 BGR [1, imgsz, imgsz, 3] with fused PrePostProcessor
           (BGR->RGB, UINT8->FP32, /255.0, NHWC->NCHW)
- Weights: Compressed to FP16 (~4.8 MB .bin)
- Output : Person-only sliced (1, 5, N) FP32 ([cx, cy, w, h, person_conf]) by default
           (41 KB at 320x320; unlocks both gRPC and KServe v2 REST binary/JPEG)
"""

from __future__ import annotations

import argparse
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import openvino.runtime as ov
from openvino.preprocess import ColorFormat, PrePostProcessor
from openvino.runtime import Layout, Type, opset11
from openvino.tools.mo import convert_model


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Convert YOLO26n ONNX to OpenVINO 2023.0 IR")
    parser.add_argument(
        "--onnx",
        type=Path,
        required=True,
        help="Input FP32 raw ONNX opset 12 model (shape [1, 3, H, W] -> [1, 84, N])",
    )
    parser.add_argument(
        "--output-xml",
        type=Path,
        required=True,
        help="Output OpenVINO IR .xml path (.bin is written alongside)",
    )
    parser.add_argument(
        "--person-only",
        action="store_true",
        default=True,
        help="Slice output channels 0:5 ([cx, cy, w, h, person_score]) (default: True)",
    )
    parser.add_argument(
        "--all-classes",
        action="store_true",
        help="Keep all 84 output channels instead of slicing to person-only (5 channels)",
    )
    parser.add_argument(
        "--no-fp16",
        action="store_true",
        help="Disable FP16 weight compression (keep FP32 weights)",
    )
    parser.add_argument(
        "--verify-image",
        type=Path,
        default=None,
        help="Optional image path (e.g. bus.jpg) to sanity-check IR detections on CPU",
    )
    return parser.parse_args()


def slice_person_output(model: ov.Model) -> ov.Model:
    """Slice model output (1, 84, N) -> (1, 5, N) keeping [cx, cy, w, h, person_score]."""
    orig_out = model.output(0)
    out_node = orig_out.get_node().input_value(0)
    out_name = orig_out.get_any_name()

    start = opset11.constant(np.array([0], dtype=np.int64))
    stop = opset11.constant(np.array([5], dtype=np.int64))
    step = opset11.constant(np.array([1], dtype=np.int64))
    axes = opset11.constant(np.array([1], dtype=np.int64))
    sliced = opset11.slice(out_node, start, stop, step, axes, name="person_only_slice")
    sliced.output(0).tensor.set_names({out_name})

    new_result = opset11.result(sliced, name=f"{out_name}_result")
    return ov.Model([new_result], model.get_parameters(), model.get_friendly_name())


def attach_nhwc_u8_bgr_preprocess(model: ov.Model) -> ov.Model:
    """Fuse NHWC UINT8 BGR -> RGB -> float -> /255.0 -> NCHW into the IR, and ensure FP32 output."""
    ppp = PrePostProcessor(model)
    inp = ppp.input(0)
    model_in_type = model.input(0).get_element_type()
    inp.tensor().set_element_type(Type.u8).set_layout(Layout("NHWC")).set_color_format(
        ColorFormat.BGR
    )
    inp.preprocess().convert_color(ColorFormat.RGB).convert_element_type(model_in_type).scale(255.0)
    inp.model().set_layout(Layout("NCHW"))
    ppp.output(0).tensor().set_element_type(Type.f32)
    return ppp.build()


def check_ir_opsets(xml_path: Path, max_opset: int = 11) -> tuple[str, list[str]]:
    tree = ET.parse(xml_path)
    root = tree.getroot()
    ir_version = root.attrib.get("version", "unknown")
    opsets: set[str] = set()
    unsupported: list[str] = []
    for layer in root.findall("./layers/layer"):
        ver = layer.attrib.get("version", "")
        opsets.add(ver)
        m = re.match(r"opset(\d+)$", ver)
        if m and int(m.group(1)) > max_opset:
            unsupported.append(f"{layer.attrib.get('type')}({ver})")
    print(f"IR version : {ir_version}")
    print(f"Opsets used: {sorted(opsets)}")
    if unsupported:
        raise RuntimeError(f"Found unsupported opsets > opset{max_opset}: {unsupported[:10]}")
    return ir_version, sorted(opsets)


def verify_with_image(xml_path: Path, image_path: Path) -> None:
    import cv2

    core = ov.Core()
    model = core.read_model(str(xml_path))
    compiled = core.compile_model(model, "CPU")
    inp_shape = list(model.input(0).shape)
    imgsz = int(inp_shape[1])

    img = cv2.imread(str(image_path))
    if img is None:
        raise FileNotFoundError(image_path)
    orig_h, orig_w = img.shape[:2]
    scale = min(imgsz / orig_h, imgsz / orig_w)
    nw, nh = int(round(orig_w * scale)), int(round(orig_h * scale))
    pw, ph = (imgsz - nw) / 2.0, (imgsz - nh) / 2.0
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    padded = cv2.copyMakeBorder(
        resized,
        int(round(ph - 0.1)),
        int(round(ph + 0.1)),
        int(round(pw - 0.1)),
        int(round(pw + 0.1)),
        cv2.BORDER_CONSTANT,
        value=(114, 114, 114),
    )
    tensor = np.ascontiguousarray(padded[None, ...], dtype=np.uint8)
    out = compiled([tensor])[compiled.output(0)]
    arr = out[0].T  # (2100, C)
    scores = arr[:, 4] if arr.shape[1] == 5 else arr[:, 4]
    hits = scores[scores >= 0.25]
    print(f"Local OV 2023.0 CPU check ({image_path.name}): output={out.shape} dtype={out.dtype}")
    print(f"  Raw anchors with person score >= 0.25: {len(hits)}, max_score={float(scores.max()):.4f}")


def main() -> None:
    args = parse_args()
    args.output_xml.parent.mkdir(parents=True, exist_ok=True)

    print(f"Converting {args.onnx} with OpenVINO {ov.get_version()}...")
    model = convert_model(str(args.onnx), compress_to_fp16=not args.no_fp16)

    if not args.all_classes:
        model = slice_person_output(model)

    model = attach_nhwc_u8_bgr_preprocess(model)

    ov.serialize(model, str(args.output_xml))
    bin_path = args.output_xml.with_suffix(".bin")
    print(f"\nSaved IR:\n  XML: {args.output_xml} ({args.output_xml.stat().st_size:,} bytes)")
    print(f"  BIN: {bin_path} ({bin_path.stat().st_size:,} bytes)")

    for inp in model.inputs:
        print(f"Input  : {inp.get_any_name()!r} shape={inp.partial_shape} dtype={inp.get_element_type()}")
    for out in model.outputs:
        print(f"Output : {out.get_any_name()!r} shape={out.partial_shape} dtype={out.get_element_type()}")

    check_ir_opsets(args.output_xml, max_opset=11)

    if args.verify_image:
        verify_with_image(args.output_xml, args.verify_image)


if __name__ == "__main__":
    main()
