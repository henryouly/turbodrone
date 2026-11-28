# Patrol and autonomous follow

Patrol and follow lets an operator arm the drone via a two-step confirmation, launch into hover-and-scan patrol, ignore enrolled `Known` people, smoothly follow an `Unknown` person with sticky target lock, recover on brief target loss, and reclaim manual control immediately on any stick input or E-Stop.

## Sub-features

- `patrol-two-step-arm` blocks autonomous takeoff until the confirmation modal is accepted.
- `patrol-scan` stabilizes hover after takeoff and executes the selected patrol preset.
- `patrol-known-ignore` pauses in `Investigate` for an enrolled person and resumes `Patrol`.
- `follow-unknown-sticky` locks onto an `Unknown` track with clamped PID yaw/pitch/tilt and ignores a second unknown entering frame unless clicked.
- `follow-search-lost` zeroes pitch/roll on occlusion, yaw-scans for `T_search`, and returns to `Patrol`.
- `manual-supremacy` drops immediately into `Manual` on any stick input and halts on `Space` E-Stop.

## How to get to it (user POV)

- Open `Live Console` in `web/` and click `Arm & Start Patrol`, then confirm in the safety modal.
- Press any flight key (`W`/`A`/`S`/`D`, Arrow keys) or move a gamepad stick to take manual override.
- Press `Space` or click the red `E-STOP` button at any time.

## Driving it with verify-drone

Preconditions:

- Stack is healthy (`verify-drone doctor` reports `DRONE_TYPE=sim` with scripted multi-person fixture, `Tester A` enrolled as `Known`, `Tester B` unenrolled).
- Active FSM state reads `Idle`.

- **Reject unarmed patrol.** Attempt direct takeoff without arming via API check (`verify-drone api POST /api/control/takeoff`). Backend returns `409 Conflict` and FSM remains `Idle`.
- **Two-step arm & takeoff.** Run `verify-drone browser click --role button --name "Arm & Start Patrol"` and `verify-drone browser click --role button --name "Confirm Takeoff"`. FSM transitions `Idle → Armed → Takeoff → Patrol` after warmup timer.
- **Ignore known person.** Wait for `Tester A` segment in fixture. FSM enters `Investigate`, telemetry logs `Known(Tester A)`, and FSM returns to `Patrol` with zero forward pitch pursuit.
- **Follow unknown with sticky lock.** Wait for `Tester B` segment. FSM transitions `Patrol → Investigate → Follow`; telemetry shows smooth clamped yaw/pitch ($\le 0.35$) and tilt pulses tracking `Tester B`'s `track_id`, holding lock when a second unknown enters frame.
- **Click-to-switch target.** Click the second unknown's `<svg>` bounding box. Telemetry `active_target_track_id` updates immediately to the clicked track.
- **Target loss & manual override.** When target exits frame, FSM enters `SearchLost` with `pitch=0.0, roll=0.0`. Press `W` (`verify-drone browser press --key "w"`). Within `< 80 ms`, FSM transitions to `Manual`.
- **E-Stop lockout.** Press `Space` (`verify-drone browser press --key "Space"`). FSM enters `EStop` and rejects autonomous commands until explicit `Reset`.
- **Proof.** Export FSM/PID trace (`docs/evidence/phase-5/flight_telemetry_trace.csv`), ARIA snapshot, and screen capture (`docs/evidence/phase-5/phase5_autonomous_flight.mp4`).

## Gotchas

- Automated runs verify logic in `drone-sim` (`[SIM]`); real indoor Loiley X69 flight validation (`[HARDWARE-X69]`, prop guards on) must be recorded separately and never claimed as proven by simulator evidence alone.
- `Space` triggers E-Stop globally unless focus is inside a text input; blur any tuning slider/input before sending keyboard flight commands.
- Always check autonomous axis clamping ($\le 35\%$) in the telemetry trace—visual tracking alone can hide unsafe pitch spikes.
