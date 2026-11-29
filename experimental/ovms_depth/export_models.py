#!/usr/bin/env python3
"""Export YOLO26n-depth (metric monocular depth) and YOLO26n (person detection) for OVMS 2023.0-gpu.

Examples:
    # Default: export yolo26n-depth at 512x512 + reuse/export yolo26n at 640x640
    python export_models.py

    # Export depth at native 768x768 resolution (higher accuracy, slower)
    python export_models.py --depth-imgsz 768

    # Export depth at fast 384x384 resolution (faster for drone obstacle avoidance)
    python export_models.py --depth-imgsz 384
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export YOLO26n-depth + YOLO26n for OVMS")
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "models",
        help="OVMS models root directory (default: ./models)",
    )
    parser.add_argument(
        "--depth-weights",
        default="yolo26n-depth.pt",
        help="YOLO26 depth weights (default: yolo26n-depth.pt)",
    )
    parser.add_argument(
        "--depth-imgsz",
        type=int,
        default=512,
        help="Depth model square resolution (default: 512; trained at 768, multiples of 32)",
    )
    parser.add_argument(
        "--det-weights",
        default="yolo26n.pt",
        help="YOLO26 detection weights (default: yolo26n.pt)",
    )
    parser.add_argument("--det-imgsz", type=int, default=640, help="Detector resolution (default: 640)")
    parser.add_argument("--opset", type=int, default=12, help="ONNX opset (default: 12 for OVMS 2023.0)")
    parser.add_argument("--skip-det", action="store_true", help="Only export depth model")
    parser.add_argument("--force", action="store_true", help="Re-export even if target exists")
    return parser.parse_args()


def export_depth(models_dir: Path, weights: str, imgsz: int, opset: int, force: bool) -> Path:
    dst = models_dir / "yolo26n_depth" / "1" / "yolo26n-depth.onnx"
    if dst.exists() and not force:
        print(f"[skip] {dst} already exists")
        return dst

    from ultralytics import YOLO

    dst.parent.mkdir(parents=True, exist_ok=True)
    model = YOLO(weights)
    exported = Path(
        model.export(
            format="onnx",
            imgsz=imgsz,
            opset=opset,
            dynamic=False,
            simplify=False,
        )
    )
    shutil.copy2(exported, dst)
    print(f"[ok] Exported {weights} ({imgsz}x{imgsz}, opset {opset}) -> {dst}")
    return dst


def export_detector(models_dir: Path, weights: str, imgsz: int, opset: int, force: bool) -> Path:
    dst = models_dir / "yolo26n" / "1" / "yolo26n.onnx"
    if dst.exists() and not force:
        print(f"[skip] {dst} already exists")
        return dst

    dst.parent.mkdir(parents=True, exist_ok=True)
    sibling = (
        Path(__file__).resolve().parent.parent
        / "ovms_yolo26n"
        / "models"
        / "yolo26n"
        / "1"
        / "yolo26n.onnx"
    )
    if sibling.exists() and imgsz == 640 and weights == "yolo26n.pt" and not force:
        shutil.copy2(sibling, dst)
        print(f"[reuse] Copied {sibling} -> {dst}")
        return dst

    from ultralytics import YOLO

    model = YOLO(weights)
    exported = Path(
        model.export(
            format="onnx",
            imgsz=imgsz,
            opset=opset,
            dynamic=False,
            simplify=False,
            nms=True,
        )
    )
    shutil.copy2(exported, dst)
    print(f"[ok] Exported {weights} ({imgsz}x{imgsz}, opset {opset}) -> {dst}")
    return dst


def main() -> None:
    args = parse_args()
    export_depth(args.models_dir, args.depth_weights, args.depth_imgsz, args.opset, args.force)
    if not args.skip_det:
        export_detector(args.models_dir, args.det_weights, args.det_imgsz, args.opset, args.force)


if __name__ == "__main__":
    main()
