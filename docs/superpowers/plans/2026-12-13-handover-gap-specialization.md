# resume-interrupted: handover-gap specialization — Implementation Plan

**Status:** completed (v4 plan; executed 2026-12-14 by session a018766a — see Closing receipt)

> **For agentic workers:** REQUIRED SUB-SKILL: use superpowers:executing-plans to implement
> this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> **History:** v3 integrated BOTH independent GLM 5.3 Flash reviews: the spec review
> (`docs/2026-12-13-handover-gaps-glm53-review.md`, DONE-REVIEW) and the second-pass plan
> review (`docs/2026-12-13-plan-glm53-review.md`, DONE-PLAN-REVIEW; fixes listed in
> "Plan-review integration" below). v4 (2026-12-14, Opus 5.5 pre-execution review) fixed
> 3 blockers + 8 precision items — see "Pre-execution review (v4)" below. Cleared to start.
> **Lasting Plans:** when every task below is done, set the Status line to `completed` by
> running `lasting-plans complete "<this file>"` as the closing step.

**Goal:** Make resume-interrupted's surfaces (SessionStart notice, `interrupted
list/recommended/tail`) highlight handover GAPS first — failed handovers (G2), walls with
no launch (G9), /resume-invisible sessions (G6), dead-driver chains (G3), stalled drivers
(G7) — while never top-listing a killed session whose takeover driver is alive and working
(G5), and never printing "Checking that session is likely the better move" for a successor
that never started.

**Architecture:** All detection stays in the single-file detector
`hooks/detect-interrupted.py` (the `portable/` copy is rebuilt from it), consuming
free-agents' lineage journals and tk packages READ-ONLY through the existing helpers
(`_find_takeover_successor`, `_superseded_chain_tip`, `_latest_package_for`,
`_source_active_after`, `_resolve_takeover`). The plugin must keep working with free-agents
NOT installed (SKILL.md standing rule), so journal folds are re-implemented read-only here;
free-agents' own math (`fa_lineage.driver/overdue/driver_stalled`) is mirrored, and tunables
come from the same env vars (`FA_HOLD_*`) when set — never hard-coded small graces. New
work: (a) a takeover OUTCOME classification — none / effective / failed / stale / unlaunched
— feeding `picked_up_by`; (b) a three-state notice (alive-and-driving / ended-after-work /
never-started) with FULL session ids in every resume command; (c) `list
--include-picked-up` plus explicit `claude --resume <full-sid>` prints. No new state files;
the only writable path stays the existing marks file.

**Tech Stack:** Python 3.9+ (door-kit floor), stdlib only; shell 3.2-compatible for any
`.sh`; tests in `tests/test_detect.py` run as a script (`python3 tests/test_detect.py`),
never pytest-collected.

**Spec:** `docs/2026-12-13-handover-gaps-spec.md` +
`docs/2026-12-13-handover-gaps-glm53-review.md`. Playbooks:
`~/.claude/plans/_PLAYBOOKS/Playbook-milestone-qc-offload-test-proof.md` (milestone QC
offload dispatch at each milestone),
`~/.claude/plans/_PLAYBOOKS/Playbook-portable-repos.md` (portability).

## Integrated independent review (GLM 5.3 Flash, 2026-12-14 — what changed and why)

1. Ship **0.10.4**, not 0.10.3 — repo already at 0.10.3 (`0dfcc93`, door-kit shim fix).
2. **214e8d1f reclassified G6**: its successor c395d273 did 105 real replies over 21 h —
   the handover SUCCEEDED; the incident is purely native-/resume invisibility. G2 fixtures
   use the real kill wording (`API Error: 422 Budget has been exceeded! Key=…`), not 429.
3. **New G9 wall-without-launch (HIGH)** — the only fully-unowned state: newest wall for a
   sid has no paired launch, or the chain-tip launch.json has `window: "none"` (4 of 127 real
   packages carry it). Needs a wall-age grace before flagging.
4. **G8 demoted to a constraint** (mtime < 48 h bound, ceiling well under 120 s), not a
   feature task.
5. Build order: **G2+G5 as one unit (outcome classification + three-state notice) → G6 → G9
   → G3 → G7 → G8-as-constraint**. G1 needs tests only, no code change. G4 consumed, not
   rebuilt (0.10.2).
6. Root-cause additions adopted: the `_taken_over_session` gate crack (requires
   `_terminal_kill`; a stalled/mid-tool taken-over source is silently invisible — generalize
   the cause line inside the G2/G5 work); cross-project is live (journals global, notice
   per-project); `_find_continuation_by_uuid` fork false-positive gets a dedicated fixture;
   never gate detection on journal `route` values (display-only).
7. Folded-in signals: G15 successor-mtime grace window inside G2 (a fresh stub is
   provisional); G12 multi-takeover context line ("N later takeovers also exist; current
   driver X") and never call a `route: "resume"` relaunch a "successor"; G10/G11 (overdue
   hold, unacked delta) as surface-only side notes; G16 inbox-unread — later DROPPED (see
   Parked); G13 headless successors via opt-in flag only; G14 DEFERRED — no verified instance.
8. G7 grace derives from the producer's tunables (`FA_HOLD_CAP_S` + 120 s pattern) —
   free-lane turns legitimately run ~20 min and a small hard-coded grace false-fires.

## Plan-review integration (second GLM pass, DONE-PLAN-REVIEW — 3 must-changes + precision fixes)

1. **Task 1 must route the notice through `takeover_outcome`, not `picked_up_by`'s
   "takeover" marker** — otherwise the failed/unlaunched/stale states the three-state
   notice exists for never reach `_emit_lineage_taken_over` (its selector reads
   `picked_up_by(...) == "takeover"`). The plan states which surface emits each state:
   candidate+banner via `_recommended`/`_emit_auto` for sources whose outcome is
   failed/unlaunched/stale; the lineage notice consumes `takeover_outcome` directly.
2. **Task 5 grace default is `max(FA_HOLD_CAP_S, 1800) + 120`** (≥ 30 min, matching the
   free-session stall threshold), with a ~25-min-idle negative fixture and the mutation
   pinned to "below the chosen default". (600+120 = 720 s would false-fire on healthy
   long turns.)
3. **Task 8 ship loop corrected**: there is NO `bin/rtc-ship.sh` in this repo — shipping
   is the run-to-completion CLI `rtc-ship <worktree> <version> "<title>"`; tag-visibility
   check is `get-haiggoh plan` (primary) with run-to-completion's
   `hooks/check-tag-visibility.py` as fallback (not in this repo); the gate is
   rtc-ship.json's THREE scripts (`python3 tests/test_detect.py && python3
   tests/test_shortcuts.py && python3 tests/test_doors.py`); version surfaces are
   `plugin.json` + `CHANGELOG.md` only — `portable/.claude-plugin/plugin.json` is
   GENERATED by `scripts/build-portable.py` (bump host manifest → rebuild → commit, never
   hand-edit); the visibility re-check runs BEFORE dogfooding.
4. Grace env vars named: `RESUME_INTERRUPTED_SUCCESSOR_GRACE_S` (Task 1/G15, default 600)
   and `RESUME_INTERRUPTED_WALL_GRACE_S` (Task 3, default 600) — detector-namespaced,
   set-but-invalid aborts loudly.
5. Task 3 "unlaunched" requires the CHAIN TIP (`_superseded_chain_tip` from the newest
   wall's tk, fallback `_latest_package_for`) to have no successor / window "none" — not
   merely "newest wall has no launch" (an older launch may still be driving). The
   unlaunched line is an ADDITIONAL context line on whichever branch fires, not a third
   banner.
6. Task 4 fork fixture: PARKED (see Parked section) — uuid-sharing cannot distinguish
   `--resume` from a copied transcript; `picked_up_by`'s resumed-first ordering already
   mitigates. Added the RF1 mutation direction (effective case misclassified → healthy
   source resurfaces → RED). `--include-picked-up` lists BOTH populations (real pickups
   and non-effective takeover evidence) with their outcome, recency-bounded for both.
7. Task 7 tie-break: equal mtimes → lexicographically smallest project path. Task 1's
   "empty registry" fixture pinned via the tests' `RESUME_INTERRUPTED_SESSIONS_DIR`
   convention. Perf ceiling is a measurement-of-record claim (>120 s measured
   2026-12-13 01:55Z), not a suite invariant; the <5 s fixture assertion is a proxy only.

## Pre-execution review (v4, Opus 5.5, 2026-12-14 — overrides any earlier text it contradicts)

Blockers fixed:
1. **Docs were untracked on main** — a worktree from committed HEAD would not contain this
   plan, the spec or the GLM reviews, and untracked files in the canonical checkout would
   break rtc-ship's "clean on main" check and the merge. Resolved: the worktree
   `~/ClaudeWorkspace/.wt/handover-gaps` (branch `handover-gaps`) now EXISTS, and its first
   commit carries all four docs; they were removed from the canonical checkout. Execute from
   the worktree copy of this plan.
2. **Never-started state cannot reach `_emit_lineage_taken_over`** — `_run_auto` (:2714)
   calls `_taken_over_session` only when `_recommended` returns NO path. Failed/unlaunched
   sources become candidates, so `_recommended` returns them and `_emit_auto` fires instead.
   Corrected surface map in Task 1: never-started wording + full-sid resume line live in
   `_emit_auto` (new keyword arg carrying the outcome); `_emit_lineage_taken_over` renders
   only the two effective states. A hook-path fixture (hook JSON on stdin → `_run_auto`
   output) is required, not just direct function calls.
3. **Ship command** — there is no `rtc-ship` on PATH and no `bin/rtc-ship.sh` in this repo.
   The real script is the run-to-completion plugin's
   `~/.claude/plugins/cache/haiggoh/run-to-completion/<newest-version>/bin/rtc-ship.sh`
   (resolve the newest dir at invocation; never hard-code the version). See Task 8 Step 4.

Precision fixes: milestones named (M1/M2/M3, Global Constraints); aborted launch
(`window: "none"`) = "unlaunched"; outcome precedence fixed (Task 1); Review Focus #4 aligned
with the Parked fork item; G16 is DROPPED (Parked wins over integrated-review #7); version
surfaces are exactly plugin.json + CHANGELOG (+ generated portable copy); Task 8 Step 1 order
is bump → rebuild → commit; verbatim commit trailer given; absolute worktree path.

## Global Constraints

- python_floor 3.9 + shell_floor 3.2 (door kit, declared since 0.10.1); stdlib only; no
  new dependencies.
- Portable: no literal home paths and no plugin-cache version strings anywhere
  (Playbook-portable-repos); rebuild `portable/` after every hook change (repo
  convention: `chore: rebuild portable`).
- Every script/CLI keeps working `--help`; a set-but-invalid env override aborts loudly,
  never falls through to a default.
- TDD: failing test first, then minimal implementation, then green; mutation-check every
  new guard using the repo's existing `check(...)` battery style in
  `tests/test_detect.py`.
- Work in the git WORKTREE `~/ClaudeWorkspace/.wt/handover-gaps` (branch `handover-gaps`,
  already created — see v4 review): the canonical checkout is reached through the
  `interrupted` dev symlink, so its branch is global state. Never edit or commit in the
  canonical checkout (rtc-ship requires it clean on main). Stage by path only, never
  `git add -A`.
- Commit trailers: harness attribution line + the running free-lane model's trailer. If
  the running model is Mistral Large 4 (`mistral-large-4-1t-a52b` — confirm your own id
  first), that line is verbatim:
  `Co-Authored-By: Mistral Large 4 "Le Chonk" 1T-A52B <noreply@mistral.ai>`
  (memory `commit-attribution-by-model`); release notes carry no robot trailer.
- Milestone QC: ONE out-of-family `/offload` dispatch per milestone
  (`bin/free-agent-tool.py`, role validator, `avoid_family` = this session's model
  family) reviewing the milestone diff (Playbook-milestone-qc-offload-test-proof).
  Milestones: **M1** after Task 1; **M2** after Tasks 2–4; **M3** after Tasks 5–7, before
  Task 8 (= Task 8 Step 3). Fix every CONFIRMED finding before the next task.
- Ship as **0.10.4** via the run-to-completion plugin's `rtc-ship.sh` (Task 8 Step 4):
  bump the version surfaces (`.claude-plugin/plugin.json`, `CHANGELOG.md`; the
  `portable/` manifest is regenerated, never hand-edited), tag, GH release,
  `claude plugin update`, dogfood the INSTALLED version-keyed copy, verify the update is
  visible (get-haiggoh plan or run-to-completion's hooks/check-tag-visibility.py).

## Review Focus (top failure modes, each pinned to a task test)

1. False re-offer: a HEALTHY takeover (live driver, successor did real work) must never
   resurface the source → Task 1 tests.
2. G2 snapshot risk (G15): a fresh successor stub (mtime inside the grace window) must NOT
   be declared failed → Task 1 mutation test.
3. Aborted launches (`launch.json` window "none") and superseded-pending chains must not
   count as effective takeovers → Task 1/3 tests.
4. uuid-continuation fork: PARKED (see Parked) — Task 4's fixture DOCUMENTS current
   behaviour (resumed-first ordering); it does not require a discriminator.
5. Perf: the hook-path cross-project scan is mtime-bounded (< 48 h) and measured well under
   the 120 s ceiling → Task 7 timer assertion.
6. Wording: the never-started branch must not contain "likely the better move"; every
   resume command prints the FULL sid (8-char row ids are not resume-able) → Task 1/2
   golden tests.

## Task 1: G2+G5 as one unit — takeover outcome classification + three-state notice — `free:session`

**Files:**
- Modify: `hooks/detect-interrupted.py` (near `_resolve_takeover` ~:1083,
  `_taken_over_session` ~:1252, `_emit_lineage_taken_over` ~:1889, `_run_auto` ~:2698)
- Test: `tests/test_detect.py` (Task-10 section ~:1707 + the lineage-notice goldens ~:1783)
- Rebuild: `portable/hooks/detect-interrupted.py`

**Interfaces:**
- Consumes: `_resolve_takeover`, `_find_takeover_successor`, `_superseded_chain_tip`,
  `_latest_package_for`, `_package_successor`, `classify`, `session_live`,
  `_registry_live_started_at` (reuse for pid-recycle safety), `_records`, `_safe_mtime`.
- Produces: `takeover_outcome(path, proj_dir, registry_dir=None) -> (outcome, succ|None,
  tip_tk|None)` with outcome ∈ {"none", "effective", "failed", "stale", "unlaunched"}:
  - "none": no wall evidence. "stale": `_source_active_after` True (0.10.2).
  - "unlaunched": chain TIP (not merely the newest wall) has no successor — see Task 3.
  - "effective": successor exists AND (`session_live(succ)` OR successor
    `classify()["has_work"]`).
  - "failed": launch evidence exists, NOT effective, tip successor not live, its transcript
    has no work, AND its mtime is older than `RESUME_INTERRUPTED_SUCCESSOR_GRACE_S`
    (default 600 s; set-but-invalid aborts loudly).
  - An aborted launch (chain-tip launch.json `window: "none"`) is **"unlaunched"**, never
    "failed" or "effective".
  - **Precedence (first match wins):** none → stale → unlaunched → effective → failed.
    A successor still inside `RESUME_INTERRUPTED_SUCCESSOR_GRACE_S` with no work and not
    live is provisionally "effective" (suppressed) until the grace expires.
- `picked_up_by` returns how="takeover" ONLY for "effective"; "failed"/"unlaunched"/"stale"
  return None so the source becomes a candidate again; `--json` rows gain `takeover_outcome`.
- **Routing (v4-corrected — supersedes must-change #1's surface map):** in `_run_auto`
  (:2714) the lineage notice runs ONLY when `_recommended` returns no path, so:
  - failed/unlaunched/stale sources are candidates → `_recommended` returns them →
    **`_emit_auto`** fires. `_emit_auto` gains a keyword arg (e.g. `takeover=(outcome,
    succ_sid)`) and renders the **never-started** wording + `claude --resume <FULL sid>`
    when the outcome is failed/unlaunched.
  - effective sources stay suppressed → `_taken_over_session` → **`_emit_lineage_taken_over`**
    renders the two effective states (alive-and-driving / ended-after-work), choosing by
    `takeover_outcome` + `session_live(succ)`, not by `picked_up_by`'s marker.
  - Required test: at least one fixture per state goes through the HOOK path (hook JSON
    `{"transcript_path":…, "session_id":…}` on stdin → `_run_auto` stdout), not only direct
    calls to the emit functions — a direct-call golden passes while the hook never reaches it.
- `_taken_over_session`'s `_terminal_kill` gate crack fixed: any interrupted reason
  (stalled/mid-tool included) with takeover evidence reaches the notice, cause line taken
  from the transcript's own reason.
- Notice (`_emit_lineage_taken_over`) becomes three-state: **alive-and-driving** ("Taken
  over by <sid8> — ALIVE and driving; do not resume the killed session"), **ended after
  work** ("successor <sid8> ended after N replies — resume that one: `claude --resume
  <FULL sid>`"), **never started** ("the takeover launch never did anything — the
  unfinished work is still in THIS session: `claude --resume <FULL sid>`"; the phrase
  "likely the better move" must NOT appear). G12: when the journal holds >1 takeover,
  append "N later takeovers also exist; current driver <sid8>"; never label a
  `route: "resume"` relaunch a "successor". Never gate on route values.

- [ ] **Step 1: failing tests** — fixtures mirror real incidents, 422 wording, registry
  pinned via the tests' `RESUME_INTERRUPTED_SESSIONS_DIR` convention (known-empty, not
  unknown): 4e8e3313 shape (wall+launch tk pair, successor = 1 identity-marker record,
  mtime old → "failed", `picked_up_by` None); healthy successor (real turns → "effective",
  still suppressed); aborted launch (chain-tip launch.json window "none" → not effective);
  fresh stub (successor mtime inside `RESUME_INTERRUPTED_SUCCESSOR_GRACE_S` → NOT failed);
  stalled/mid-tool SOURCE with takeover evidence → notice fires and the cause line quotes
  the transcript's own reason; golden banner/ctx for the three notice states asserting
  FULL sid in the resume line, absence of "likely the better move" in the never-started
  branch, AND the G12 context line ("N later takeovers also exist; current driver <sid8>")
  plus no "successor" wording for a `route: "resume"` relaunch.
- [ ] **Step 2: run** `python3 tests/test_detect.py` → new checks FAIL.
- [ ] **Step 3: implement** `takeover_outcome`, rewire `picked_up_by`, rewrite
  `_emit_lineage_taken_over`, generalize `_taken_over_session`.
- [ ] **Step 4: run** → all PASS.
- [ ] **Step 5: mutations** — drop the mtime grace (fresh stub flagged → RED); treat any
  launch as effective (failed case unsuppressed → RED); misclassify an EFFECTIVE case as
  failed (`picked_up_by` → None for effective → healthy source resurfaces → RED, the RF1
  direction); restore the old wording (golden RED). Restore each.
- [ ] **Step 6: rebuild portable, commit by path.**

## Task 2: G6 — /resume-invisible sessions: explicit resume command + on-demand listing — `free:session`

**Files:**
- Modify: `hooks/detect-interrupted.py` (CLI `_cli`: `--include-picked-up` on `list`;
  `tail` gains a "resume with: claude --resume <full-sid>" line; `--help` updated)
- Test: `tests/test_detect.py` (CLI `launch([...])` assertions)

**Interfaces:** produces: `list --include-picked-up` shows BOTH suppressed populations —
real pickups (resumed/marked/continued/effective-takeover) AND non-effective takeover
evidence (failed/unlaunched/stale) — each with its `picked_up_by` block and
`takeover_outcome`, recency-bounded like `ORPHANED_NOTE_WINDOW_S` (14 d) for BOTH so
history does not flood; `tail <id>` prints the FULL session id in the resume command
(8-char row ids are not resume-able — rule `.claude/rules/dev-resume-interrupted-detector-semantics.md`);
the Task-1 never-started notice includes the same command for the source.

- [ ] **Step 1: failing tests**: marked/takeover row hidden by default, shown with
  `--include-picked-up` + pickup block; tail contains `claude --resume <full uuid>`.
- [ ] **Step 2–4: run RED → implement → run GREEN.**
- [ ] **Step 5: mutation** — print the short row id in the resume command → RED; restore.
- [ ] **Step 6: commit.**

## Task 3: G9 — wall-without-launch: the fully-unowned state surfaces the source — `free:session`

**Files:**
- Modify: `hooks/detect-interrupted.py` (`_run_auto` notice path; helper next to Task 1's
  `takeover_outcome`)
- Test: `tests/test_detect.py`

**Interfaces:** consumes the journal via `_read_lineage_journal`/`_find_takeover_successor`,
`_superseded_chain_tip`, `_latest_package_for`; produces outcome "unlaunched" (Task 1)
when the CHAIN TIP from the newest wall's tk (fallback `_latest_package_for`) has no
successor_session_id or launch.json window "none" — NOT merely "newest wall has no launch"
(an older launch may still be driving) — AND the wall is older than
`RESUME_INTERRUPTED_WALL_GRACE_S` (default 600 s; set-but-invalid aborts loudly — a live
capture may sit between wall and launch), AND `_source_active_after` is False since the
wall. Notice side: ONE additional context line on whichever branch fires ("Session <sid8>
hit a budget wall at <ts> and no successor was ever launched — its work is unowned:
`claude --resume <FULL sid>`"), never a third banner.

- [ ] **Step 1: failing tests**: real 4e07a35f shape (wall tk-…215011 with no paired
  launch AND chain tip without successor) → "unlaunched" + source offered; wall younger
  than the grace → not flagged; wall followed by a launch within seconds → not flagged;
  older-launch-still-driving shape (newer unlaunched wall, live older successor at the
  chain tip) → NOT "unlaunched".
- [ ] **Step 2–4: run RED → implement → run GREEN.**
- [ ] **Step 5: mutation** — drop the wall-age grace → young-wall test RED; restore.
- [ ] **Step 6: commit.**

## Task 4: G3 — lineage-tip candidate + uuid-fork fixture — `free:session`

**Files:**
- Modify: `hooks/detect-interrupted.py` (`_recommended`, `_collect_rows`)
- Test: `tests/test_detect.py`

**Interfaces:** consumes `takeover_outcome`, `_lineage_of_successor`, `classify`,
`session_live`. Produces: when the newest interrupted session in the project is a takeover
successor (lineage member) that is not live and not picked up, it is the recommended row
with the lineage label; when the source of that lineage is "failed"/"unlaunched", the
source is ALSO listed via `--include-picked-up` with its outcome. The
`_find_continuation_by_uuid` fork risk is PARKED (see Parked section): uuid-sharing cannot
distinguish `--resume` from a copied transcript, and `picked_up_by`'s resumed-first
ordering already mitigates; a fixture documents the current behaviour.

- [ ] **Step 1: failing tests**: journal wall src→launch succ, succ transcript ends in
  api-error, src ends in 422 limit-kill → recommended row is succ with lineage label; src
  appears in `list --json` with `takeover_outcome`; fork fixture behaviour asserted.
- [ ] **Step 2–4: run RED → implement → run GREEN.**
- [ ] **Step 5: mutation** — drop the lineage-member check in `_recommended` → chain test
  RED; restore.
- [ ] **Step 6: commit.**

## Task 5: G7 — stalled live driver side-note (consume the producer's math, read-only) — `free:session`

**Files:**
- Modify: `hooks/detect-interrupted.py` (`_run_auto` side-note path)
- Test: `tests/test_detect.py`

**Interfaces:** mirrors `fa_lineage.driver_stalled` read-only over the journal (the plugin
must work with free-agents absent): driver tip alive, its transcript has no assistant work
since its registry startedAt (`idle_since`), wall older than grace. Grace =
`max(FA_HOLD_CAP_S, 1800) + 120` s (≥ 30 min — free-lane turns legitimately run ~20 min;
`FA_HOLD_CAP_S` read when set, invalid aborts loudly). Produces one side-note line:
"driver <sid8> is alive but idle since <HH:MM> — the lineage may be unwatched". Never a
candidate.

- [ ] **Step 1: failing tests**: old startedAt + idle driver transcript → side note present;
  fresh-work driver → absent; driver idle ~25 min (< chosen default grace) → NOT flagged;
  wall younger than grace → not flagged.
- [ ] **Step 2–4: run RED → implement → run GREEN.**
- [ ] **Step 5: mutation** — set the grace below the chosen default (e.g. 60 s) → the
  ~25-min-idle fixture must go RED; restore.
- [ ] **Step 6: commit.**

## Task 6: G10/G11 — surface-only side notes (overdue hold, unacked delta) — `free:session`

**Files:**
- Modify: `hooks/detect-interrupted.py` (side-note path)
- Test: `tests/test_detect.py`

**Interfaces:** mirrors `fa_lineage.overdue` (journal-only): a `held` event with `cap_at`
< now and no later `released`/`launch` → one line "a takeover hold for <sid8> expired at
<ts> with no launch — the wall may be unowned". An unacked terminal `delta` to a successor
(no matching `ack`) → one line "successor <sid8> never acked the last handoff delta".
Information only; repair is free-agents' business.

- [ ] **Step 1: failing tests** for both shapes + their negative cases.
- [ ] **Step 2–4: run RED → implement → run GREEN.**
- [ ] **Step 5: mutation** — drop the cap_at check → not-yet-due hold flagged → RED; restore.
- [ ] **Step 6: commit.**

## Task 7: G8 as a constraint — bounded cross-project scan on the hook path only — `free:session`

**Files:**
- Modify: `hooks/detect-interrupted.py` (`_run_auto`)
- Test: `tests/test_detect.py`

**Interfaces:** produces `_foreign_gap_scan(now, window_s=48*3600)`: after the
project-scoped pass finds nothing, ONE extra pass over other project dirs, files with
mtime inside the window only, returning at most the newest failed/unlaunched/unhandled
session (newest by mtime; ties → lexicographically smallest project path); the hook
appends at most ONE line with its project label. `--all-projects` CLI keeps full-walk
semantics; the bound applies to the hook path so the 120 s ceiling is not regressed. The
120 s ceiling is a measurement-of-record claim (>120 s measured 2026-12-13 01:55Z); the
< 5 s fixture assertion is a proxy, not an invariant.

- [ ] **Step 1: failing tests**: fresh foreign failed-handover transcript → one-liner in
  the captured hook notice; transcript older than 48 h → absent; scan wall-clock asserted
  < 5 s on the fixture.
- [ ] **Step 2–4: run RED → implement → run GREEN.**
- [ ] **Step 5: mutation** — drop the mtime bound → old-transcript test RED; restore.
- [ ] **Step 6: commit.**

## Task 8: version bump, changelog, ship 0.10.4, dogfood installed copy — `free:session`

**Files:**
- Modify: `.claude-plugin/plugin.json` (0.10.3 → 0.10.4) and `CHANGELOG.md` (new top section
  with the verbatim user-facing wording). These are the ONLY version surfaces;
  `portable/.claude-plugin/plugin.json` is GENERATED by `scripts/build-portable.py` —
  bump the host manifest, run the rebuild, commit in that order; never hand-edit the
  generated copy.
- Ship: the run-to-completion plugin's `rtc-ship.sh` (exact invocation in Step 4) with
  title "handover-gap specialization: failed/unlaunched handover detection, three-state
  driver-aware notices, /resume-invisible resume commands" (not on PATH, not in this repo).

- [ ] **Step 1:** bump `plugin.json` + CHANGELOG → run `scripts/build-portable.py` → commit
  all three paths together (by path). Do NOT rename the top CHANGELOG entry in place: add a
  new `0.10.4` section above `0.10.3`.
- [ ] **Step 2:** full gate exactly as `rtc-ship.json` declares — all THREE scripts:
  `python3 tests/test_detect.py && python3 tests/test_shortcuts.py && python3
  tests/test_doors.py` (plus the floor gates) → all PASS.
- [ ] **Step 3:** milestone QC out-of-family offload dispatch on the milestone diff; fix
  every CONFIRMED finding, re-run.
- [ ] **Step 4:** ship. Push the branch first. Then, as its OWN foreground call,
  `cd ~/ClaudeWorkspace/resume-interrupted` (the canonical checkout — rtc-ship reaps the
  worktree and refuses if a shell stands inside it), confirm it is clean on `main`, then
  launch in the background with a fresh log:
  `"$(ls -d ~/.claude/plugins/cache/haiggoh/run-to-completion/*/ | sort -V | tail -1)bin/rtc-ship.sh" ~/ClaudeWorkspace/.wt/handover-gaps 0.10.4 "<title>" > "$L" 2>&1; echo "EXIT:$?" >> "$L"`
  and watch `$L` for `✖|^EXIT:` (watch-until) rather than waiting for exit. A bare call
  prints usage, exits 2, ships nothing. After the ship, use `git -C` (worktree is gone).
  Then verify visibility with `get-haiggoh plan` (fallback: run-to-completion's
  `hooks/check-tag-visibility.py`) — BEFORE dogfooding, re-checking once after a short
  delay if the first read sits inside the propagation window.
- [ ] **Step 5:** dogfood the INSTALLED copy: resolve the version-keyed cache path from
  installed_plugins.json installPath; run its `bin/interrupted tail` on a real
  failed-handover transcript and assert the new wording; assert installed version == 0.10.4.
- [ ] **Step 6:** record evidence on waypoint `resume-interrupted-specialize`
  (`done --evidence "tag <sha>, tests N/N, dogfood output"`) — only after all green.

## plan-airtight layer (added 2026-12-14 — applies: this plan crosses push/tag/release and touches the symlink-resolved canonical checkout plus live lineage state)

### Authority matrix

| Operation | Verdict |
|---|---|
| Edit + local commit in a fresh worktree, staged by path | allowed now |
| Push the work branch | allowed after each milestone's gate is green (free sessions ship by default) |
| Merge to main, tag v0.10.4, GH release, `claude plugin update` | allowed via run-to-completion's `rtc-ship.sh` only (Task 8 Step 4), after the full gate + tag-visibility check (`get-haiggoh plan`) |
| Force-push, moving/deleting published tags, hand-editing `installed_plugins.json` or the plugin cache, killing/restarting any process (esp. ports 4141–4190 / 8000–8010), `remote-session.sh --stop` | PROHIBITED without a separate explicit user instruction |
| Writing anywhere under the takeover root / lineage journals | PROHIBITED — the detector consumes them read-only; its only write is the marks file |

Highest granted boundary: the full ship loop via rtc-ship. If rtc-ship hits a permission
prompt, the executor asks ONE question naming the gate and evidence, then STOPS.

### Phase 0 — forced preflight (before any mutation) — `free:session`

Executor writes exactly three sentences connecting Task 1 to the shipped 0.10.4 outcome,
then read-only discovery: confirm the repo is the SOURCE checkout (not a plugin-cache
copy), `git status --porcelain` + untracked list in BOTH the canonical checkout (must be
clean on main) and the worktree, confirm the worktree `~/ClaudeWorkspace/.wt/handover-gaps`
exists on branch `handover-gaps` with the docs commit on top of `0dfcc93` (it was created
in v4 review — do NOT create another), `cd` into it, baseline gate run (the three
rtc-ship.json scripts) with EXIT lines recorded, tool availability (python floor gate,
run-to-completion's `rtc-ship.sh` in the newest plugin-cache dir, get-haiggoh), and presence of the spec + both GLM review files. An
unverifiable prerequisite ⇒ pause the dependent work.

### Side-effect classification

- Detector runtime: writes ONLY the marks file; reads journals/packages/registry. Receipt:
  before/after listing of the takeover root in Task 1.
- Tests: temp dirs only (existing convention); never HOME.
- Offload dispatches: read-only reviews; no repo writes.
- rtc-ship: network side effects (push, GH API) only, behind the full gate; no spend beyond
  the GH API; no process control. No `--dry-run` claim is relied on anywhere.

### Adversarial review (risk → false success → harm → rule → detector)

1. Wrong checkout (dev symlink `interrupted` resolves into the canonical checkout) → tests
   pass on old code while nothing ships → worktree + `git rev-parse` receipt → Phase 0.
2. Green-but-inert test (assertion on a mock, not the outcome) → feature absent, gate
   green → mutation battery must go RED → every task's mutation step.
3. One entry point updated, others not (portable/ drift, version surfaces) → installed
   copy ≠ source → rebuild portable + version-surface grep + installed-copy dogfood →
   Task 8.
4. Pipeline hides a non-zero exit (pipe RC is the last stage) → red gate reported green →
   redirect to a file and read the EXIT line → Task 8 Step 2.
5. Secrets in receipts or commit messages → leak → `redact-secret.py --scan-only` on all
   touched files at close-out → Task 8 Step 6.
6. Shared state mutated (takeover root) → live sessions' lineage corrupted → read-only
   rule → before/after listing receipt → Tasks 1/3/5/6/7.

### 🚫 Do-not list (inversion pass)

- DON'T hand-edit `portable/` or any generated file → INSTEAD edit the source, then run
  `scripts/build-portable.py` → DETECT: rebuild diff matches the source change → AT every
  task's "rebuild portable" step.
- DON'T `git add -A` or commit on the canonical checkout's branch → INSTEAD worktree +
  stage by path → DETECT: `git diff --cached --stat` reviewed before each commit → AT
  every commit step.
- DON'T push/tag/release without a green gate AND `get-haiggoh plan` reporting v0.10.4
  (re-check once after a short delay inside the propagation window) → INSTEAD hold at the
  gate → DETECT: visibility-check output → AT Task 8 Step 4.
- DON'T patch the installed plugin cache to make dogfood pass → INSTEAD fix source, bump,
  ship, `claude plugin update` → DETECT: installed version-keyed copy == shipped commit →
  AT Task 8 Step 5.
- DON'T write anything under `~/.local/state/free-agents/takeovers/` → INSTEAD read-only →
  DETECT: before/after dir listing unchanged → AT Tasks 1/3/5/6/7.
- DON'T weaken a test or skip the RED run to reach green → INSTEAD keep the failing-first
  evidence in the commit message → DETECT: mutation battery re-run → AT every Step 2/5.
- Plan-level false success: all tests green but the notice still shows the old wording —
  ruled out only by Task 8 Step 5's dogfood of the INSTALLED copy on a real failed-handover
  transcript.

### Delegated steps

- Milestone QC: ONE out-of-family dispatch per milestone via `bin/free-agent-tool.py`
  (role validator, `avoid_family` = mistral — this session's family). What it may touch:
  nothing (read-only diff review). Rejoin: every CONFIRMED finding fixed and re-run before
  the next task. Check: each finding verified against the real code — reviewers hallucinate
  file names.
- GLM 5.3 Flash review sessions (pre-execution, completed): receipts are
  `docs/2026-12-13-handover-gaps-glm53-review.md` (DONE-REVIEW) and
  `docs/2026-12-13-plan-glm53-review.md` (DONE-PLAN-REVIEW), both integrated above.

### Playbooks applied

- `~/.claude/plans/_PLAYBOOKS/Playbook-milestone-qc-offload-test-proof.md` — folded into
  Global Constraints + Task 8 Step 3.
- `~/.claude/plans/_PLAYBOOKS/Playbook-portable-repos.md` — folded into Global Constraints.
- Skipped (scope mismatch, one line each): autopilot-waypoint-cleanup-release (not an
  unattended queue run), classify-memory-index (no memory-index work), seat-aware-pane-mod
  (no UI pane), split-monolithic-test-suites (no suite split), polyglot-parallel-testing
  (no new fixtures framework), Workflow-Feature-Branches (its checkpoint habits are already
  the worktree + stage-by-path constraints).

### Final delivery questions (answer at close-out)

What is implemented vs only planned? Which receipts actually ran (commands + EXIT lines)?
Is user work preserved (worktree used, canonical branch untouched)? Did the run stop at
its authority boundary? Did every DETECT run — and if one fired, was that phase stopped and
fixed? Which agent ran each delegated step, and how was its output checked? Blockers,
stated plainly.

## Parked / not worth building (explicitly NOT tasks)

- **G1** (unhandled interruption): no code change — covered by existing Task-10 goldens
  plus one new baseline regression test in Task 1's Step 1 (newest interrupted, no pickup
  evidence → `_emit_auto` fires with the reason-aware line).
- **G4** (stale-lineage revival): fixed in 0.10.2 (`_source_active_after`); consumed, never
  rebuilt.
- **G13** (headless successor deaths): opt-in `--include-headless` extension only, IF a
  real instance appears; no default change.
- **G14** (Desktop-3P / non-projects transcripts): DEFERRED — no verified instance found
  (checked 2026-12-14); do not build until one exists.
- **G16 inbox-unread signal**: dropped — Task 1's `takeover_outcome` does not read
  `inbox/`; inbox rotation is free-agents-owned.
- **uuid-fork discriminator** (`_find_continuation_by_uuid`): parked — uuid-sharing cannot
  distinguish `--resume` from a copied transcript; resumed-first ordering mitigates.
- **A gap-scanning watcher/daemon**: SessionStart hook + on-demand CLI is the established
  surface (measure-twice).
- **Native /resume menu changes**: harness-owned; the explicit `--resume` print is the
  entire workaround.
- **Re-implementing fa_lineage driver/hold/stall math with imports**: mirrored read-only
  instead (plugin must work with free-agents absent).

## Self-Review (run before plan-airtight)

1. Spec coverage: every G in the integrated taxonomy maps to a task OR is listed in
   "Parked / not worth building" with a reason.
2. Step scan: each step is one action with a checkable result; no TBDs.
3. Type consistency: `takeover_outcome(path, proj_dir, registry_dir=None) ->
   (outcome, succ|None, tip_tk|None)` identical wherever referenced.
4. Review Focus: each of the 6 items has a named test in the owning task.
5. Proportion: plan length vs spec — trim any step whose body the signature already
   determines.

## Execution Handoff

Execution method: native (superpowers:executing-plans) in a successor session's worktree,
after the human has reviewed this hardened plan. Standing user decision 2026-11-05:
native execution, executor drives every task plus one final whole-branch review; the
subagent-driven alternative is never offered.

## Closing receipt — VERIFIED 2026-12-14 (session a018766a, Mistral Large 4)

- Full gate green: detect 438/438, shortcuts EXIT:0, doors EXIT:0; portable rebuild +
  `--check` clean.
- Shipped 0.10.4 via rtc-ship (run-to-completion 1.17.4): merged, tagged v0.10.4 =
  55e3698 on origin/main, tag VISIBLE (get-haiggoh plan), gh release published,
  installed copy 0.10.4 (cache/haiggoh/resume-interrupted/0.10.4, gitCommitSha 55e3698).
- Dogfood of the INSTALLED copy: `interrupted tail 4e8e3313` prints the full-sid
  `claude --resume 4e8e3313-…` line; hook mode on the real corpus renders the
  takeover-outcome wording ("Its takeover was stale … Resume with: claude --resume
  <full sid>").
- Waypoint `resume-interrupted-specialize` done with tag + dogfood evidence.
- M1/M2/M3 out-of-family validator dispatches (gemini-3.8-flash x2,
  nvidia-step5-preview): every confirmed finding fixed and re-verified.
- `lasting-plans complete` only archives ~/Claude-plans documents, not repo plans, so
  the in-file Status line (set in the follow-up commit) carries the completion state.

Original closing instruction (superseded as above):

```
lasting-plans complete "~/ClaudeWorkspace/resume-interrupted/docs/superpowers/plans/2026-12-13-handover-gap-specialization.md"
```

and set `**Status:** completed`.
