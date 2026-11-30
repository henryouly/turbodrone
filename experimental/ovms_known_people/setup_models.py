#!/usr/bin/env python3
"""Prepare all 4 models for the OVMS Known People Recognition prototype.

Models prepared under ./models/<name>/1/:
  1. yolo26n       - Ultralytics YOLO26n ONNX opset 12 end-to-end (1, 300, 6)
  2. scrfd_500m    - InsightFace buffalo_sc SCRFD-500MF face + 5-landmark detector
  3. arcface_mbf   - InsightFace buffalo_sc MobileFaceNet WebFace600K 512-D embedder
  4. person_reid   - OpenVINO OMZ person-reidentification-retail-0287 (OSNet-LCT 256-D)

All 4 models are compatible with openvino/model_server:2023.0-gpu.
"""

from __future__ import annotations

import argparse
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

BUFFALO_SC_URL = (
    "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_sc.zip"
)
OMZ_REID_BASE = (
    "https://storage.openvinotoolkit.org/repositories/open_model_zoo/2022.3/"
    "models_bin/1/person-reidentification-retail-0287"
)


def download_file(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {url} -> {dst}")
    req = urllib.request.Request(url, headers={"User-Agent": "turbodrone-ovms-setup/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, dst.open("wb") as fh:
        shutil.copyfileobj(resp, fh)


def prepare_yolo26n(models_dir: Path, weights: str, imgsz: int, force: bool) -> None:
    dst = models_dir / "yolo26n" / "1" / "yolo26n.onnx"
    if dst.exists() and not force:
        print(f"[skip] {dst} already exists")
        return

    dst.parent.mkdir(parents=True, exist_ok=True)

    # Reuse existing exported model from experimental/ovms_yolo26n if present and imgsz==640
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
        return

    from ultralytics import YOLO

    model = YOLO(weights)
    exported = Path(
        model.export(
            format="onnx",
            imgsz=imgsz,
            opset=12,
            dynamic=False,
            simplify=False,
            nms=True,
        )
    )
    shutil.copy2(exported, dst)
    print(f"[ok] Exported YOLO26n ONNX -> {dst}")


def prepare_buffalo_sc(models_dir: Path, force: bool) -> None:
    scrfd_dst = models_dir / "scrfd_500m" / "1" / "det_500m.onnx"
    arcface_dst = models_dir / "arcface_mbf" / "1" / "w600k_mbf.onnx"
    if scrfd_dst.exists() and arcface_dst.exists() and not force:
        print(f"[skip] {scrfd_dst} and {arcface_dst} already exist")
        return

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        zip_path = tmp / "buffalo_sc.zip"
        download_file(BUFFALO_SC_URL, zip_path)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(tmp / "extracted")

        extracted_root = tmp / "extracted"
        det_matches = list(extracted_root.rglob("det_500m.onnx"))
        rec_matches = list(extracted_root.rglob("w600k_mbf.onnx"))
        if not det_matches or not rec_matches:
            raise RuntimeError("buffalo_sc.zip did not contain det_500m.onnx and w600k_mbf.onnx")

        scrfd_dst.parent.mkdir(parents=True, exist_ok=True)
        arcface_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(det_matches[0], scrfd_dst)
        shutil.copy2(rec_matches[0], arcface_dst)
        print(f"[ok] Installed SCRFD-500MF -> {scrfd_dst}")
        print(f"[ok] Installed ArcFace MBF -> {arcface_dst}")


def prepare_person_reid(models_dir: Path, precision: str, force: bool) -> None:
    reid_dir = models_dir / "person_reid" / "1"
    xml_dst = reid_dir / "person-reidentification-retail-0287.xml"
    bin_dst = reid_dir / "person-reidentification-retail-0287.bin"
    if xml_dst.exists() and bin_dst.exists() and not force:
        print(f"[skip] {xml_dst} already exists")
        return

    download_file(
        f"{OMZ_REID_BASE}/{precision}/person-reidentification-retail-0287.xml", xml_dst
    )
    download_file(
        f"{OMZ_REID_BASE}/{precision}/person-reidentification-retail-0287.bin", bin_dst
    )
    print(f"[ok] Installed person-reidentification-retail-0287 ({precision}) -> {reid_dir}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Setup all OVMS models for Known People Recognition")
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "models",
        help="OVMS models directory (default: ./models)",
    )
    parser.add_argument("--yolo-weights", default="yolo26n.pt", help="YOLO26 weights (default: yolo26n.pt)")
    parser.add_argument("--yolo-imgsz", type=int, default=640, help="YOLO input size (default: 640)")
    parser.add_argument(
        "--reid-precision",
        choices=("FP32", "FP16"),
        default="FP32",
        help="OMZ person Re-ID precision (default: FP32)",
    )
    parser.add_argument("--force", action="store_true", help="Re-download / re-export existing models")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    prepare_yolo26n(args.models_dir, args.yolo_weights, args.yolo_imgsz, args.force)
    prepare_buffalo_sc(args.models_dir, args.force)
    prepare_person_reid(args.models_dir, args.reid_precision, args.force)
    print("\nAll 4 models prepared successfully under:", args.models_dir)


if __name__ == "__main__":
    main()
