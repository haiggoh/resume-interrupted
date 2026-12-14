# Plan review: handover-gap specialization implementation plan (v2)

Reviewer: the same independent free session that wrote
`docs/2026-12-13-handover-gaps-glm53-review.md`. Second-pass adversarial review of
`docs/superpowers/plans/2026-12-13-handover-gap-specialization.md` (v2), per the
requesting session's six checks. Every claim below re-verified against the repo on
2026-12-14; file:line given per item. Read-only: no plan/spec/code edits, no test runs,
no commits.

## Verdict

**Not ready for implementation — approve after 3 must-change fixes and 4
precision fixes.** The plan is structurally sound, and its "Integrated independent
review" section faithfully encodes my spec review (items 1–8 all trace to it, the 0.10.4
version correction and the G9 addition are correct). Task decomposition, TDD shape, and
the ship/dogfood tail are mostly right. But three defects would each ship a broken
feature or waste the executor:

1. **Task 1 breaks its own notice path** (Interface consistency #1): rewiring
   `picked_up_by` to return `how="takeover"` only for "effective" starves
   `_taken_over_session`, so the never-started and ended-after-work branches of the
   new three-state notice have no input. The plan must re-route the notice through
   `takeover_outcome`.
2. **No `bin/rtc-ship.sh` exists in this repo** (Ship-loop #1): `bin/` holds only
   `door-kit` and `interrupted`. Task 8 cites a non-existent ship command.
3. **G7's default grace (600+120 = 720 s) contradicts the plan's own premise**
   (Test/mutation #2): free-lane turns legitimately run ~20 min, so a 12-minute
   idle grace fires false side-notes on healthy drivers.

4 precision fixes: name the Task 1/Task 3 grace env vars; give G1 a task or park it
explicitly; Task 3's "unlaunched" needs a chain-tip guard; Task 4's fork fixture says
"documented caveat at minimum" and so permits no fix at all. Details and rationale
below; the ordered list is in the last section.

## Claim-checks

**Line references — all accurate.** `_resolve_takeover` :1083, `_taken_over_session`
:1252, `_emit_lineage_taken_over` :1889, `_run_auto` :2698 (verified by grep; the plan's
"~" markers are honest). Every helper the plan names exists: `_read_lineage_journal`
:901, `_collect_rows` :2178, `_lineage_of_successor` :1210, `_package_successor` :1016,
`_prior_files` :1605, `_records` :282, `_safe_mtime` :170, `picked_up_by` :1307,
`_registry_live_started_at` :1114 (for pid-recycle safety, as the plan says).

**Tests — anchors verified, close enough to act on.** Task-10 section header
`tests/test_detect.py:1533`; the plan's `~:1707` is the takeover-journal test
(:1707–1719 `test_takeover_journal_counts_as_picked_up`, asserting `picked_up_by ==
("succ-1414","takeover")` and the `--json` block) — the exact test Task 1 must change.
`~:1783` lineage golden is :1768 (banner asserts `"drv-1919"[:8] in banner and "taken
over by in banner.lower()`) — also the test whose golden wording Task 1 rewrites. The
`check(...)` battery style exists (369 uses) and the CLI helper `launch(argv, cwd=None,
link=None)` :582 exists — Task 2's assertions have a real harness.

**Config/shipping claims — one correct, three wrong.**
- `rtc-ship.json` test_cmd is real: `python3 tests/test_detect.py && python3
  tests/test_shortcuts.py && python3 tests/test_doors.py` (THREE scripts), plus
  `shell_floor_test_cmd`/`python_floor_test_cmd` gates and `refresh_plugin:
  "resume-interrupted"`. Task 8 Step 2 ("full gate exactly as rtc-ship.json declares")
  is correct but should quote the three-script command so the executor doesn't run
  only test_detect.
- `plugin.json` version 0.10.3 ✓; the cited SHA `0dfcc93` is real (`fix: bin/door-kit
  shim can no longer exec itself (0.10.3)`); the review doc it claims to integrate is
  present.
- **WRONG: `bin/rtc-ship.sh` does not exist in this repo** — `ls bin/` returns only
  `door-kit` and `interrupted`. The rtc-ship tool is run-to-completion's CLI
  (`rtc-ship <worktree> <version> <title>`), not a path in this repo. Fix Task 8 Step 4
  and the Global Constraints bullet.
- **MISSING: `hooks/check-tag-visibility.py` does not exist here** — `ls hooks/` returns
  only `detect-interrupted.py` and `hooks.json`. It is run-to-completion's fallback
  script. Task 8 Step 4 must name it by its real location (run-to-completion) or drop
  the fallback and use `get-haiggoh plan` alone (it is installed and is what
  rtc-ship itself uses).

**Data claims — verified with drift caveats.**
- `window: "none"` packages: **4 of 132** current launch.json files (the plan says "4 of
  127"; 5 packages appeared since — the snapshot denominator moves, the count holds).
- `FA_HOLD_CAP_S` is real (fa_lineage.py:211 — `("cap",600,"FA_HOLD_CAP_S")`,
  set-but-invalid aborts, per its docstring :16). The plan's Task 5 grace math
  (600+120=720 s default) matches the producer's default cap but not the plan's own
  turn-length premise — see Test/mutation gaps.
- Task 8 Step 5's dogfood claim is **verified correct**: `installed_plugins.json` entry
  `resume-interrupted@haiggoh` has fields `installPath` (currently the version-keyed
  `…/cache/haiggoh/resume-interrupted/0.10.3`) and `version: 0.10.3` — the resolution
  route the plan prescribes exists, and it is exactly the version-keyed refresh trap
  (a no-bump update copies nothing).
- The waypoint citation "waypoint resume-interrupted-0-8-6" (Task 2, re: 8-char row
  ids) could not be found by search; the underlying FACT is verified instead in
  `.claude/rules/dev-resume-interrupted-detector-semantics.md` ("list rows show short
  ids (`16wt`) that are NOT session-id prefixes"). Prefer citing the rule file.
- No version string in `README.md`, `shortcuts`, or `portable/PORTABLE-BUILD.json`
  (its `builder_version` is the builder's own) — so the version-surface set is
  `plugin.json` + `portable/.claude-plugin/plugin.json` (GENERATED by
  `scripts/build-portable.py`) + `CHANGELOG.md`. Bump the host manifest, run the
  rebuild, commit — never hand-edit the portable copy as the grep suggests.

## Coverage gaps

**G1 has no task — and Self-Review #1 asserts the opposite.** The integration summary
says "G1 needs tests only, no code change", but Tasks 1–8 own G2+G5, G6, G9, G3, G7,
G10/G11, G8-as-constraint, and shipping. G1 (unhandled interruption — the baseline
candidate, handled today by `_recommended` :1612 → `_emit_auto`) is tasked nowhere, yet
Self-Review item 1 claims "every G in the integrated taxonomy maps to a task". As
written that self-review fails. Fix: either a Task 0 with the baseline regression test
(newest interrupted, no pickup evidence → `_emit_auto` fires with the reason-aware
line; plus the `others` count), or move G1 into an explicit Parked section with "tests
only, covered by existing Task-10 goldens" and cite them.

**No "Parked / not worth building" section exists**, yet the plan's own integration
summary and my review park six things: G4 (consume 0.10.2's `_source_active_after`,
never rebuild), G14 (Desktop-3P, no verified instance), inbox-done rotation, a
gap-scanning watcher daemon, native /resume changes, and G16 (which item 7 lists as "a
read-only extra G2 signal" while Task 1's `takeover_outcome` never mentions the inbox —
either add the inbox read to Task 1's signal set or drop G16 from item 7; today summary
and task disagree). G13 is also "opt-in flag only" with no task. Self-Review item 1's
criterion ("explicitly parked in 'Not worth building'") has no section to be true of.

**G12 folded in, untested.** Task 1's interface includes the multi-takeover context line
("N later takeovers also exist; current driver <sid8>") and the "never call a
`route: 'resume'` relaunch a successor" rule, but Task 1 Step 1's golden list covers
only the three states — no check asserts the context line or the resume-route wording.
Add one golden.

**Everything else maps cleanly:** G2+G5 → Task 1, G6 → Task 2, G9 → Task 3, G3 → Task 4,
G7 → Task 5, G10/G11 → Task 6, G8-constraint → Task 7, ship → Task 8; the frozen
"Not worth building" items from the spec review (re-implementing fa_lineage math —
mirrored read-only instead ✓; native /resume; G4; inbox rotation; watcher daemon) are
all absent from the tasks, which is correct. Self-Review #4 says "each of the 5 items"
but Review Focus lists **6** — miscount to fix while adding the Parked section.

## Interface consistency

**1. (Must-change) Task 1's rewire orphans its own notice.** Task 1 sets
`picked_up_by` → `how="takeover"` ONLY for outcome "effective" (so "failed"/"unlaunched"
sources become candidates again), then says the `_taken_over_session` gate crack is
"fixed" so "any interrupted reason ... reaches the notice". But `_taken_over_session`
(:1255–1263) selects its source by `picked_up_by(f, proj)[1] == "takeover"` — with the
rewrite, exactly the failed/unlaunched/stale states that need the three-state notice
return `None` and never reach `_emit_lineage_taken_over`. `_run_auto` (:2715–2722) then
finds `lin is None` and falls to orphaned-notes/idle paths. Net effect: the
never-started branch (the 4e8e3313 incident the whole plan exists for) becomes dead
code, while the effective branch (which needs no such notice) is the only one that
fires. Fix: `_taken_over_session` (or a new sibling used by `_run_auto`) must consume
`takeover_outcome(...)` directly, and the plan must state which surface emits which
state (candidate-and-banner vs lineage-notice side line) — today Task 3's
"source offered" (via `_recommended`/`_emit_auto`) and Task 1's three-state notice both
claim the same states on two different paths.

**2. `takeover_outcome` signature — consistent as a reference, but under-specified as a
contract.** Task 1 defines
`takeover_outcome(path, proj_dir, registry_dir=None) -> (outcome, succ|None)` with
outcome ∈ {none, effective, failed, stale, unlaunched}; Tasks 3/4 reference it without
redefinition and Task 5 correctly doesn't use it. Two holes: (a) the outcome set lacks
a state for "source died non-terminal-kill but takeover evidence exists" — the exact
gate-crack case — which the plan folds into the notice fix instead of the outcome set,
leaving the notice to re-derive it; (b) `succ` for "unlaunched" is None, so Task 3's
"chain-tip launch.json window 'none'" case and Task 4's "source ALSO listed" case must
agree on where the chain tip comes from (`_superseded_chain_tip`/`_latest_package_for`)
— Task 3 says "see Task 1" for the outcome but defines its own extra conditions.
Pin one helper (`takeover_outcome` returning the tip id, e.g. `(outcome, succ, tip)`)
or a documented "called after `_superseded_chain_tip`" contract.

**3. Task 2's `--include-picked-up` changes meaning after Task 1.** "Suppressed by
pickup" becomes two populations — actual pickups (resumed/marked/continued/effective)
AND non-effective takeover evidence (failed/unlaunched, now visible but NOT candidates).
The plan mentions `--json` gains `takeover_outcome` but Task 2's flag description should
say it lists both populations with their outcome, or the executor will reasonably omit
the second. Also confirm recency bounding applies to BOTH (the 14-day
`ORPHANED_NOTE_WINDOW_S` pattern, :1626).

**4. Task 7's `_foreign_gap_scan` return needs a tie-break.** "at most the newest
failed/unlaunched/unhandled session" — newest by mtime, and ties across projects
resolve arbitrarily today. One line ("equal mtimes → lexicographically smallest
project path") removes the ambiguity.

## Step ambiguity

**1. Task 3 "unlaunched" ignores older launches.** The fixture cases test
(wall, no launch) and (wall, launch within seconds), but not the real journal shape
verified in the 4e07a35f journal: the source walls repeatedly; an older wall's launch
succeeded and a NEWER wall has no launch. Under the plan's literal rule
("newest wall has no paired launch → unlaunched") that session reads "unowned" while an
older successor may still be driving. Pin: "unlaunched" requires that the CHAIN TIP
(`_superseded_chain_tip` from the newest wall's tk, falling back to
`_latest_package_for`) has no successor_session_id / window "none" — the same
resolution `_resolve_takeover` already performs — and otherwise the newest
wall-with-launch pair governs.

**2. Task 1/Step 3 grace env vars are unnamed.** "default 10 min, env-tunable, invalid
aborts loudly" — but the Variable Name is never stated (Task 5 names hers:
`FA_HOLD_CAP_S`). The Global Constraint "set-but-invalid env override aborts loudly"
applies to an env var the implementer cannot name from the plan. Pin both names
(e.g. `FA_SUCCESSOR_GRACE_S`, `FA_WALL_GRACE_S`) in the Interfaces block.

**3. Task 4's fork fixture permits no fix.** "must not count as 'continued' pickup
unless it is a genuine resume (documented caveat at minimum)" — an implementer can
satisfy this by changing nothing and adding a comment. My spec review's false-positive
section argued for either the discriminator or a parked item. Pick one: implement the
discriminator (fork = shares the tail uuid AND its own session uuid differs AND no
`resumed_after_kill`), or delete the fixture and list the caveat in Parked with the
reason.

**4. Task 1 Step 1's "empty registry" is load-bearing but unstated.** The
"failed" outcome combines not-live + no-work + mtime-grace; an empty registry is
indistinguishable from "registry absent" for a session that IS running under a
different home/projects root. Pin the fixture to the registry override env
(`RESUME_INTERRUPTED_SESSIONS_DIR`, the tests' existing convention at :26–28) so the
shape is "registry known-empty", not "registry unknown".

**5. Task 3's notice text and Task 1's gating disagree on who emits.** Task 3 writes a
one-line notice formula, but if "unlaunched" makes the source a candidate again
(Task 1), `_run_auto` emits `_emit_auto`, not Task 3's line. The plan must say the
unlaunched line is an ADDITIONAL context line in whichever branch fires, not a
third banner — or Task 3's line never renders.

## Test/mutation gaps

**1. Review Focus #1's mutation direction is unpinned.** The mutations listed are
drop-grace (fresh stub flagged RED — direction: false "failed"), any-launch-effective
(failed unsuppressed RED), wording golden RED. None of them breaks *"healthy takeover
resurfacing its source"* — the top failure mode RF1 names — in the RED direction. Add:
flip `takeover_outcome` to return "failed" for an effective case (or
`picked_up_by` → None for effective) and assert the healthy-source test goes RED. A
suite where RF1's inverse never went green→red→green proves nothing about RF1.

**2. (Must-change) G7's default grace is smaller than its own premise.** Task 5:
"free-lane turns legitimately run ~20 min", then "Grace = hold cap + 120 s … default
600+120" = **720 s**. A driver mid-long-turn with no new assistant record for 20 min
satisfies every Task-5 condition and emits a false "the lineage may be unwatched" side
note. The mutation ("hard-code a 60 s grace → RED") only screens graces *far* below
the default. Fix: default = `max(FA_HOLD_CAP_S, 1800) + 120` (≥ 30 min, matching the
free-session-stall-threshold's watcher rule), with a fixture whose driver idle age is
~25 min and must NOT flag, and the mutation pinned to "below the chosen default".

**3. Task 1's gate-crack fix needs a stalled fixture.** The plan's fix covers "any
interrupted reason" but Step 1's fixture list is died-API-error shapes only. Add a
stalled/mid-tool source with takeover evidence asserting (a) the notice fires and
(b) the cause line quotes the transcript's own reason (never "usage/API limit").

**4. Task 7's "< 5 s" assertion is a fixture proxy.** Fixtures are small; a <5 s pass
says nothing about the real 120 s ceiling on 782 live transcripts. Acceptable for a
test suite, but the plan should SAY the ceiling is a measurement-of-record claim
(spec §3.4: measured >120 s 2026-12-13 01:55Z), not an asserted invariant — otherwise
the executor reports a perf guarantee the suite does not hold.

**5. Minor: mutation coverage is otherwise complete and well-shaped** — Task 2's
short-row-id mutation, Task 3's wall-age mutation, Task 4's lineage-member mutation,
Task 6's cap_at mutation, and Task 7's mtime-bound mutation each invert a named guard,
which is the right pattern. Task 8 has no mutation, correctly — it's a release task.

## Ship-loop check

Correct as written: bump `plugin.json` 0.10.3 → 0.10.4 with `CHANGELOG.md`'s top entry
(no robot trailer in release notes), rebuild `portable/` via the existing
`scripts/build-portable.py` (`portable/.claude-plugin/plugin.json` is GENERATED — bump
the host manifest, rebuild, commit in that order; the "grep and bump every hit" step
must not hand-edit the generated copy), stage by path on a worktree (the `interrupted`
symlink makes the canonical branch global state — the plan already requires this),
milestone QC out-of-family dispatch per playbook, then rtc-ship's gate/tag/release,
`claude plugin update` (the no-bump update copies nothing — the registry is
version-keyed, verified: `installPath` currently `…/resume-interrupted/0.10.3`), and
dogfood the version-keyed installed copy's `bin/interrupted` asserting the new wording
and `installed version == 0.10.4`. Task 8 Step 6's waypoint evidence
(`done --evidence "tag <sha>, tests N/N, dogfood output"`) is the right close-out.

Wrong: the ship command itself (`bin/rtc-ship.sh` — absent from this repo; use the
rtc-ship CLI per run-to-completion's `<worktree> <version> <title>` invocation) and the
tag-visibility fallback (`hooks/check-tag-visibility.py` — absent here; `get-haiggoh
plan` is the primary and is installed). Missing: the visibility re-check after a short
delay when inside the propagation window is mentioned (good) — add that it runs BEFORE
the dogfood step, since a stale negative there wastes the dogfood. Also unspecified:
which waypoint id the dogfood run records, if `resume-interrupted-specialize` is the
only owner — Task 8 Step 6 names it correctly, fine.

## Must-change-before-implementation

1. **Task 1**: route the notice input through `takeover_outcome`, not `picked_up_by`'s
   `"takeover"` marker (Interface #1), and state which surface emits each of the three
   states; add the G12 context-line golden; name the G15/wall grace env vars
   (Ambiguity #2); add the stalled-source fixture (Test #3).
2. **Task 5**: grace default `max(FA_HOLD_CAP_S, 1800) + 120`, with the ~25-min-idle
   negative fixture and the pinned mutation (Test #2).
3. **Task 8**: replace `bin/rtc-ship.sh` with the rtc-ship CLI; fix the tag-visibility
   fallback (get-haiggoh plan; run-to-completion owns check-tag-visibility.py); quote
   rtc-ship.json's three-script gate; bump host manifest → rebuild portable → commit.
4. **Coverage**: give G1 a task or park it in a new "Parked / not worth building"
   section that also parks G4, G13, G16 (or fold G16 into Task 1's signals), inbox
   rotation, the watcher daemon, and native /resume; fix Self-Review #1/#4 to match.
5. **Task 3**: "unlaunched" requires the CHAIN TIP to have no successor, not merely a
   newest wall without a launch (Ambiguity #1); clarify the notice line is an
   additional context line on whichever branch fires (Ambiguity #5).
6. **Task 4**: implement or park the fork discriminator — no "at minimum" (Ambiguity
   #3); add the RF1 mutation direction (Test #1); pin `--include-picked-up`'s two
   populations (Interface #3); Task 7 tie-break (Interface #4).

Everything else in the plan is executable as written.

DONE-PLAN-REVIEW