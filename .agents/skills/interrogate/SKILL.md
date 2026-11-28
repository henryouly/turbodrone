---
name: interrogate
description: "Use for 'interrogate', 'adversarial review', 'stress test this code', 'challenge this', 'find blind spots', or 'tear this apart'. Parallel adversaries try to break a change, crate, or design in isolated worktrees, and only findings proven by an executable run survive."
disable-model-invocation: true
---

# Interrogate

Adversaries try to break a change, implementation, or design. A finding survives **only** when an executable run proves it. Report verified findings only — **do not apply fixes** during an interrogate pass.

## 1. Frame

- **Scope:** Use what the user names (specific files, crate, phase, PR, or design doc). Otherwise, use the current branch diff from its merge base with the base branch (`dev` when on a feature branch, or `master` when on `dev`), including all staged and unstaged working-tree changes.
- **Intent:** Restate the intent using **`in-your-own-words`** from the user's message, commits, design docs (`docs/design/`), and PR description. Ask the user before fanning out if the intent is ambiguous.

## 2. Fan Out (Arena Phase A Steps 3–4 + Phase B)

Prepare `N` isolated adversarial worktrees (default `N = 3`) per **`arena`** Phase A steps 3–4 and **`principle-separate-before-serializing-shared-state`**:

1. Create `N` detached git worktrees at `HEAD`:
   `git worktree add --detach /tmp/interrogate-<slug>/adversary-<n> HEAD`
2. Copy the scope's uncommitted changes (staged diff, unstaged diff, and relevant untracked files) cleanly into every adversary worktree so each adversary attacks the exact state under review without mutating the parent workspace.
3. Assign each adversary a distinct attack lens tailored to the scope (maximizing coverage across blind spots when running under `Model: "inherit"`):
   - **Code / System Changes (default lenses):**
     - *Adversary 1 — Flight Safety, Concurrency & State Machines:* race conditions, watchdog timing, E-Stop / manual-override supremacy, `tokio` deadlocks/panics, PID clamping/overflow, drop-slot backpressure.
     - *Adversary 2 — Protocols, Media, Persistence & Security:* `x69_lg` wire framing/XOR/flags, `retina`/HEVC/`media-ffi` edge cases, `.mdat`/`.meta` crash truncation, HTTP `206` Range / path traversal, SQLite WAL/FK/cascade leaks, Argon2 auth bypass, secret leakage.
     - *Adversary 3 — Vision/ML, UI Sync & Integration Contracts:* `vision.proto` schema drift, UDS disconnect/latency spikes, `frame_id` overlay desync, `ML_BACKEND=local_cpu` vs `ovms` mismatches, SolidJS WS/Gamepad/ClipPlayer edge cases.
   - **Design / Plan Changes (`docs/design/*.md`):**
     - *Adversary 1 — Architecture & Cross-Doc Contradictions:* broken links, mismatched schemas/endpoints/env vars/crate paths across `GOAL.md`, `TECH_STACK.md`, `ROADMAP.md`, `SIMULATION.md`, and `references/`.
     - *Adversary 2 — Hardware, Protocol & Library Reality Check:* probe `docs/research/x69_lg.md`, `references/` code, and actual crate/package/tool capabilities in the VM to catch impossible assumptions.
     - *Adversary 3 — Safety, Failure Modes & Verification Gaps:* run quick throwaway prototypes or boundary scripts in the worktree to expose unhandled edge cases, timing flaws, or untestable claims.
4. **Spawn all `N` adversaries concurrently** in a single `invoke_subagent` call (`TypeName: "self"`, `Workspace: "inherit"`, `Model: "inherit"` unless the user explicitly requested another model tier). Give each adversary the scope, the restated intent, its exclusive worktree path, its attack lens, and this exact brief:

> Break this change. Prove each finding with a run against the real code, such as a failing test, a repro script, or command output that shows the wrong behavior. For a design or plan, run a prototype or probe the current tree. Keep all repros, temp files, and edits strictly inside your assigned worktree (`/tmp/interrogate-<slug>/adversary-<n>`). Use only isolated `DRONE_TYPE=sim` or `127.0.0.1` loopback targets with ephemeral ports, fresh temp `DATA_DIR`, and a unique UDS socket (`/tmp/surveillance-ml-interrogate-<slug>-<n>.sock`) — **never** connect to or transmit to physical Loiley X69 hardware (`172.16.11.1`). Report each finding with: (1) a concise title, (2) the exact reproducible command, (3) the actual output it printed, and (4) the output the intent requires. Leave out anything you did not run. That covers style, naming, structure, and hypothetical risks that need a future change to matter. "No findings" is a valid result.

Wait for reactive notifications from all adversaries (do not poll).

## 3. Verify (Arena Phase F Only)

Skip **`arena`** Phases C, D, and E — adversaries uncover independent failures, so every independently verified finding survives rather than picking one winner.

For every reported finding, verify it yourself per **`principle-prove-it-works`**:
1. Re-run the exact command (inside that adversary's worktree or a clean check against the real tree).
2. **Keep** the finding only if:
   - The command actually reproduces the failure, **and**
   - The failure genuinely breaks the stated intent (not an invalid test assumption or style preference).
3. **Drop** anything that cannot be reproduced, was not actually executed, relies on a broken repro, or does not violate the intent. Record the drop count and concrete reason per adversary.
4. **Merge** duplicate findings across adversaries that share the same root cause, attributing all adversaries that found it.
5. **Cleanup:** After verification finishes, remove every temporary worktree (`git worktree remove --force /tmp/interrogate-<slug>/adversary-<n>`) and `/tmp/interrogate-<slug>` directory, plus any temporary UDS sockets or data directories, leaving the parent working tree untouched.

## 4. Output

Report concisely in three sections (and do **not** apply fixes):

- **Intent:** The restated goal and scope from Step 1.
- **Findings:** For each verified finding — title, exact command, observed output, how it breaks the intent, and which adversaries found it. Write **"No verified findings"** if none survive.
- **Dropped:** For each adversary — count of dropped findings and the reason each was dropped.
