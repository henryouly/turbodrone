#!/usr/bin/env python3
"""CLI for the OVMS Monocular Metric Depth Estimation experiment (YOLO26n-depth).

Examples:
    python cli.py health
    python cli.py estimate --image bus.jpg --output outputs/bus_depth.jpg
    python cli.py fuse --image bus.jpg --output outputs/bus_fused_depth.jpg
    python cli.py compare-pytorch --image bus.jpg --weights yolo26n-depth.pt
    python cli.py benchmark --image bus.jpg --runs 15
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from depth_estimator import (
    OvmsDepthClient,
    analyze_obstacle_zones,
    render_depth_panel,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="OVMS YOLO26n-depth Metric Depth Estimation CLI")
    parser.add_argument("--host", default="192.168.20.210", help="OVMS host (default: 192.168.20.210)")
    parser.add_argument("--rest-port", type=int, default=8000, help="OVMS REST port (default: 8000)")
    parser.add_argument("--grpc-port", type=int, default=9000, help="OVMS gRPC port (default: 9000)")
    parser.add_argument("--depth-model", default="yolo26n_depth_320", help="OVMS depth model name")
    parser.add_argument("--det-model", default="yolo26n", help="OVMS person detector model name")
    parser.add_argument(
        "--protocol",
        choices=("kserve-rest-jpeg", "kserve-rest-bin-bin", "kserve-grpc-deflate", "kserve-grpc"),
        default="kserve-rest-jpeg",
        help="OVMS wire protocol (default: kserve-rest-jpeg)",
    )
    parser.add_argument("--danger-m", type=float, default=1.5, help="Obstacle BLOCKED threshold in meters")
    parser.add_argument("--caution-m", type=float, default=3.0, help="Obstacle CAUTION threshold in meters")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="Check OVMS readiness and metadata for depth & detection models")

    p_est = sub.add_parser("estimate", help="Run standalone metric depth estimation + obstacle zones")
    p_est.add_argument("--image", type=Path, required=True)
    p_est.add_argument("--output", type=Path)

    p_fuse = sub.add_parser("fuse", help="Run fused YOLO26n person detection + metric depth in meters")
    p_fuse.add_argument("--image", type=Path, required=True)
    p_fuse.add_argument("--output", type=Path)
    p_fuse.add_argument("--conf", type=float, default=0.30)

    p_cmp = sub.add_parser("compare-pytorch", help="Verify OVMS ONNX depth parity vs Ultralytics PyTorch")
    p_cmp.add_argument("--image", type=Path, required=True)
    p_cmp.add_argument("--weights", default="yolo26n-depth.pt")

    p_bench = sub.add_parser("benchmark", help="Benchmark standalone depth and fused depth+detection")
    p_bench.add_argument("--image", type=Path, required=True)
    p_bench.add_argument("--runs", type=int, default=15)
    p_bench.add_argument("--warmup", type=int, default=3)
    p_bench.add_argument("--with-person", action="store_true", help="Also time YOLO26n person fusion")

    return parser


def main() -> None:
    args = build_parser().parse_args()
    client = OvmsDepthClient(
        host=args.host,
        rest_port=args.rest_port,
        grpc_port=args.grpc_port,
        depth_model=args.depth_model,
        det_model=args.det_model,
        protocol=args.protocol,
    )

    if args.command == "health":
        out = {
            "server_ready": client.is_ready(),
            args.depth_model: client.get_metadata(args.depth_model),
            args.det_model: client.get_metadata(args.det_model),
        }
        print(json.dumps(out, indent=2))
        return

    img = cv2.imread(str(args.image))
    if img is None:
        raise FileNotFoundError(f"Could not read image: {args.image}")

    if args.command == "estimate":
        depth_map, timings = client.estimate_depth(img)
        obstacle = analyze_obstacle_zones(depth_map, danger_m=args.danger_m, caution_m=args.caution_m)
        print(
            json.dumps(
                {
                    "image": str(args.image),
                    "depth_stats_m": {
                        "min": round(float(np.min(depth_map)), 2),
                        "p10": round(float(np.percentile(depth_map, 10)), 2),
                        "median": round(float(np.median(depth_map)), 2),
                        "max": round(float(np.max(depth_map)), 2),
                    },
                    "obstacle_clearance": obstacle.to_dict(),
                    "timings": timings.to_dict(),
                },
                indent=2,
            )
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            panel = render_depth_panel(img, depth_map, obstacle=obstacle)
            cv2.imwrite(str(args.output), panel)
            print(f"Saved depth panel to {args.output}")
        return

    if args.command == "fuse":
        depth_map, d_timings = client.estimate_depth(img)
        persons, det_ms = client.detect_persons_with_depth(img, depth_map, conf_threshold=args.conf)
        obstacle = analyze_obstacle_zones(depth_map, danger_m=args.danger_m, caution_m=args.caution_m)
        print(
            json.dumps(
                {
                    "image": str(args.image),
                    "depth_stats_m": {
                        "min": round(float(np.min(depth_map)), 2),
                        "median": round(float(np.median(depth_map)), 2),
                        "max": round(float(np.max(depth_map)), 2),
                    },
                    "persons": [p.to_dict() for p in persons],
                    "obstacle_clearance": obstacle.to_dict(),
                    "timings_ms": {
                        "depth_total": round(d_timings.total_ms, 2),
                        "depth_infer": round(d_timings.inference_ms, 2),
                        "person_det": round(det_ms, 2),
                        "fused_total": round(d_timings.total_ms + det_ms, 2),
                    },
                },
                indent=2,
            )
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            panel = render_depth_panel(img, depth_map, obstacle=obstacle, persons=persons)
            cv2.imwrite(str(args.output), panel)
            print(f"Saved fused RGB+Depth panel to {args.output}")
        return

    if args.command == "compare-pytorch":
        from ultralytics import YOLO

        meta = client.get_metadata(args.depth_model)
        imgsz, _, _, _ = client._input_spec(meta)

        ovms_depth, timings = client.estimate_depth(img)
        pt_model = YOLO(args.weights)
        pt_res = pt_model(img, imgsz=imgsz, verbose=False)[0]
        pt_depth = pt_res.depth.data.cpu().numpy().astype(np.float32)

        diff = np.abs(ovms_depth - pt_depth)
        ratio = np.maximum(ovms_depth / np.maximum(pt_depth, 1e-6), pt_depth / np.maximum(ovms_depth, 1e-6))
        delta1 = float(np.mean(ratio < 1.25))
        rel_err = float(np.mean(diff / np.maximum(pt_depth, 1e-6)))
        print(
            json.dumps(
                {
                    "imgsz": imgsz,
                    "ovms_min_med_max_m": [
                        round(float(ovms_depth.min()), 3),
                        round(float(np.median(ovms_depth)), 3),
                        round(float(ovms_depth.max()), 3),
                    ],
                    "pytorch_min_med_max_m": [
                        round(float(pt_depth.min()), 3),
                        round(float(np.median(pt_depth)), 3),
                        round(float(pt_depth.max()), 3),
                    ],
                    "mae_m": round(float(np.mean(diff)), 4),
                    "abs_rel_diff": round(rel_err, 5),
                    "p99_abs_diff_m": round(float(np.percentile(diff, 99)), 4),
                    "delta1_agreement": round(delta1, 5),
                    "ovms_infer_ms": round(timings.inference_ms, 2),
                },
                indent=2,
            )
        )
        return

    if args.command == "benchmark":
        for _ in range(args.warmup):
            dm, _ = client.estimate_depth(img)
            if args.with_person:
                client.detect_persons_with_depth(img, dm)

        d_inf, d_tot, p_det, fused = [], [], [], []
        for _ in range(args.runs):
            dm, t = client.estimate_depth(img)
            d_inf.append(t.inference_ms)
            d_tot.append(t.total_ms)
            if args.with_person:
                _, det_ms = client.detect_persons_with_depth(img, dm)
                p_det.append(det_ms)
                fused.append(t.total_ms + det_ms)

        report = {
            "runs": args.runs,
            "depth_infer_mean_ms": round(float(np.mean(d_inf)), 2),
            "depth_total_mean_ms": round(float(np.mean(d_tot)), 2),
            "depth_total_p50_ms": round(float(np.percentile(d_tot, 50)), 2),
            "depth_total_p95_ms": round(float(np.percentile(d_tot, 95)), 2),
            "depth_fps": round(1000.0 / float(np.mean(d_tot)), 2),
        }
        if args.with_person:
            report.update(
                {
                    "person_det_mean_ms": round(float(np.mean(p_det)), 2),
                    "fused_total_mean_ms": round(float(np.mean(fused)), 2),
                    "fused_fps": round(1000.0 / float(np.mean(fused)), 2),
                }
            )
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
