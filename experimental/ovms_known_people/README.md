# On-Device Known People Recognition Prototype (OVMS `2023.0-gpu`)

Research prototype for **open-set Known People Recognition** (distinguishing enrolled known people from `unknown` individuals) running 100% on-device on [OpenVINO Model Server](https://github.com/openvinotoolkit/model_server).

See [`DESIGN.md`](DESIGN.md) for the full architecture, open-set matching math, and hybrid Face + Body Re-ID state machine, and [`PROOF_OF_WORK.md`](PROOF_OF_WORK.md) for verified live results.

## Models Served in One OVMS Container (`~28.4 MB` total)

| OVMS Model | Role | Input → Output |
|---|---|---|
| `yolo26n` | Person detection | `[1,3,640,640]` → `[1,300,6]` |
| `scrfd_500m` | Face + 5-point landmark detection | `[1,3,640,640]` → 9 FPN tensors |
| `arcface_mbf` | 512-D face identity embedding (WebFace600K) | `[1,3,112,112]` → `[1,512]` |
| `person_reid` | 256-D full-body appearance Re-ID (OMZ OSNet-LCT) | `[1,3,256,128]` → `[1,256]` |

## Quick Start

### 1. Install Python Dependencies

```bash
cd experimental/ovms_known_people
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Download / Export All 4 Models

```bash
python setup_models.py
```

### 3. Start OpenVINO Model Server

**Intel GPU (`/dev/dri`):**
```bash
UID=$(id -u) GID=$(id -g) docker compose up -d
```

**CPU-only fallback (no `/dev/dri`):**
```bash
UID=$(id -u) GID=$(id -g) docker compose -f docker-compose.yml -f docker-compose.cpu.yml up -d
```

### 4. Verify Health, Enroll & Recognize

```bash
# Verify all 4 OVMS models are AVAILABLE
python cli.py health

# Enroll known person(s) locally into gallery/known_people.json
python cli.py enroll --name Alice --images alice_front.jpg alice_side.jpg
python cli.py list

# Single-image open-set recognition (known vs unknown)
python cli.py recognize --image group.jpg --output outputs/group_recognized.jpg

# Live RTSP / video stream with hybrid Face + Body Re-ID tracking
python cli.py recognize --source rtsp://192.168.1.1:554/stream1 --max-frames 200

# Per-stage latency benchmark
python cli.py benchmark --image group.jpg --runs 10

# Open-set dataset evaluation & threshold sweep
python cli.py evaluate --dataset ./eval_dataset
```

## Unit Tests

```bash
pytest -v
```
