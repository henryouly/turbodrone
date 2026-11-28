# Core flight controls

Core flight controls guarantee that every stick input, speed tier, camera tilt command, and emergency-stop flag entering `core/` is strictly sanitized and bounded before reaching any simulator or physical Loiley X69 transport.

## Sub-features

- `axis-sanitize-clamp` clamps finite stick values to `[-1.0, 1.0]`, zeroes `NaN`/`±Inf`, and normalizes `-0.0` to `0.0` (including on JSON deserialization).
- `axis-deadzone` zeroes small stick deflections within `±deadzone` while preserving larger inputs and guarding invalid deadzone bounds.
- `axis-autonomous-clamp` caps all four axes to `[-max_magnitude, +max_magnitude]` for indoor autonomous output limits.
- `speed-tier-scaling` enforces `SpeedTier` in `{0, 1, 2}` and scales `roll` and `pitch` only (`0.55`, `0.75`, `1.0`), leaving `throttle` and `yaw` unscaled.
- `camera-tilt-bounds` enforces `CameraTiltState` in `{0=Neutral, 1=Down, 2=Up}` on both clamped and strict conversions.
- `estop-neutral-axes` forces `FlightCommand::effective_axes()` to neutral whenever `flags.emergency_stop` is set.

## How to get to it (user POV)

- Any operator input from `web/` (Phase 1.4+) or autonomous controller output in `drone-core` (Phase 5+) flows through `drone_core::control` types (`StickAxes`, `SpeedTier`, `CameraTiltState`, `FlightCommand`).
- In Phase 1.1, developers exercise this directly via `drone-core` unit tests and serde JSON roundtrips.

## Driving it with verify-drone

Preconditions:

- `[SIM]` Isolated run initialized and verified (`verify-drone launch` followed by `verify-drone doctor` returning `doctor OK`).

- **Run control-model verification suite.** Execute `.agents/skills/verify-surveillance-drone/scripts/verify-drone drive core-flight-controls --evidence-dir docs/evidence/phase-1.1`. All 9 tests in `drone_core::control::tests` pass with `0 failed`.
- **Inspect proof artifact.** Verify `docs/evidence/phase-1.1/core_flight_controls.txt` is non-empty and contains passing results for `sanitize_axis_clamps_out_of_range_and_zeroes_non_finite`, `stick_axes_new_enforces_bounds_and_nan_safety`, `stick_axes_deserialize_clamps_malformed_inputs`, `deadzone_zeroes_small_inputs_and_preserves_larger_ones`, `speed_tiers_scale_roll_and_pitch_only`, `camera_tilt_state_stays_in_0_1_2`, and `flight_command_estop_forces_neutral_effective_axes`.

## Gotchas

- `StickAxes` fields are intentionally private and deserialize through `RawStickAxes` so malformed JSON cannot bypass clamping; never relax this to raw struct deserialization.
- `SpeedTier` and `CameraTiltState` use strict `TryFrom<u8>` during `serde` deserialization (rejecting `>= 3`), whereas `from_index_clamped` / `from_raw_clamped` clamp arbitrary `i32` values into `{0, 1, 2}`.
- Phase 1.1 proves pure Rust control invariants offline (`[SIM]`); physical Loiley X69 wire encoding and hardware flag reactions (`[HARDWARE-X69]`) are not yet implemented until Phase 2.1–2.2.
