---
name: arena
description: "Spawn N parallel candidates at the same task in isolated directories/worktrees, pick the best base against a concrete rubric, graft the strongest parts of losing candidates by hand, and verify the result. Use for 'arena this', 'throw it in the arena', or when one attempt at a non-trivial design or implementation would lock in the wrong shape."
disable-model-invocation: true
---

# Arena

Spawn N independent candidates at the same non-trivial task, pick the strongest base against a gradeable rubric, graft the best ideas from losing candidates coherently by hand, and verify the final artifact directly.

Track progress across the six phases (**Frame → Fan out → Cross-judge → Pick → Graft → Verify**) before launching anything.

## Phase A: Frame

Every candidate gets the same core contract so differences reflect genuine design choices rather than ambiguous prompts.

1. **State the artifact** each candidate is producing (e.g., a crate API in `core/`, an inference backend in `server/`, a SolidJS component in `web/`, or a design doc under `docs/design/`).
2. **Derive the rubric** — 3–6 concrete, gradeable criteria for what success looks like on *this* task. Keep the rubric for Phases C and D; candidates only see the task contract and grounding pointers.
3. **Choose the seats (N = 2–3 by default):**
   - Launch candidates as `self` subagents via a single `invoke_subagent` call with `Workspace: "inherit"` and `Model: "inherit"` (unless the user explicitly requests a different model tier).
   - Give each seat a distinct architectural lens or optimization priority when exploring design space (e.g., *Minimalist/Smallest-Diff*, *Zero-Allocation/Deterministic-Real-Time*, *Clean-Boundary/Extensibility*), or keep prompts identical when you want pure independent convergence.
4. **Isolate each candidate's workspace** per **`principle-separate-before-serializing-shared-state`**:
   - For code tasks: create N detached git worktrees before spawning:
     `git worktree add --detach /tmp/arena-<slug>/candidate-<n> HEAD`
   - For non-code / doc tasks (or if worktrees aren't needed): create `/tmp/arena-<slug>/candidate-<n>/`.
   - Enforce per-candidate runtime isolation when candidates run tests or services: separate `CARGO_TARGET_DIR` (or shared read-only cache with isolated test dirs), fresh temp `DATA_DIR`, ephemeral HTTP ports, unique `/tmp/surveillance-ml-arena-<slug>-<n>.sock` UDS sockets, and **`DRONE_TYPE=sim` only** (never touch physical Loiley X69 hardware `172.16.11.1`).

## Phase B: Fan out

Spawn all N `self` subagents concurrently in **one** `invoke_subagent` call. Give each candidate:
- The exact task contract and file pointers to shared grounding (never paste huge files inline).
- Its exclusive working directory / worktree path (`/tmp/arena-<slug>/candidate-<n>/`) with strict instruction not to touch the parent checkout or any other candidate's directory.
- Instruction to produce both the artifact and a concise rationale (`RATIONALE.md` in its output dir) naming the alternatives it considered and what it rejected.

Wait for reactive completion notifications (never poll in a loop). If a candidate produces no output or errors out, proceed with `N - 1` and record the dropout.

## Phase C: Cross-judge

After all Phase B candidates finish, run read-only cross-judging using the configured cross-judge pool: **`neon xhigh`** and **`carbon high`**:
- In multi-model runtimes that accept model slugs, spawn read-only judges on **`neon xhigh`** and **`carbon high`** (or pick the cross-vendor entry when running a single judge, never matching the parent model's vendor if known).
- In runtimes whose subagent tool only accepts tier enums (such as Antigravity's `invoke_subagent`, which accepts `inherit | pro | flash | flash_lite`), fall back to spawning read-only **`research`** subagent(s) with `Model: "pro"` (or `"inherit"`), and explicitly state in the synthesis output that `neon xhigh` / `carbon high` slug selection fell back to the runtime's tier enum.
- Pass each judge the rubric from Phase A and only anonymized candidate path labels (`candidate-1`, `candidate-2`, `candidate-3`) — no author hints or coordinator bias.
- Ask each judge to score every candidate criterion-by-criterion with concrete code/line citations and recommend a base plus notable graftable ideas.
- Read the candidates yourself in Phase D while or after the judges score them.

## Phase D: Pick a Base

Read every candidate end to end before picking. Score each against the rubric criterion-by-criterion (never on holistic feel) and compare with the Phase C cross-judge:
- Agreement on the base confirms the pick.
- Disagreement signals bias or rubric ambiguity — inspect both rationales and the cited evidence before deciding.
- Pick the base a future maintainer can extend most cleanly without breaking invariants. When two feel tied, prefer the smaller diff, cleaner boundary, or fewer abstractions per **`principle-laziness-protocol`**.

## Phase E: Graft

Walk each losing candidate once more for the 1–2 ideas genuinely worth porting into the chosen base:
- Fold each graft into the real workspace by hand per **`principle-redesign-from-first-principles`** so the result stays coherent under a single mental model — never paste chunks mechanically.
- If candidates converged on the same shape, note the convergence and ship that consensus shape without forcing unnecessary grafts.
- If candidates wildly diverged because the contract was under-specified, re-frame Phase A and re-run rather than averaging incompatible designs.

## Phase F: Verify & Cleanup

Verify the synthesized artifact directly against the real code/tests/commands per **`principle-prove-it-works`** (`cargo test`, `cargo clippy`, `pytest`, `vitest`, Playwright, or doc link/consistency checks as applicable):
- If verification exposes a problem the arena missed, either re-frame Phase A or revisit Phase E if a losing candidate actually caught it. Never paper over failures.
- Clean up all temporary worktrees (`git worktree remove --force /tmp/arena-<slug>/candidate-<n>`) and `/tmp/arena-<slug>` directories (plus any temp sockets/data dirs) once synthesis is complete.

## Output

Ship one synthesized artifact in the target workspace alongside a concise synthesis summary naming:
- The chosen base and rubric rationale
- The cross-judge verdict (agreement or why you overruled it)
- Each graft applied (with source candidate) and what was rejected and why
- Any candidate convergence or dropouts
- The exact verification commands and outputs
