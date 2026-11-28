# Incident playback and triage

Incident playback and triage lets an operator review recorded `Unknown` encounters in `web/`, scrub crash-safe `.mdat`/`.meta` video via on-the-fly fMP4 with synchronized detection/FSM overlays, triage with notes or enroll a false positive as `Known`, and delete incidents cleanly from both SQLite and disk.

## Sub-features

- `incident-list` lists recorded incidents with thumbnails, disposition badges, alert status pills, and nav unread count.
- `playback-range-seek` scrubs recorded clips via HTTP `206 Partial Content` (auto-selecting native HEVC or `?codec=h264`).
- `playback-synced-overlay` replays `.events.jsonl` bounding boxes and FSM state markers aligned with `video.currentTime`.
- `incident-triage` updates disposition (`confirmed_intruder`, `false_positive`, `resolved`) and persists operator notes.
- `incident-enroll-known` enrolls an incident's snapshot into the Known People gallery and reloads `server/`.
- `incident-delete-cascade` deletes the DB row and removes `.mdat`, `.meta`, `.events.jsonl`, and `.jpg` files on disk.

## How to get to it (user POV)

- Click `Incidents` in the top navigation bar (showing the unread count badge).
- Click any incident card to open the detail drawer with `ClipPlayer` and triage controls.

## Driving it with verify-drone

Preconditions:

- Stack is healthy (`verify-drone doctor`) with at least 2 recorded `Unknown` incidents in the disposable `DATA_DIR` (created by a prior Phase 6/8 patrol run).

- **Open timeline & filter.** Run `verify-drone browser click --role link --name "Incidents"`. Unread badge reads `2`; filter `Unreviewed` lists both incident cards with loaded JPEG thumbnails.
- **Play & scrub clip.** Open Incident #1 (`verify-drone browser click --role button --name "Open incident 1"`). Assert `<video>` reaches `readyState >= 2`, click `0.5x` speed, scrub to midpoint, and assert network log shows HTTP `206 Partial Content` on `/api/clips/:id/video` and `<svg>` overlay matches `.events.jsonl` at that timestamp.
- **Triage & persist.** Enter note `"Verified test subject"` and click `Confirm Intruder`. Reload page; confirm badge reads `Confirmed Intruder`, note persists, and unread badge decrements to `1`.
- **Enroll from incident.** Open Incident #2 and click `Enroll as Known Person`, enter `"Tester B"`, and confirm. Verify `Tester B` now appears in `GET /api/people` and classifies as `Known` on live console.
- **Cascading delete.** Click `Delete Incident` on Incident #2 and confirm. Run `verify-drone db` and `ls $DATA_DIR/clips/`; assert DB row and all 4 files (`.mdat`, `.meta`, `.events.jsonl`, `.jpg`) are removed.
- **Proof.** Archive test log, `sqlite_and_disk_check.txt`, and screen recording under `docs/evidence/phase-9/`.

## Gotchas

- Linux Chrome/Firefox builds may lack native HEVC `<video>` decoding; confirm `ClipPlayer` automatically falls back to `?codec=h264` rather than silently showing a black frame with audio/duration only.
- Verify `206 Partial Content` on a seek request specifically—initial playback may return `200` or `206` depending on browser buffering.
- Never run `DELETE` tests against a non-disposable `DATA_DIR`.
