#!/usr/bin/env python3
"""CLI tool to verify and benchmark YOLOv8n person detection on GPU-backed OVMS.

Examples:
    # Check server health, config, and model metadata
    python client.py --health

    # Run person detection on an image and save annotated output
    python client.py --image assets/bus.jpg --output docs/bus_detected.jpg

    # Benchmark a single protocol
    python client.py --image assets/bus.jpg --protocol kserve-grpc --benchmark 30

    # Benchmark all input/output formats & wire protocols
    python client.py --image assets/bus.jpg --benchmark-all 20 --warmup 5
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path

import cv2
import numpy as np

from detector import (
    ALL_PROTOCOLS,
    COCO_PERSON_CLASS_ID,
    OvmsYolov8PersonDetector,
    draw_detections,
)


@dataclass
class BenchmarkRow:
    protocol: str
    input_dtype: str
    status: str
    error: str | None = None
    runs: int = 0
    detections: int = 0
    request_kb: float = 0.0
    response_kb: float = 0.0
    preprocess_ms: float = 0.0
    serialize_ms: float = 0.0
    roundtrip_ms: float = 0.0
    deserialize_ms: float = 0.0
    postprocess_ms: float = 0.0
    total_mean_ms: float = 0.0
    total_p50_ms: float = 0.0
    total_p95_ms: float = 0.0
    fps: float = 0.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="YOLOv8n GPU person detection client & I/O benchmark for OVMS"
    )
    parser.add_argument("--host", default="192.168.20.210", help="OVMS host (default: 192.168.20.210)")
    parser.add_argument("--rest-port", type=int, default=8000, help="OVMS REST port (default: 8000)")
    parser.add_argument("--grpc-port", type=int, default=9000, help="OVMS gRPC port (default: 9000)")
    parser.add_argument("--model", default="yolov8n", help="OVMS model name (default: yolov8n)")
    parser.add_argument(
        "--protocol",
        choices=ALL_PROTOCOLS,
        default="kserve-grpc",
        help="OVMS wire & I/O format (default: kserve-grpc)",
    )
    parser.add_argument("--imgsz", type=int, default=None, help="Input size override (default: from metadata)")
    parser.add_argument(
        "--input-dtype",
        choices=("FP16", "FP32", "UINT8"),
        default=None,
        help="Input tensor dtype override (default: from metadata)",
    )
    parser.add_argument("--conf", type=float, default=0.25, help="Confidence threshold (default: 0.25)")
    parser.add_argument("--iou", type=float, default=0.45, help="NMS IoU threshold (default: 0.45)")
    parser.add_argument(
        "--all-classes",
        action="store_true",
        help="Return all COCO classes instead of filtering to person (class 0)",
    )
    parser.add_argument("--health", action="store_true", help="Check OVMS health, config, and metadata")
    parser.add_argument("--image", type=Path, help="Input image path")
    parser.add_argument("--output", type=Path, help="Optional annotated output image path")
    parser.add_argument("--benchmark", type=int, default=0, help="Run N timed iterations on --image")
    parser.add_argument(
        "--benchmark-all",
        type=int,
        default=0,
        help="Benchmark all input/output formats for N timed iterations each",
    )
    parser.add_argument(
        "--json-runs",
        type=int,
        default=5,
        help="Cap iterations for slow JSON-input formats during --benchmark-all (default: 5)",
    )
    parser.add_argument("--warmup", type=int, default=5, help="Warmup iterations (default: 5)")
    parser.add_argument("--json-out", type=Path, help="Optional JSON file to save benchmark results")
    return parser.parse_args()


def benchmark_single(
    detector: OvmsYolov8PersonDetector,
    image: np.ndarray,
    runs: int,
    warmup: int,
) -> BenchmarkRow:
    dtype_label = detector._explicit_input_dtype or "auto"
    try:
        detector._ensure_metadata()
        dtype_label = detector._input_dtype or dtype_label
        for _ in range(warmup):
            detector.detect(image)

        pre, ser, rtt, deser, post, tot = [], [], [], [], [], []
        req_b, resp_b = 0, 0
        last_dets = []
        for _ in range(runs):
            dets, t = detector.detect(image)
            last_dets = dets
            pre.append(t.preprocess_ms)
            ser.append(t.serialize_ms)
            rtt.append(t.roundtrip_ms)
            deser.append(t.deserialize_ms)
            post.append(t.postprocess_ms)
            tot.append(t.total_ms)
            req_b = t.request_bytes
            resp_b = t.response_bytes

        tot_arr = np.array(tot)
        mean_tot = float(np.mean(tot_arr))
        return BenchmarkRow(
            protocol=detector.protocol,
            input_dtype=dtype_label,
            status="OK",
            runs=runs,
            detections=len(last_dets),
            request_kb=round(req_b / 1024.0, 1),
            response_kb=round(resp_b / 1024.0, 1),
            preprocess_ms=round(float(np.mean(pre)), 2),
            serialize_ms=round(float(np.mean(ser)), 2),
            roundtrip_ms=round(float(np.mean(rtt)), 2),
            deserialize_ms=round(float(np.mean(deser)), 2),
            postprocess_ms=round(float(np.mean(post)), 2),
            total_mean_ms=round(mean_tot, 2),
            total_p50_ms=round(float(np.percentile(tot_arr, 50)), 2),
            total_p95_ms=round(float(np.percentile(tot_arr, 95)), 2),
            fps=round(1000.0 / mean_tot, 1) if mean_tot > 0 else 0.0,
        )
    except Exception as exc:
        err_msg = str(exc)
        if hasattr(exc, "response") and getattr(exc, "response") is not None:
            resp = getattr(exc, "response")
            err_msg = f"HTTP {resp.status_code}: {resp.text.strip()[:200]}"
        return BenchmarkRow(
            protocol=detector.protocol,
            input_dtype=dtype_label,
            status="UNSUPPORTED",
            error=err_msg,
        )


def print_markdown_table(rows: list[BenchmarkRow]) -> None:
    print(
        "\n| Format / Protocol | Dtype | Status | Req KB | Resp KB | "
        "Pre (ms) | Ser (ms) | Net+GPU (ms) | Deser (ms) | Post (ms) | "
        "E2E Mean (ms) | p50 / p95 (ms) | FPS | Persons |"
    )
    print("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|")
    for r in rows:
        if r.status != "OK":
            short_err = (r.error or "error").replace("\n", " ")[:70]
            print(
                f"| `{r.protocol}` | {r.input_dtype} | {r.status} | - | - | "
                f"- | - | - | - | - | - | {short_err} | - | - |"
            )
            continue
        print(
            f"| `{r.protocol}` | {r.input_dtype} | {r.status} | "
            f"{r.request_kb:.1f} | {r.response_kb:.1f} | "
            f"{r.preprocess_ms:.2f} | {r.serialize_ms:.2f} | {r.roundtrip_ms:.2f} | "
            f"{r.deserialize_ms:.2f} | {r.postprocess_ms:.2f} | "
            f"**{r.total_mean_ms:.2f}** | {r.total_p50_ms:.2f} / {r.total_p95_ms:.2f} | "
            f"**{r.fps:.1f}** | {r.detections} |"
        )


def main() -> None:
    args = parse_args()
    target_classes = None if args.all_classes else (COCO_PERSON_CLASS_ID,)

    detector = OvmsYolov8PersonDetector(
        host=args.host,
        rest_port=args.rest_port,
        grpc_port=args.grpc_port,
        model_name=args.model,
        protocol=args.protocol,
        input_size=args.imgsz,
        input_dtype=args.input_dtype,
        conf_threshold=args.conf,
        iou_threshold=args.iou,
        target_classes=target_classes,
    )

    if args.health:
        ready = detector.is_ready()
        config = detector.get_config_status()
        meta = detector.get_model_metadata()
        print(json.dumps({"ready": ready, "config": config, "metadata": meta}, indent=2))
        if not args.image:
            return

    if not args.image:
        print("Specify --health or --image <path>. Use --help for options.")
        return

    image = cv2.imread(str(args.image))
    if image is None:
        raise FileNotFoundError(f"Could not read image: {args.image}")

    if args.benchmark_all > 0:
        rows: list[BenchmarkRow] = []
        # Test all wire/IO formats with model-native dtype + FP32 dtype probe on binary REST
        matrix: list[tuple[str, str | None]] = [(p, None) for p in ALL_PROTOCOLS]
        matrix.append(("kserve-rest-bin-bin", "FP32"))

        slow_json_inputs = {"kserve-rest-json-bin", "kserve-rest-json-json", "tfs-rest-inputs", "tfs-rest-instances"}
        for proto, dtype_override in matrix:
            runs = min(args.benchmark_all, args.json_runs) if proto in slow_json_inputs else args.benchmark_all
            warmup = min(args.warmup, 2) if proto in slow_json_inputs else args.warmup
            label = f"{proto} ({dtype_override or 'native'})"
            print(f"Benchmarking {label} [warmup={warmup}, runs={runs}]...", flush=True)
            d = OvmsYolov8PersonDetector(
                host=args.host,
                rest_port=args.rest_port,
                grpc_port=args.grpc_port,
                model_name=args.model,
                protocol=proto,
                input_size=args.imgsz,
                input_dtype=dtype_override,
                conf_threshold=args.conf,
                iou_threshold=args.iou,
                target_classes=target_classes,
            )
            row = benchmark_single(d, image, runs=runs, warmup=warmup)
            rows.append(row)

        print_markdown_table(rows)
        if args.json_out:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps([asdict(r) for r in rows], indent=2))
            print(f"\nSaved JSON results to {args.json_out}")
        return

    if args.benchmark > 0:
        row = benchmark_single(detector, image, runs=args.benchmark, warmup=args.warmup)
        print_markdown_table([row])
        return

    detections, timings = detector.detect(image)
    print(
        json.dumps(
            {
                "image": str(args.image),
                "host": args.host,
                "model": args.model,
                "protocol": args.protocol,
                "input_dtype": detector._input_dtype,
                "input_size": detector.input_size,
                "payload_bytes": {
                    "request": timings.request_bytes,
                    "response": timings.response_bytes,
                },
                "timings_ms": {
                    "preprocess": round(timings.preprocess_ms, 2),
                    "serialize": round(timings.serialize_ms, 2),
                    "roundtrip_gpu": round(timings.roundtrip_ms, 2),
                    "deserialize": round(timings.deserialize_ms, 2),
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


if __name__ == "__main__":
    main()
