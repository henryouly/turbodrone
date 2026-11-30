#!/usr/bin/env python3
"""Export Ultralytics YOLO26n to OpenVINO IR or ONNX for OpenVINO Model Server (OVMS).

Places the exported model in the OVMS versioned repository layout:
    models/<model_name>/<version>/

Examples:
    # Export YOLO26n to OpenVINO IR (FP32)
    python export_model.py --format openvino

    # Export YOLO26n to OpenVINO IR (FP16, recommended for Intel GPU)
    python export_model.py --format openvino --half

    # Export YOLO26n to ONNX (opset 12 for maximum compatibility with OVMS 2023.0)
    python export_model.py --format onnx --opset 12
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export YOLO26n for OpenVINO Model Server (OVMS)"
    )
    parser.add_argument(
        "--weights",
        default="yolo26n.pt",
        help="Ultralytics weights name or local .pt path (default: yolo26n.pt)",
    )
    parser.add_argument(
        "--format",
        choices=("onnx", "openvino"),
        default="onnx",
        help="Target export format (default: onnx, required for OVMS 2023.0-gpu; use openvino for OVMS 2024+)",
    )
    parser.add_argument(
        "--imgsz",
        type=int,
        default=640,
        help="Square input resolution (default: 640)",
    )
    parser.add_argument(
        "--half",
        action="store_true",
        help="Export FP16 weights (recommended for Intel GPU)",
    )
    parser.add_argument(
        "--int8",
        action="store_true",
        help="Export INT8 quantized model (OpenVINO only; requires calibration data)",
    )
    parser.add_argument(
        "--no-nms",
        action="store_true",
        help="Disable embedded end-to-end postprocessing (outputs raw (1, 84, 8400) tensor instead of (1, 300, 6))",
    )
    parser.add_argument(
        "--opset",
        type=int,
        default=12,
        help="ONNX opset version (default: 12 for OVMS 2023.0 compatibility)",
    )
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "models",
        help="OVMS models root directory (default: ./models)",
    )
    parser.add_argument(
        "--model-name",
        default="yolo26n",
        help="OVMS model name under --models-dir (default: yolo26n)",
    )
    parser.add_argument(
        "--version",
        type=int,
        default=1,
        help="OVMS numeric model version directory (default: 1)",
    )
    return parser.parse_args()


def clean_version_dir(version_dir: Path) -> None:
    if version_dir.exists():
        shutil.rmtree(version_dir)
    version_dir.mkdir(parents=True, exist_ok=True)


def inspect_openvino_model(model_path: Path) -> None:
    try:
        import openvino as ov
    except ImportError:
        return

    core = ov.Core()
    ov_model = core.read_model(str(model_path))
    print("\n--- OpenVINO Model Inspection ---")
    print(f"Model path : {model_path}")
    for inp in ov_model.inputs:
        name = next(iter(inp.get_names()), inp.node.friendly_name)
        print(
            f"Input      : name={name!r} "
            f"shape={inp.partial_shape} dtype={inp.get_element_type()}"
        )
    for out in ov_model.outputs:
        name = next(iter(out.get_names()), out.node.friendly_name)
        print(
            f"Output     : name={name!r} "
            f"shape={out.partial_shape} dtype={out.get_element_type()}"
        )


def main() -> None:
    args = parse_args()
    from ultralytics import YOLO

    version_dir = args.models_dir / args.model_name / str(args.version)
    clean_version_dir(version_dir)

    print(f"Loading weights: {args.weights}")
    model = YOLO(args.weights)

    export_kwargs: dict = {
        "format": args.format,
        "imgsz": args.imgsz,
        "half": args.half,
        "dynamic": False,
        "nms": not args.no_nms,
    }
    if args.format == "openvino":
        export_kwargs["int8"] = args.int8
    elif args.format == "onnx":
        export_kwargs["simplify"] = False
        if args.opset is not None:
            export_kwargs["opset"] = args.opset

    print(f"Exporting with options: {export_kwargs}")
    exported_path = Path(model.export(**export_kwargs))

    if args.format == "openvino":
        # Ultralytics returns the *_openvino_model directory containing .xml/.bin/metadata.yaml
        xml_files = list(exported_path.glob("*.xml"))
        bin_files = list(exported_path.glob("*.bin"))
        if not xml_files or not bin_files:
            raise RuntimeError(f"Expected .xml and .bin in {exported_path}")
        dst_xml = version_dir / f"{args.model_name}.xml"
        dst_bin = version_dir / f"{args.model_name}.bin"
        shutil.copy2(xml_files[0], dst_xml)
        shutil.copy2(bin_files[0], dst_bin)
        meta = exported_path / "metadata.yaml"
        if meta.exists():
            shutil.copy2(meta, version_dir / "metadata.yaml")
        print(f"\nCopied OpenVINO IR to:\n  {dst_xml}\n  {dst_bin}")
        inspect_openvino_model(dst_xml)
    else:
        dst_onnx = version_dir / f"{args.model_name}.onnx"
        shutil.copy2(exported_path, dst_onnx)
        print(f"\nCopied ONNX model to:\n  {dst_onnx}")
        inspect_openvino_model(dst_onnx)


if __name__ == "__main__":
    main()
