# Review: handover-gaps spec (independent reviewer, 2026-12-14)

Reviewer: free session per spec §8 (GLM 5.3 Flash lane). All claims below were
re-verified against the live machine: `hooks/detect-interrupted.py` @ 2,774 lines,
`tests/test_detect.py`, 25 lineage journals + 127 tk packages under
`~/.local/state/free-agents/takeovers/`, the free-agents sources, and the waypoint
store (`waypoints.py show resume-interrupted-specialize`).

## Verdict

**Approve with corrections — the taxonomy is real and evidence-grounded, but four
things must change before the plan is written.**

1. **Ship version is stale**: spec §6 says "ship as 0.10.3", but the repo is already
   at 0.10.3 (`plugin.json` version = 0.10.3; CHANGELOG head = `[0.10.3] — 2026-12-14 —
   door-kit shim no longer loops on itself`). This work must ship as **0.10.4** (or
   0.11.0 if the notice-wording changes are treated as a feature).
2. **214e8d1f is G6, not a handover gap**: its successor c395d273 did real work
   (1,944 records, 105 assistant replies, 2026-12-13T02:13Z → 23:45Z, verified) — the
   handover SUCCEEDED. The incident is purely "native /resume menu can't see it" (G6).
   Building G2 machinery on this incident would test the wrong signal.
3. **Add G9 (wall-without-launch)** — verified live in the journals, currently missing
   from the taxonomy (see New gap candidates).
4. **G8 is a constraint, not a feature** — keep it as the perf envelope on whichever
   global scan ships, not as a separate backlog item.

Recommended build order: G2+G5 (one unit — the notice-wording layer is the G2
deliverable) → G6 → G9 → G3 → G7 → G8-as-constraint. G1 needs no build (baseline
already works, see below); G4 stays consumed-not-rebuilt.

## Root-cause check (spec §5 Q1)

§2's mechanism map is **accurate to the line**. Verified:

- `classify()` at `detect-interrupted.py:593` returns reason ∈ {limit-kill,
  api-error, connection-drop} from `_error_kind`, plus mid-tool (:659), stalled
  (:678, :681, :683), between-turns (:691). `_ERROR_KILL_REASONS = ("limit-kill",
  "api-error", "connection-drop")` at :143.
- `_find_takeover_successor` :922 (newest wall→launch pair), `_superseded_chain_tip`
  :996, `_latest_package_for` :1023, `_source_active_after` :1050, `_resolve_takeover`
  :1083, `_taken_over_session` :1252, `picked_up_by` :1307 with uncached body checking
  in order: resumed_after_kill → marks → uuid-continuation → takeover (the four `how`
  values exactly as spec'd), `_recommended` :1612, `_emit_lineage_taken_over` :1889,
  `_run_auto` :2698. Priority chain in `_run_auto`: recommended → lineage notice →
  orphaned notes → idle side-notes.
- free-agents side verified present with the claimed roles: `bin/fa_lineage.py`
  (`journal_path` :38, `driver` :79, `gate` :94, `resumable` :103, `overdue` :306,
  `driver_stalled` :517), `bin/takeover_watch.py` (launchd `WatchPaths` on
  `<root>/.pending`, plist template :88–90), `portable/hooks/superseded-notice.py`
  (revival classification §0.75.0, `_open_holds` :235, stand-down dedupe via
  `.stand-down-noticed/<sid>` :21), `portable/hooks/transcript-identity.py`
  (`FREE_AGENTS_SESSION_IDENTITY_V1` marker).

Incidents, re-verified:

1. **4e8e3313 — confirmed exactly.** Journal `lineage/4e07a35f-….jsonl`: wall
   2026-12-11T21:50:02Z → launch 21:50:03Z (route nvidia-mistral-large4) →
   `{"by":"pending","kind":"superseded","sid":"4e8e3313…","ts":"2026-12-11T21:55:12Z"}`.
   Transcript is **exactly 1 record** (a `FREE_AGENTS_SESSION_IDENTITY_V1` marker,
   mistral-large-4-1t-a52b); no registry entry (grep over `~/.claude/sessions/*.json`
   found none). The spec's G2 poster child is real.
2. **214e8d1f — confirmed, but reclassify as G6.** 4 history.jsonl rows, last user
   prompt verbatim "can you give me a direct --resume command for it?"; transcript
   ends in `API Error: 422 Budget has been exceeded! Key=Joyia-Code-M4m (sk-...YxHg)`
   at 2026-12-13T02:05:51Z; tk-20261213020605-033302f7 manifest (source.line_count
   222, AI title "Budget-killed session missing from resume list"); launch.json:
   successor c395d273, verify DELIVERED+READ. **c395d273 did 105 replies of real work
   over 21 hours** — so the handover worked; only the /resume-visibility gap (G6)
   remains. Note the kill is a **422**, not a 429 — classify() keys on the error-turn
   shape, not the status code, so this is fine, but any G2/G6 test fixture should use
   the 422 wording since that is what budget kills actually emit.
3. **d2736f10 — confirmed and sharper than stated.** TWO takeover packages exist:
   tk-20261212223218 (successor 42b0315d, manifest line_count **1111**, created
   2026-12-12T22:32:18Z) and tk-20261213014043 (successor 07358ddf, line_count
   **2146**, created 2026-12-13T01:40:43Z — 8 s after the 01:40:35Z kill). Transcript
   is 2,151 records; kill text `API Error: 422 Budget has been exceeded!
   Key=Joyia-Code4`. `_source_active_after`'s docstring (:1050) cites exactly this
   2146→2151 death-records shape, and `_find_takeover_successor`'s docstring (:922)
   cites d2736f10 reporting 42b0315d instead of live 07358ddf — the 0.10.2 fix and its
   regression case are one and the same incident. G4 "consume, don't rebuild" is
   correct; the fixed-in-0.10.2 claim checks out (CHANGELOG 0.10.2 entry).
4. **Perf — plausible, scale verified.** 782 transcript files across 4,962 project
   dirs, 2.9 GB total; the >120 s measurement (2026-13-13 01:55Z, also in the
   waypoint) is consistent with full-file re-reads (`classify` per file, plus
   `_find_continuation_by_uuid`'s whole-file reads at :1288–1312).
   `_PICKED_UP_CACHE` (:1384) only caches within one process.

Two root-cause facts the spec misses:

- **`_taken_over_session` gate crack**: :1256–1258 requires
  `_terminal_kill(info)` (reason ∈ the three kill reasons). A stalled/mid-tool source
  that a takeover picked up is skipped by `_recommended` (picked up, :1630) AND by the
  lineage notice (not a terminal kill) — it is silently invisible. Fix belongs in the
  G2/G5 wording work (generalize the cause line), not a new mechanism.
- **Cross-project is live, not hypothetical**: the six incident transcripts span two
  project dirs (home and `-…-wt-ct-keyattr`); d2736f10's successor 42b0315d lives in
  the HOME project dir while its source is in the worktree's. Journals are global
  (`FA_TAKEOVER_DIR`, :873) so pickup works cross-project, but
  `_find_continuation_by_uuid` and the whole notice surface are per-project.

## New gap candidates (spec §5 Q2 + brainstorm)

From verified journal/package shapes — each with detection signal and suggested
priority:

- **G9 wall-without-launch (capture landed, launch never did) — HIGH.** Verified
  live: in `lineage/4e07a35f-….jsonl`, wall `tk-20261211215011` at 21:50:11Z has **no
  paired launch** (the next event is a delta to the older successor, then the
  superseded-pending record). `_find_takeover_successor` (:941–961) leaves such a wall
  in `pending` forever — correct for driver-naming, but nothing anywhere notices "the
  source was walled and nobody was ever launched". Additionally, 4 of 127 launch.json
  files carry `"window": "none"` (e.g. tk-20261213020733, tk-20261213015530,
  tk-20261210125247, tk-20261213003401) — the aborted/refused-launch shape the spec
  anticipated is real. Signal: newest wall for sid has no paired launch / chain-tip
  launch.json has window "none" or no successor_session_id, AND
  `_source_active_after` is False since the wall. This is G2's sibling that fires
  BEFORE any successor exists; the source is truly un-owned. Priority: high — it is
  the only fully-unowned state in the taxonomy.
- **G10 hold-expired-never-released — MEDIUM-LOW.** Verified shape: `held` events
  carry `cap_at` (4e07a35f journal: held 02:00:53Z, cap_at 02:10:43Z) and the
  free-agents side already computes overdue (`fa_lineage.overdue`, :306). Signal:
  newest journal event for sid is `held` with cap_at < now and no subsequent
  `released`/`launch`. Consumer-only (§7 bounds us to read-only); cheap because
  fa_lineage does the math. Priority: medium-low — real, but the producer will
  usually release; surface only.
- **G11 unacked delta/stand-down — LOW.** Verified: journals pair
  `delta`→`ack` with multi-minute lags (4e07a35f: standdown 02:09:40Z acked
  02:17:19Z). An unacked terminal delta = "the successor never saw the handoff
  note". Signal: last delta to successor has no matching ack AND successor
  transcript lacks the delta's content. Cheap from the journal alone; repair is
  free-agents' business, surfacing is ours.
- **G12 multi-takeover lineage context — MEDIUM.** One journal held SIX takeovers of
  4e07a35f across three days, routes nvidia-mistral-large4 / paid:Joyia-Code2 /
  paid:Joyia-Code / resume. Newest-pair naming is correct, but the notice shows ONE
  bare sid with no history ("2 later takeovers also exist; current driver X").
  Also note the `route: "resume"` shape — the successor is the SAME sid re-launched;
  wording should not call that a "successor". Priority: medium, wording-level.
- **G13 headless successor deaths — LOW (opt-in).** `_headless` (:586) excludes
  entrypoint "sdk-cli" by default (user decision 2026-11-29, documented there). If a
  takeover successor launched headless and died, the chain is invisible to the
  notice. The CLI already has `--include-headless`; extend the same opt-in to the
  lineage chain rather than changing the default.
- **G14 Desktop-3P / non-projects transcripts — DEFER, needs evidence.** No
  Desktop-session transcript was found outside `~/.claude/projects` in this pass, so
  the claimed gap is unverified. Do not build until one real instance exists; record
  the check (nothing found, date) so the deferral is honest.
- **G15 successor-transcript-grew-after-failure (G2's timing crack) — fold into G2.**
  A 1-record stub is a snapshot: if the successor transcript is still being written
  (mtime recent), has_work=False is provisional. Verified counter-example: 4e8e3313
  never grew (2+ days old). Signal fix: require successor mtime older than a grace
  window (reuse `limit_constraint_stale`'s pattern) before declaring a failed
  handover. No new mechanism — a guard inside G2's condition.
- **G16 inbox-as-unread-instructions signal — LOW, stretch.** `inbox/` holds 10+
  per-successor dirs while `inbox/done/` is empty (verified) — deltas never move.
  Out of scope to fix (free-agents owns rotation), but the detector may READ
  `inbox/<succ>/*.md` as "successor had instructions it may never have consumed" —
  an extra G2 signal, not a feature.

## Priority adjustments (spec §5 Q3)

- **G6 up — it is the only gap with a verbatim user complaint on record**
  (history.jsonl: "can you give me a direct --resume command for it?"). It is also
  the cheapest: `list --include-picked-up` + printing the explicit
  `claude --resume <full-sid>` line. Note the memory rule: list rows show 8-char ids
  that are NOT resume-able prefixes, so the explicit-resume print must carry the FULL
  sid from `--json`.
- **G2 up relative to G3**: G2 has a verified live instance (4e8e3313) plus the four
  window:"none" packages; G3 (successor-interrupted chain) has no verified instance
  in any journal read — build it after G2, from the same `fa_lineage.driver()`
  plumbing.
- **G5 is not a separate build**: it is the wording layer over G2/G3/G9 and should
  ship as one notice rewrite (see Notice wording).
- **G7 consume, don't re-derive**: `fa_lineage.driver_stalled(root, sid, now,
  grace_s, transcript_for)` (:517) already implements the dead-man check with a grace
  parameter. The detector should call it, and the grace should come from the same
  config free-agents uses (free-lane turns can legitimately run ~20 min — memory
  free-session-stall-threshold — so a hard-coded small grace will false-fire).
- **G1 needs no build**: `_recommended` (:1612) + `_emit_auto` (:1793-ish) already
  handle no-takeover interruptions; the spec's "baseline candidate" framing is right.
  Tests should cover it, code should not change.
- **G8 demote to constraint**: mtime-bounded (~48 h) global scan, hard ceiling well
  under 120 s. It is the perf envelope of G2/G6/G9's `--include-picked-up` and any
  `--all-projects` work, not an item.

## False-positive risks (spec §5 Q4)

- **G2 "has_work False"**: `classify` counts assistant replies not under
  continuation-stub context (:627–629) — an ack-only successor is correctly False,
  but the snapshot problem (G15 above) is the real risk. Guard: successor mtime
  grace window. Mutation-check target: delete the grace window → the test with a
  fresh-stub successor must go red.
- **G2 "no registry entry"**: pids recycle; `_registry_live_started_at` (:1114)
  already does ps-start matching. Reuse it — a naive "not in registry" check will
  misjudge recycled pids and, worse, will not see live-by-registry successors.
- **G2 SUPERSEDED by:"pending"**: `_resolve_takeover` (:1083) follows the chain tip;
  a G2 check that reads only the FIRST package will flag chains that progressed to a
  working tip. Any new signal must route through the same resolution (or sit inside
  `_taken_over_session`, which already does).
- **G7 grace**: free-lane turns legitimately run ~20 min (shared 40 RPM queue —
  free-session-stall-threshold). A grace under ~30 min false-fires on healthy
  sessions mid-tool. Derive from the producer's own config, do not hard-code.
- **G6 `--include-picked-up` flooding**: every historical taken-over session
  qualifies; bound by recency (reuse the `ORPHANED_NOTE_WINDOW_S` = 14-day pattern,
  :1626) or by "terminal kill + history rows + taken over" so only /resume-invisible
  candidates surface.
- **G9 wall-age grace**: a wall is normally followed by a launch within seconds
  (verified: release 02:12:10Z → launch 02:12:13Z), but a live capture may sit
  between wall and launch for a bit — require the wall to be older than a grace
  window before flagging.
- **uuid-continuation fork risk** (asked in §5 Q2): `_find_continuation_by_uuid`
  (:1267) substring-scans newer files for the last record's uuid. A FORK of the same
  session (`claude --resume` then fork, or a copied transcript) contains that uuid →
  false "continued" pickup, silently suppressing a genuinely dead session. Worth a
  dedicated test fixture (forked transcript sharing the tail uuid) even if the fix
  is only a documented caveat.
- **Route-string coupling**: journals carry routes nvidia-mistral-large4 /
  paid:Joyia-Code2 / paid:Joyia-Code / resume (verified). Do not gate any detection
  on route values — free-agents may add more; treat route as display-only.

## Notice wording (spec §5 Q5)

Current `_emit_lineage_taken_over` (:1889) knows only
`state = "alive" if session_live(succ_sid) else "ended"` (:1900) — a never-started
successor (4e8e3313) renders as "ended. Checking that session is likely the better
move.", which is precisely the misleading notice the spec quotes. Three states, three
wordings — the successor's work-count comes free from `classify`:

1. **Alive and driving (G5)**: "Taken over by <sid8> — ALIVE and driving the work.
   Do not resume the killed session; look at the successor." Never offer resume or
   takeback while alive. (The current text is close but "alive" should say DRIVING —
   the waypoint records exactly this.)
2. **Ended after doing work (G3)**: lead with the lineage tip, not the dead source:
   "Its successor <sid8> ended after real work (N replies, last activity HH:MM).
   Resume that one: `claude --resume <full-sid>` — or take back with
   `fa-takeover takeback <sid8>`." Always print the FULL sid — 8-char prefixes are
   not resume-able.
3. **Never started (G2/G9)**: "The takeover launch never did anything (no work
   records). The unfinished work is still in THIS session: `claude --resume
   <full-sid>`." — "Checking that session is likely the better move" must NOT appear
   in this branch; it is the incident-1 complaint verbatim.

Keep: suggestion-only tone, cause taken from the transcript's own reason (the
:1895–1898 map is already right), boxed-banner formatting, and the
`limit_constraint_stale` takeback hint only for limit-kills.

## Not worth building

- **Re-implementing driver/hold/stall math** — `fa_lineage.py` exposes `driver` (:79),
  `gate` (:94), `overdue` (:306), `driver_stalled` (:517); consume read-only per §7.
- **Anything against the native /resume menu** — harness-owned (§7); the explicit
  `--resume` print is the entire workaround, and it is enough.
- **Re-doing G4 (stale-lineage revival)** — fixed in 0.10.2; verified via
  `_source_active_after` (:1050) whose docstring encodes the exact d2736f10 case.
- **G14 Desktop-3P detection** — no verified instance exists; defer until one does.
- **Inbox done/ rotation (G16's fix side)** — free-agents-owned; read-only signal at
  most.
- **A watcher/daemon for gap scanning** — SessionStart hook + on-demand CLI is the
  established surface; a launchd watcher adds durable machinery (measure-twice) for
  marginal gain.
- **Version correction**: ship 0.10.4, not 0.10.3 (see Verdict item 1).

DONE-REVIEW


