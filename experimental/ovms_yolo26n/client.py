#!/usr/bin/env python3
"""CLI tool to verify and benchmark on-device YOLO26n person detection via OVMS.

Examples:
    # Check server health & model metadata
    python client.py --health

    # Run person detection on an image and save annotated output
    python client.py --image bus.jpg --output outputs/bus_detected.jpg

    # Benchmark end-to-end latency over 50 iterations
    python client.py --image bus.jpg --benchmark 50

    # Run against a video file or drone RTSP stream
    python client.py --source rtsp://192.168.1.1:554/stream1 --max-frames 100
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from detector import (
    COCO_PERSON_CLASS_ID,
    OvmsYolo26PersonDetector,
    draw_detections,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="YOLO26n person detection client for OpenVINO Model Server"
    )
    parser.add_argument("--host", default="127.0.0.1", help="OVMS host (default: 127.0.0.1)")
    parser.add_argument("--rest-port", type=int, default=8000, help="OVMS REST port (default: 8000)")
    parser.add_argument("--grpc-port", type=int, default=9000, help="OVMS gRPC port (default: 9000)")
    parser.add_argument("--model", default="yolo26n", help="OVMS model name (default: yolo26n)")
    parser.add_argument(
        "--protocol",
        choices=("kserve-rest-binary", "kserve-rest", "tfs-rest", "grpc"),
        default="kserve-rest-binary",
        help="OVMS wire protocol (default: kserve-rest-binary)",
    )
    parser.add_argument("--imgsz", type=int, default=640, help="Input resolution (default: 640)")
    parser.add_argument("--conf", type=float, default=0.25, help="Confidence threshold (default: 0.25)")
    parser.add_argument(
        "--all-classes",
        action="store_true",
        help="Return all COCO classes instead of filtering to person (class 0)",
    )
    parser.add_argument("--health", action="store_true", help="Check OVMS health and model metadata")
    parser.add_argument("--image", type=Path, help="Input image path")
    parser.add_argument("--output", type=Path, help="Optional annotated output image path")
    parser.add_argument("--source", help="Video file path, RTSP URL, or webcam index")
    parser.add_argument("--max-frames", type=int, default=0, help="Stop after N frames (0 = unlimited)")
    parser.add_argument("--benchmark", type=int, default=0, help="Run N timed iterations on --image")
    parser.add_argument("--warmup", type=int, default=5, help="Warmup iterations for --benchmark")
    return parser.parse_args()


def run_benchmark(detector: OvmsYolo26PersonDetector, image: np.ndarray, runs: int, warmup: int) -> None:
    print(f"Warming up ({warmup} runs) via {detector.protocol}...")
    for _ in range(warmup):
        detector.detect(image)

    pre_ms, inf_ms, post_ms, tot_ms = [], [], [], []
    last_dets = []
    for _ in range(runs):
        dets, t = detector.detect(image)
        last_dets = dets
        pre_ms.append(t.preprocess_ms)
        inf_ms.append(t.inference_ms)
        post_ms.append(t.postprocess_ms)
        tot_ms.append(t.total_ms)

    tot = np.array(tot_ms)
    inf = np.array(inf_ms)
    print(f"\n--- Benchmark ({runs} runs, protocol={detector.protocol}) ---")
    print(f"Detections    : {len(last_dets)}")
    print(f"Preprocess    : mean={np.mean(pre_ms):.2f} ms")
    print(f"OVMS Infer    : mean={np.mean(inf):.2f} ms | p50={np.percentile(inf, 50):.2f} ms | p95={np.percentile(inf, 95):.2f} ms")
    print(f"Postprocess   : mean={np.mean(post_ms):.2f} ms")
    print(f"End-to-End    : mean={np.mean(tot):.2f} ms | p50={np.percentile(tot, 50):.2f} ms | p95={np.percentile(tot, 95):.2f} ms")
    print(f"Throughput    : {1000.0 / np.mean(tot):.1f} FPS")


def run_stream(detector: OvmsYolo26PersonDetector, source: str, max_frames: int) -> None:
    cap_src: int | str = int(source) if source.isdigit() else source
    cap = cv2.VideoCapture(cap_src)
    if not cap.isOpened():
        raise RuntimeError(f"Failed to open video source: {source}")

    frame_idx = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            frame_idx += 1
            dets, timings = detector.detect(frame)
            print(
                f"frame={frame_idx} persons={len(dets)} "
                f"infer={timings.inference_ms:.1f}ms total={timings.total_ms:.1f}ms"
            )
            if max_frames and frame_idx >= max_frames:
                break
    finally:
        cap.release()


def main() -> None:
    args = parse_args()
    detector = OvmsYolo26PersonDetector(
        host=args.host,
        rest_port=args.rest_port,
        grpc_port=args.grpc_port,
        model_name=args.model,
        protocol=args.protocol,
        input_size=args.imgsz,
        conf_threshold=args.conf,
        target_classes=None if args.all_classes else (COCO_PERSON_CLASS_ID,),
    )

    if args.health:
        ready = detector.is_ready()
        meta = detector.get_model_metadata()
        print(json.dumps({"ready": ready, "metadata": meta}, indent=2))
        if not args.image and not args.source:
            return

    if args.image:
        image = cv2.imread(str(args.image))
        if image is None:
            raise FileNotFoundError(f"Could not read image: {args.image}")
        if args.benchmark > 0:
            run_benchmark(detector, image, args.benchmark, args.warmup)
            return
        detections, timings = detector.detect(image)
        print(
            json.dumps(
                {
                    "image": str(args.image),
                    "protocol": args.protocol,
                    "timings_ms": {
                        "preprocess": round(timings.preprocess_ms, 2),
                        "inference": round(timings.inference_ms, 2),
                        "postprocess": round(timings.postprocess_ms, 2),
                        "total": round(timings.total_ms, 2),
                    },
                    "detections": [d.to_dict() for d in detections],
                },
                indent=2,
            )
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            annotated = draw_detections(image, detections)
            cv2.imwrite(str(args.output), annotated)
            print(f"Saved annotated image to {args.output}")
        return

    if args.source:
        run_stream(detector, args.source, args.max_frames)
        return

    print("Specify --health, --image <path>, or --source <video/rtsp>. Use --help for options.")


if __name__ == "__main__":
    main()
