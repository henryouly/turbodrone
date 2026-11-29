#!/usr/bin/env python3
"""CLI for the OVMS Known People Recognition research prototype.

Examples:
    # Verify all 4 OVMS models are ready
    python cli.py health

    # Enroll a known person from 1+ photos
    python cli.py enroll --name Alice --images alice_1.jpg alice_2.jpg

    # List / remove enrolled identities
    python cli.py list
    python cli.py remove --name Alice

    # Recognize known vs unknown people in an image
    python cli.py recognize --image group.jpg --output outputs/group_recognized.jpg

    # Recognize on a video file / RTSP stream (with hybrid Face + Body Re-ID tracking)
    python cli.py recognize --source rtsp://192.168.1.1:554/stream1 --max-frames 100

    # Benchmark per-stage OVMS latencies
    python cli.py benchmark --image group.jpg --runs 10

    # Evaluate open-set accuracy + threshold sweep on a labeled folder dataset
    python cli.py evaluate --dataset ./eval_dataset
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from gallery import KnownPeopleGallery
from ovms_client import OvmsBinaryClient
from pipeline import KnownPeopleRecognizer, draw_recognitions
from tracker import SessionIdentityTracker

DEFAULT_GALLERY = Path(__file__).resolve().parent / "gallery" / "known_people.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="On-device Known People Recognition CLI (OVMS 2023.0-gpu)"
    )
    parser.add_argument("--host", default="127.0.0.1", help="OVMS host (default: 127.0.0.1)")
    parser.add_argument("--rest-port", type=int, default=8000, help="OVMS REST port (default: 8000)")
    parser.add_argument(
        "--gallery",
        type=Path,
        default=DEFAULT_GALLERY,
        help=f"Local gallery JSON path (default: {DEFAULT_GALLERY})",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=0.40,
        help="Face cosine match threshold (default: 0.40)",
    )
    parser.add_argument(
        "--margin",
        type=float,
        default=0.05,
        help="Minimum cosine margin between top-1 and top-2 identities (default: 0.05)",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="Check OVMS readiness and metadata for all 4 models")

    p_enroll = sub.add_parser("enroll", help="Enroll a known person from face/person images")
    p_enroll.add_argument("--name", required=True, help="Identity label (e.g. Alice)")
    p_enroll.add_argument("--images", nargs="+", type=Path, required=True, help="Image path(s)")
    p_enroll.add_argument("--replace", action="store_true", help="Replace existing templates for name")
    p_enroll.add_argument("--min-sharpness", type=float, default=15.0, help="Min Laplacian sharpness")

    sub.add_parser("list", help="List enrolled known identities")

    p_rm = sub.add_parser("remove", help="Remove an enrolled identity from gallery")
    p_rm.add_argument("--name", required=True, help="Identity name to remove")

    p_rec = sub.add_parser("recognize", help="Recognize known vs unknown people in image or video")
    p_rec.add_argument("--image", type=Path, help="Single image path")
    p_rec.add_argument("--source", help="Video file, RTSP URL, or webcam index")
    p_rec.add_argument("--output", type=Path, help="Optional annotated output image path")
    p_rec.add_argument("--max-frames", type=int, default=0, help="Max frames for --source (0=all)")
    p_rec.add_argument("--no-reid", action="store_true", help="Disable body Re-ID model")
    p_rec.add_argument("--confirm-votes", type=int, default=2, help="Video face confirmation votes")

    p_bench = sub.add_parser("benchmark", help="Benchmark per-stage OVMS latencies on an image")
    p_bench.add_argument("--image", type=Path, required=True, help="Image path")
    p_bench.add_argument("--runs", type=int, default=10, help="Measured runs (default: 10)")
    p_bench.add_argument("--warmup", type=int, default=2, help="Warmup runs (default: 2)")
    p_bench.add_argument("--no-reid", action="store_true", help="Skip body Re-ID in benchmark")

    p_eval = sub.add_parser("evaluate", help="Run open-set evaluation on a folder-per-person dataset")
    p_eval.add_argument(
        "--dataset",
        type=Path,
        required=True,
        help="Directory containing <person_name>/*.jpg folders (folders starting with 'unknown' are probes-only)",
    )
    p_eval.add_argument(
        "--enroll-per-person",
        type=int,
        default=1,
        help="Number of images per known person used for enrollment (default: 1)",
    )
    return parser


def make_recognizer(
    args: argparse.Namespace,
    enable_body_reid: bool = True,
    confirm_votes: int = 1,
) -> KnownPeopleRecognizer:
    ovms = OvmsBinaryClient(host=args.host, rest_port=args.rest_port)
    gallery = KnownPeopleGallery(
        path=args.gallery,
        match_threshold=args.threshold,
        min_margin=args.margin,
    )
    tracker = SessionIdentityTracker(confirm_votes=confirm_votes)
    return KnownPeopleRecognizer(
        ovms=ovms,
        gallery=gallery,
        tracker=tracker,
        enable_body_reid=enable_body_reid,
    )


def cmd_health(args: argparse.Namespace) -> None:
    rec = make_recognizer(args)
    print(json.dumps(rec.check_health(), indent=2))


def cmd_enroll(args: argparse.Namespace) -> None:
    rec = make_recognizer(args, enable_body_reid=False)
    enrolled_count = 0
    replaced_once = False
    details = []
    for img_path in args.images:
        img = cv2.imread(str(img_path))
        if img is None:
            raise FileNotFoundError(f"Could not read image: {img_path}")
        emb, face, quality = rec.extract_enrollment_embedding(
            img, min_sharpness=args.min_sharpness
        )
        total = rec.gallery.enroll(
            name=args.name,
            embedding=emb,
            source=img_path.name,
            replace=(args.replace and not replaced_once),
        )
        replaced_once = True
        enrolled_count += 1
        details.append(
            {
                "image": str(img_path),
                "face_score": round(face.score, 4),
                "face_min_side_px": round(quality.min_side_px, 1),
                "sharpness": round(quality.sharpness, 1),
                "total_templates": total,
            }
        )
    saved_path = rec.gallery.save()
    print(
        json.dumps(
            {
                "enrolled": args.name,
                "added_templates": enrolled_count,
                "gallery_path": str(saved_path),
                "samples": details,
            },
            indent=2,
        )
    )


def cmd_list(args: argparse.Namespace) -> None:
    gallery = KnownPeopleGallery(path=args.gallery)
    print(json.dumps({"gallery": str(args.gallery), "people": gallery.summary()}, indent=2))


def cmd_remove(args: argparse.Namespace) -> None:
    gallery = KnownPeopleGallery(path=args.gallery)
    removed = gallery.remove(args.name)
    if removed:
        gallery.save()
    print(json.dumps({"name": args.name, "removed": removed}, indent=2))


def cmd_recognize(args: argparse.Namespace) -> None:
    if args.image:
        rec = make_recognizer(args, enable_body_reid=not args.no_reid, confirm_votes=1)
        img = cv2.imread(str(args.image))
        if img is None:
            raise FileNotFoundError(f"Could not read image: {args.image}")
        results, timings = rec.recognize_frame(img, stateless=True)
        print(
            json.dumps(
                {
                    "image": str(args.image),
                    "timings_ms": timings.to_dict(),
                    "people": [r.to_dict() for r in results],
                },
                indent=2,
            )
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            annotated = draw_recognitions(img, results)
            cv2.imwrite(str(args.output), annotated)
            print(f"Saved annotated output to {args.output}")
        return

    if args.source:
        rec = make_recognizer(
            args,
            enable_body_reid=not args.no_reid,
            confirm_votes=args.confirm_votes,
        )
        src: int | str = int(args.source) if args.source.isdigit() else args.source
        cap = cv2.VideoCapture(src)
        if not cap.isOpened():
            raise RuntimeError(f"Failed to open source: {args.source}")
        frame_idx = 0
        try:
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                frame_idx += 1
                results, timings = rec.recognize_frame(frame, stateless=False)
                summary = [
                    f"#{r.track_id}:{r.identity}({r.confidence:.2f},{r.match_source})"
                    for r in results
                ]
                print(
                    f"frame={frame_idx} total={timings.total_ms:.1f}ms "
                    f"people=[{', '.join(summary)}]"
                )
                if args.max_frames and frame_idx >= args.max_frames:
                    break
        finally:
            cap.release()
        return

    raise SystemExit("Specify --image <path> or --source <video/rtsp/webcam>")


def cmd_benchmark(args: argparse.Namespace) -> None:
    rec = make_recognizer(args, enable_body_reid=not args.no_reid, confirm_votes=1)
    img = cv2.imread(str(args.image))
    if img is None:
        raise FileNotFoundError(f"Could not read image: {args.image}")

    for _ in range(args.warmup):
        rec.recognize_frame(img, stateless=True)

    yolo, scrfd, arcface, reid, total = [], [], [], [], []
    last_results = []
    for _ in range(args.runs):
        res, t = rec.recognize_frame(img, stateless=True)
        last_results = res
        yolo.append(t.yolo_ms)
        scrfd.append(t.scrfd_ms)
        arcface.append(t.arcface_ms)
        reid.append(t.reid_ms)
        total.append(t.total_ms)

    print(
        json.dumps(
            {
                "runs": args.runs,
                "people_detected": len(last_results),
                "faces_matched": sum(1 for r in last_results if r.face_match is not None),
                "mean_ms": {
                    "yolo26n": round(float(np.mean(yolo)), 2),
                    "scrfd_500m": round(float(np.mean(scrfd)), 2),
                    "arcface_mbf": round(float(np.mean(arcface)), 2),
                    "person_reid": round(float(np.mean(reid)), 2),
                    "total": round(float(np.mean(total)), 2),
                },
                "p50_total_ms": round(float(np.percentile(total, 50)), 2),
                "p95_total_ms": round(float(np.percentile(total, 95)), 2),
                "fps": round(1000.0 / float(np.mean(total)), 2),
            },
            indent=2,
        )
    )


def cmd_evaluate(args: argparse.Namespace) -> None:
    ovms = OvmsBinaryClient(host=args.host, rest_port=args.rest_port)
    eval_gallery = KnownPeopleGallery(match_threshold=args.threshold, min_margin=args.margin)
    rec = KnownPeopleRecognizer(ovms=ovms, gallery=eval_gallery, enable_body_reid=False)

    known_probes: list[tuple[str, np.ndarray]] = []
    unknown_probes: list[tuple[str, np.ndarray]] = []

    for person_dir in sorted(p for p in args.dataset.iterdir() if p.is_dir()):
        images = sorted(
            p for p in person_dir.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"}
        )
        if not images:
            continue
        is_unknown_folder = person_dir.name.lower().startswith("unknown")
        embeddings: list[tuple[str, np.ndarray]] = []
        for img_path in images:
            img = cv2.imread(str(img_path))
            if img is None:
                continue
            try:
                emb, _, _ = rec.extract_enrollment_embedding(img, min_sharpness=5.0)
                embeddings.append((img_path.name, emb))
            except ValueError:
                continue

        if is_unknown_folder:
            for fname, emb in embeddings:
                unknown_probes.append((f"{person_dir.name}/{fname}", emb))
        else:
            for fname, emb in embeddings[: args.enroll_per_person]:
                eval_gallery.enroll(person_dir.name, emb, source=fname)
            for _, emb in embeddings[args.enroll_per_person :]:
                known_probes.append((person_dir.name, emb))

    sweep = []
    for thresh in (0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60):
        known_correct = sum(
            1
            for true_name, emb in known_probes
            if eval_gallery.match(emb, threshold=thresh).identity == true_name
        )
        unknown_rejected = sum(
            1
            for _, emb in unknown_probes
            if not eval_gallery.match(emb, threshold=thresh).is_known
        )
        sweep.append(
            {
                "threshold": thresh,
                "known_rank1_acc": (
                    round(known_correct / len(known_probes), 4) if known_probes else None
                ),
                "unknown_rejection_rate": (
                    round(unknown_rejected / len(unknown_probes), 4) if unknown_probes else None
                ),
                "false_accept_rate": (
                    round(1.0 - unknown_rejected / len(unknown_probes), 4)
                    if unknown_probes
                    else None
                ),
            }
        )

    print(
        json.dumps(
            {
                "enrolled_identities": eval_gallery.names(),
                "known_probes": len(known_probes),
                "unknown_probes": len(unknown_probes),
                "threshold_sweep": sweep,
            },
            indent=2,
        )
    )


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    handlers = {
        "health": cmd_health,
        "enroll": cmd_enroll,
        "list": cmd_list,
        "remove": cmd_remove,
        "recognize": cmd_recognize,
        "benchmark": cmd_benchmark,
        "evaluate": cmd_evaluate,
    }
    handlers[args.command](args)


if __name__ == "__main__":
    main()
