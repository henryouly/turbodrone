# Known people enrollment

Known people enrollment lets an operator register trusted individuals via uploaded photos or live drone snapshots so the vision pipeline classifies them as `Known` (green overlay) and ignores them during patrol, while flagging unenrolled people as `Unknown` (red overlay).

## Sub-features

- `enroll-upload` creates a person record from a reference photo file.
- `enroll-live-snapshot` captures a face snapshot directly from the active video feed.
- `enroll-reload` propagates embeddings to `server/` immediately via gRPC `ReloadGallery`.
- `enroll-persist` retains people and embeddings across `core/` and `server/` restarts.
- `enroll-delete` removes a person and immediately reverts them to `Unknown`.

## How to get to it (user POV)

- Choose the `Known People` link in the top navigation bar of `web/`.
- Or click `Enroll as Known Person` inside an Incident detail drawer (Phase 9).

## Driving it with verify-drone

Preconditions:

- Stack is healthy (`verify-drone doctor` reports `core`, `server`, `web` ready, `DRONE_TYPE=sim` with multi-person fixture MP4, disposable `DATA_DIR`).
- No person named `Tester A` exists in the Known People gallery.

- **Open gallery.** Navigate to Known People. Run `verify-drone browser click --role link --name "Known People"`. Heading `Known People` appears with an empty gallery list.
- **Enroll via photo.** Add `Tester A` with fixture photo. Run `verify-drone browser click --role button --name "Add Person"`, `verify-drone browser fill --role textbox --name "Name" --value "Tester A"`, `verify-drone browser upload --role input --name "Reference Photo" --file tests/fixtures/tester_a.jpg`, and `verify-drone browser click --role button --name "Save"`. `Tester A` appears in the gallery list with `1 photo`.
- **Confirm DB & gRPC sync.** Run `verify-drone db -- "SELECT name FROM known_people"` and `verify-drone api GET /api/people`. Output contains `Tester A` and `server/` logs show `ReloadGallery` completed.
- **Verify live identity overlay.** Return to `Live Console`. Run `verify-drone browser click --role link --name "Live Console"`. Within `2.0 s`, `Tester A` displays a green `Known (Tester A)` `<svg>` box and unenrolled `Tester B` displays a red `Unknown` box.
- **Verify persistence across restart.** Run `verify-drone restart` followed by `verify-drone doctor`. Reopen `Known People`; `Tester A` remains listed and classifies as `Known` without re-enrollment.
- **Delete & reclassify.** Remove `Tester A`. Run `verify-drone browser click --role button --name "Delete Tester A"` and confirm. Return to `Live Console`; on next appearance, `Tester A` classifies as `Unknown`.
- **Proof.** Capture ARIA snapshot, screenshot/recording, and DB/log proof under `docs/evidence/phase-4/`.

## Gotchas

- `Pending → Known` requires $K$ matching frames; wait for the `Known` badge rather than asserting on the very first frame.
- `Known` is sticky per `track_id`: deleting a person while their existing track is still continuously visible may require the person to exit and re-enter (new `track_id`) to observe reclassification to `Unknown`.
- Never seed test faces into the operator's real `DATA_DIR`; always verify against the isolated run directory.
