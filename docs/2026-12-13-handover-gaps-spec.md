# Spec: resume-interrupted — specialize to handover gaps (2026-12-13)

> Status: SPEC for independent review — NOT an execution plan. An independent free
> session (GLM 5.3 Flash, alias nvidia-glm53) reviews this document and writes its
> critique + brainstorm additions to `docs/2026-12-13-handover-gaps-glm53-review.md`.
> The implementation plan (`docs/superpowers/plans/2026-12-13-*.md`) is written only
> after that review is integrated, then reviewed once more, then hardened.
> Playbooks matched (trigger: `ls ~/.claude/plans/_PLAYBOOKS/` + grep of plan keywords
> over headers): `Playbook-milestone-qc-offload-test-proof.md`,
> `Playbook-portable-repos.md`.

## 1. Why this exists

Since free-agents auto-takeovers (0.74.5+), a budget-killed paid session is normally
handed to a free successor automatically: lineage journals under
`~/.local/state/free-agents/takeovers/lineage/<root-sid>.jsonl` plus per-takeover
packages `tk-*/` (manifest.json, launch.json, handoff.md, SUPERSEDED). resume-interrupted
0.10.2 (tag 326757e) already names the ACTIVE driver and expires takeover suppression when
the source revived after the capture floor. What remains is the GAPS in that machinery —
the cases where the handover failed, never happened, or the successor itself died. Those
are the sessions nobody is driving, and they should be what resume-interrupted highlights
FIRST.

## 2. Verified current mechanism (repo ~/ClaudeWorkspace/resume-interrupted @ 0.10.2)

- `hooks/detect-interrupted.py`: `_find_takeover_successor` (line ~922, NEWEST wall→launch
  pair), `_superseded_chain_tip` (~996, follows tk SUPERSEDED markers),
  `_latest_package_for` (~1023), `_source_active_after` (~1050, expires suppression on
  post-floor source activity), `_resolve_takeover` (~1083), `picked_up_by` with
  how ∈ {resumed, marked, continued, takeover}, `_taken_over_session`,
  `_emit_lineage_taken_over` (~1891 notice), `_recommended`, hook entry `_run_auto`.
- free-agents side (read-only consumers): `bin/fa_lineage.py` (journal
  append/read/driver/gate/resumable/overdue), `bin/takeover_watch.py` (launchd
  WatchPaths on `<root>/.pending`), `portable/hooks/superseded-notice.py` (revival
  classification + stand-down), `portable/hooks/transcript-identity.py` (identity
  markers). tk packages: `manifest.json` (source.line_count / created_at = capture
  floor), `launch.json` (`window: none` = aborted/refused launch), `handoff.md`,
  `SUPERSEDED`.

## 3. Verified incidents driving the gaps

1. `4e8e3313`: launched 2026-12-11T21:50:03Z as successor of `4e07a35f`, journaled
   `superseded by: pending` at 21:55:12Z; its transcript is ONE identity-marker record
   and it has no registry entry — a launch that never produced work. A SessionStart
   notice still said "Taken over by 4e8e3313 — ended. Checking that session is likely
   the better move."
2. `214e8d1f` "Budget-killed session missing from resume list": budget-killed
   2026-12-13, present in `~/.claude/history.jsonl` (4 rows) yet not surfaced by the
   native /resume menu; the user's own last prompt asked for a direct --resume command.
   Its successor `c395d273` (window "· 28") holds the handover note in its transcript and
   in `tk-20261213020605…/handoff.md`.
3. `d2736f10` (ct-keyattr): taken over by `42b0315d` at manifest line_count 1111, kept
   working to 2151 records, budget-killed 2026-12-13T01:40Z; pre-0.10.2 the detector
   suppressed it from every surface. FIXED by 0.10.2 (waypoint `resume-interrupted-stale`).
4. Perf: `interrupted --all-projects` measured >120 s (2026-12-13 01:55Z).

## 4. Proposed gap taxonomy (priority order — proposed)

- G1 unhandled interruption (no takeover at all): baseline candidate.
  Signal: classify() interrupted && picked_up_by() is None.
- G2 failed handover: a launch exists but the successor did no real work, is not alive,
  was superseded-pending, or launch.json window is none — and no live driver exists.
  Signals: journal driver() tip dead + successor transcript has_work False + no registry
  entry + SUPERSEDED `by: pending`. Should re-surface the SOURCE (or lineage tip).
- G3 successor-interrupted chain: the active driver itself died mid-work → offer the
  driver as candidate with lineage label.
- G4 stale-lineage revival: FIXED in 0.10.2 — consume, don't rebuild.
- G5 live-driver demotion: driver alive ⇒ the killed source is demoted to a side-note;
  the notice leads with "X is driving", never offers the killed session as top result.
- G6 /resume-invisible sessions: transcript exists but the native menu misses it →
  print the explicit `claude --resume <sid>` / `interrupted tail <sid>`; allow listing
  taken-over rows on demand (e.g. `list --include-picked-up`).
- G7 stalled live driver: driver alive but idle since its wall past the dead-man grace
  → "no progressing driver" notice; offer the lineage tip.
- G8 bounded cross-project gap scan: the hook is project-scoped but lineages are global;
  any global scan must be mtime-bounded (~48 h) to stay under the 120 s perf ceiling.

## 5. Questions for the reviewer

1. Root-cause check: is §2–3 right? Anything mis-classified?
2. NEW gap candidates the taxonomy misses? Angles to consider: same source walled in
   several journals (multi-lineage); recovered-then-walled-again; `route: handover` vs
   auto launch; holds overdue (`held` past cap, never released); delta/ack loss
   (successor never acked a standdown); forked transcripts sharing uuids across
   lineages; Desktop 3P sessions (transcript outside projects/); headless sdk-cli
   sessions (currently excluded by default); other project dirs of the same repo
   (worktrees); takeover of a LOCAL-lane session; key-switch mid-lineage; the 12 h
   inbox-watcher deadline expiring; inbox `done/` accumulation.
3. Priority adjustments: which G ranks higher/lower? Is any G not worth building?
4. False-positive risks for the G2/G7 signals — what would make them fire wrongly?
5. Notice wording (G5): what should the banner say when the driver is alive vs
   ended-after-doing-work vs never-started?

## 6. Constraints (non-negotiable for whatever gets built)

- Repo: resume-interrupted (haiggoh plugin). python_floor 3.9 + shell_floor 3.2 via the
  door kit (0.10.1); rebuild `portable/` after hook changes; no literal home paths or
  plugin-cache versions anywhere (Playbook-portable-repos).
- Every script supports --help; a set-but-invalid env override aborts loudly.
- `tests/test_detect.py` is script-style (sys.exit at module level) — run
  `python3 tests/test_detect.py`, NOT pytest (waypoint `resume-interrupted-test`).
- TDD: failing test first, then implement, then green; mutation-check every new guard.
- Milestone QC: an out-of-family /offload dispatch at each named milestone
  (Playbook-milestone-qc-offload-test-proof).
- Branch in a git WORKTREE (the canonical checkout is reached via the dev symlink
  `interrupted`, so its branch is global state); stage by path only; free-lane commit
  trailers; ship via `bin/rtc-ship.sh` as 0.10.3 (plugin.json + CHANGELOG + tag + GH
  release + plugin refresh + dogfood the installed copy).

## 7. Out of scope

- Any change to free-agents itself (separate repo/owner) — consume its journals and
  packages read-only.
- The native /resume menu (harness-owned).
- Shipping-machinery changes.

## 8. Reviewer instructions (for the independent reviewing session)

1. Read this spec fully, then verify its claims against the real state where useful:
   `hooks/detect-interrupted.py` and `tests/test_detect.py` in
   `~/ClaudeWorkspace/resume-interrupted`; the lineage journals and tk packages under
   `~/.local/state/free-agents/takeovers/`; the free-agents sources in
   `~/ClaudeWorkspace/free-agents` (`bin/fa_lineage.py`,
   `portable/hooks/superseded-notice.py`, `portable/hooks/transcript-identity.py`); the
   waypoint store via `waypoints.py show resume-interrupted-specialize`.
2. Answer the five questions in §5, with file:line evidence for every claim.
3. Brainstorm NEW gap candidates beyond the G1–G8 taxonomy (each: detection signal +
   suggested priority), plus priority adjustments to G1–G8.
4. Write your complete review to
   `~/ClaudeWorkspace/resume-interrupted/docs/2026-12-13-handover-gaps-glm53-review.md`
   with exactly these sections: Verdict, Root-cause check, New gap candidates, Priority
   adjustments, False-positive risks, Notice wording, Not worth building. The LAST line
   of the file must be the literal: DONE-REVIEW
5. Your final chat message must also end with the literal line: DONE-REVIEW

Standing rules for the reviewer: write ONLY that one review file — no commits, no
tests, no code or spec edits; never touch `~/.claude/plugins` or the plugin cache;
never kill, restart, or reconfigure any process on ports 4141–4190 or 8000–8010 (live
session proxies run there); never launch another remote session; never run
`remote-session.sh --stop`.
