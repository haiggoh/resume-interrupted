# Changelog

## [0.10.8] — 2026-12-21 — startup latency: memoized transcript reads (hook 11.6 s to ~5.5 s on the 198 MB corpus)

- Perf: the SessionStart detector re-read and re-parsed whole transcripts once per candidate
  session (measured 75.5 s in one startup, 3.3 GB read for a 198 MB project). Reads are now
  memoized per file identity `(path, mtime_ns, size)`: `classify()` (returns a private copy),
  the lineage journals, and the live-session registry files (the directory listing and the pid /
  start-time liveness checks stay live on every call). The continuation lookup builds one
  uuid-token set per newer transcript instead of re-reading each one per candidate, and finds the
  last uuid by scanning from the end. On the frozen 198 MB snapshot: output byte-identical in
  every A/B pair, reads 3.3 GB -> 0.7 GB (0.21x), file opens 0.17x, peak RSS 789 -> 424 MB,
  wall 11.6 s -> ~5.5 s on a quiet machine (noisy under load; the read volume is the stable
  metric).
- Behaviour change: a trailing non-object JSON line (for example `[1, 2]`) in a transcript used to
  crash the continuation lookup (`rec.get` on a list), so the hook printed nothing. It is now
  skipped like any other unparseable line.
- Fix (found in review before release): the last-uuid scan splits lines on `\n` only, exactly like
  the loop it replaced. `splitlines()` would also have split on a raw U+2028 / U+2029 / U+0085
  inside a record (JSON allows them unescaped), skipping that record and picking an earlier uuid.
- Tests: +21 checks (memo key parts, vanished file, whole-file tokens, non-object lines, corrupt
  registry, U+2028), each mutation-checked RED; out-of-family review by a free model.

## [0.10.7] — 2026-12-18 — prune-temp: quarantine-then-purge corpus cleanup

- New CLI: `interrupted prune-temp` — the throwaway-corpus cleanup. Dry run by
  default (candidate table + totals; changes nothing). Age is
  `max(dir mtime, newest file mtime)` read over the WHOLE tree (`subagents/`
  included), so a live session appending to an old transcript is never a
  candidate. Hard floor 7 days (refused below it), default 14. `--apply`
  writes the manifest first, then renames candidates into
  `<state dir>/quarantine` — same-volume only (`st_dev` checked before
  anything moves), never inside the projects root, one held batch at a time,
  with a stats re-check immediately before each move. `--purge` deletes only
  manifest-named entries unchanged since the move (vanished → skipped with a
  warning; changed → kept and still listed); entry names are normalised so an
  entry can never target the quarantine root; when nothing moved the manifest
  is removed, so the next `--apply` is never blocked. The hook path is
  unchanged and still never writes.
- Hardened after the M2 QC dispatch (Gemini 3.8 Flash): `os.walk(onerror=raise)`
  so an unreadable subtree keeps its dir OUT of the candidates instead of
  silently looking stale (data-loss path); manifest writes are atomic
  (`_write_manifest`); purge's empty-root guard. Suite 496 checks, 0 failed;
  23-mutant battery all RED on their targeted checks.
- Real-state receipt (worktree hook, live corpus, 3 runs): whole-hook CPU
  4.2–4.4 s per run. The wall figures are NOT usable as a comparison — the
  machine ran at load 35–53 (20 users) for all three runs (3.0–6.6 min wall
  against 4.3 s of CPU, i.e. I/O starvation). 0.10.6's receipt was 2.60 s wall
  at load 12–15; part of the difference is the corpus itself (~855 throwaway
  dirs/day). The ≤ 3 s wall goal therefore stays load-dependent and unproven
  at quiet load — a low-load re-measure is queued as the follow-up.
- Limit: the suite's `T7b-newest-first` check (the foreign-gap scan budget,
  default 2.0 s, fail-open on expiry) can fail under extreme machine load —
  observed once at load 47.8, green at load ~10. Tracked as waypoint
  `resume-interrupted-t7b-suite`.

## [0.10.6] — 2026-12-17 — takeover package lookups answered from an index

- `_latest_package_for` (the takeover-package lookup behind `takeover_outcome`) no longer
  re-lists every `tk-*` package and re-reads each one's `SUPERSEDED` and `manifest.json` on
  every call. It is answered from a per-process index built in one pass over the takeovers
  root and rebuilt only when a fingerprint (root mtime + every package directory's mtime)
  changes. Answers are unchanged: a differential test compares it with a verbatim copy of
  the 0.10.5 scan (newest wins, non-blank `SUPERSEDED` skips, `max(created_at, dir mtime)`
  key, strict `>` so equal keys keep the earlier `os.listdir` entry, unusable `created_at`
  plus unreadable mtime = never returned, non-string `session_id` never matches or raises).
- Measured on the live corpus, 10 calls, alternating old/new, load 12-15: 0.77 s → 0.11 s
  and 7.41 s → 0.26 s in `_latest_package_for`; whole-hook wall 3.24 s / 8.62 s → 2.60 s /
  3.30 s. (0.10.5 profiled 5.1 s per call at load 28 on 2026-12-16.) NOT addressed, and now
  the larger share: `_find_continuation_by_uuid` (~1.1 s over 13 calls) and ~2.4 s of CPU
  parsing transcripts, so the 3 s whole-hook goal is borderline, not guaranteed.
- Limit: the fingerprint sees a package added or removed and a file CREATED inside a
  package (`SUPERSEDED`, `launch.json`); a file rewritten in place inside an existing
  package is not detected (packages are write-once by design).
- Test-only: the v0.6.0 batch-F liveness fixtures registered `startedAt` as a wall-clock
  "now" captured mid-suite, which the hook only accepts within 120 s of the process start
  `ps` reports, so the suite failed 5 checks whenever it reached them late (449 passed / 5
  failed at load 24-43 on 2026-12-17). They now use the ps-visible start (464 passed / 0
  failed).

## [0.10.5] — 2026-12-16 — bounded cross-project scan

- The hook-path cross-project scan (the "interrupted and unowned" line) is bounded by a
  wall-clock budget instead of only a file count: `FOREIGN_GAP_BUDGET_S` (default 2.0 s,
  env `RESUME_INTERRUPTED_FOREIGN_BUDGET_S`; `0` skips the scan; invalid or negative warns
  once naming the variable and uses the default). The deadline is checked per project dir,
  before each classify and before each pickup check, so the bound is budget plus one
  candidate; on expiry the scan returns nothing, fail-open. Measured on the live corpus
  (7,061 project dirs): the scan branch fell from 24.5–82 s profiles to 0.50–0.54 s wall.
- The scan is newest-first with early exit: candidates are collected by stat only, sorted
  (newest mtime, then project dir, then path), and classified in that order — the first
  survivor is by construction the newest, and pickup detection stops after one call. The
  400-file cap now keeps the NEWEST 400 candidates (it bounds work; the budget bounds time).
- Behaviour change: temp-prefix project dirs (`-private-var-folders-`, `-var-folders-`,
  `-private-tmp-`, `-tmp-` — ~98% of the corpus, measured) are skipped by the cross-project
  scan only, so a session whose cwd was a temp dir is never surfaced by the cross-project
  line (it still appears in `interrupted --all-projects`); equal-mtime ties inside one
  project dir now resolve to the smallest path instead of listdir order.

## [0.10.4] — 2026-12-14 — handover gaps: failed takeovers, unlaunched walls and driver-aware notices

### Changed — a takeover suppresses only while it is EFFECTIVE; the notice names the driver's real state

- Takeover takeover evidence now classifies into five outcomes — `none`, `stale`,
  `unlaunched`, `effective`, `failed` (precedence in that order) — via a new
  `takeover_outcome()` built on the 0.10.2 journal/package helpers. Only an **effective**
  takeover (a live successor, one with real work, or one still inside its grace window)
  suppresses a killed session; a **failed** handover (a launch that never did anything) or
  an **unlaunched** wall (a capture whose chain tip has no successor, including aborted
  `window: "none"` launches) no longer hides the source — the source is offered again,
  labelled, with the ready `claude --resume <full session id>` command. The misleading
  "Taken over by <sid> — ended. Checking that session is likely the better move." notice
  for a successor that never started is gone.
- The SessionStart notice's lineage state is now three-way worded from that outcome:
  **ALIVE and driving** (never offers the killed session), **ended after N replies**
  (offers the driver, full sid), or **never started** (offers the source, full sid). A
  source killed by a stall or mid-tool — not only a limit kill — now reaches the lineage
  notice, with the transcript's own cause wording.
- `interrupted tail <id>` prints `resume      claude --resume <full id>`; new
  `interrupted list --include-picked-up` shows the suppressed picked-up sessions (marked /
  resumed / continued / effective takeover) with their pickup, their takeover outcome and
  their full-sid resume command, bounded to the last 14 days; `--json` rows carry
  `takeover_outcome`.
- Side notes, information only: a takeover hold past its cap with no release, a successor
  that never acked the last handoff delta, and a takeover driver that is alive but idle
  past a 30-minute grace (free-lane turns legitimately run ~20 min, so a shorter grace
  would false-fire).
- One bounded cross-project line on the hook path: when the project pass finds nothing, a
  48-hour mtime-bounded scan (400-file cap; `/subagents/` and the maybe-running hedge
  excluded) names at most the newest unowned session with its resume command — the hook
  keeps its startup latency budget that a full `--all-projects` walk blew.

### Fixed

- When a source is re-walled after a takeover, the NEWEST wall is the active capture: an
  older pair's launch is obsolete for it, and the chain tip's still-driving successor
  restores the outcome. `_lineage_of_successor` pairs walls and launches by tk, so an
  interleaved wall from another session cannot misattribute the source.
- 87 new tests (hook-path fixtures included: hook JSON in -> `_run_auto` output asserted,
  not only direct emit calls); guard mutations for every new branch (grace floor, aborted
  tip, mtime bound, cap_at, recency, effective misclassification) verified RED. Three
  out-of-family validator dispatches (M1: Gemini 3.8 Flash, M2: Gemini 3.8 Flash, M3:
  StepFun Step 5 Preview) each ran against real journals/packages and all confirmed
  findings are fixed. Gate 438/438 + shortcuts + doors + portable --check.

## [0.10.3] — 2026-12-14 — door-kit shim no longer loops on itself

### Fixed
- **`bin/door-kit` can no longer exec itself.** The shim ended in a bare `exec door-kit "$@"`; when it or another plugin's identical shim came first on PATH it re-exec'd itself forever and a ship's `door-kit check` gate hung with no output (2026-12-13: 17 min). It is now a verbatim copy of run-to-completion's `install/door-kit-shim.sh` (1.16.1; cmp-verified): it skips its own directory and every `door-kit` on PATH carrying the `shim to the door-kit tool` marker, execs the first real tool, exits 127 with one line when only shims are found.
- Verified in this repo: two old-style shims first on PATH -> real tool rc 0 in under 1 s; `bin/door-kit check .` passes in under 1 s; old shim under the same PATH still hangs (timeout rc 124); shims-only PATH -> 127 immediately.

## [0.10.2] — 2026-12-13 — takeover suppression names the ACTIVE driver and expires on revival

### Fixed — a takeover now suppresses only while it is the ACTIVE one and the source stayed quiet

- The takeover route of picked-up detection returned the FIRST wall->launch pair in the
  lineage journals; on an append-only journal that is the OLDEST takeover, so a dead
  successor stayed the named driver after newer takeovers launched (d2736f10 reported
  42b0315d instead of the live 07358ddf). The NEWEST pair now wins, and launches pair
  with their wall by tk, so interleaved journals cannot name another session's successor.
- SUPERSEDED package markers are followed to the chain tip (cross-session chains
  included), and a launched takeover package binds even when the journal has no launch
  event; a vanished chain-tip dir falls back to the newest package for the source.
- Suppression expires when the source transcript shows activity after the takeover's
  wall/created_at — a revived session is a resume candidate again. Kill records
  (isApiErrorMessage/apiErrorStatus), tool_result bookkeeping, last-prompt markers and
  command-stdout echoes do NOT count as activity; the package dir mtime is the floor
  when created_at is unparseable.
- 15 new tests (RED-first where the bug was real); 16-mutant battery all RED on the
  expected assertion; full gate 390/390 + shortcuts + doors + portable.

## [0.10.1] — 2026-12-13 — dependency floor: both doors routed through the door kit

### Fixed — both doors now meet the floor contract (never SILENT, never CRASH)

- The floor rollout audit found both doors failing the dependency floor: the SessionStart
  hook was SILENT at both floors (the old `2>/dev/null || true` in `hooks/hooks.json`
  turned a missing `python3` into exit 0 with no output — the contract's worst failure),
  and `bin/interrupted` CRASHed at the base floor (`line 39: exec: python3: not found`).
- `bin/interrupted` is now a POSIX sh door wrapper (vendored `lib/door` kit, cc-door
  shape): it finds a Python ≥ 3.9 — `PATH` first, Apple's installer shim excluded without
  the Command Line Tools, then a private uv-fetched Python — and execs
  `hooks/detect-interrupted.py` with that interpreter first on `PATH`. Without one it
  prints ONE reason naming the dependency and the root-free route: stderr + exit 1, or,
  on a TTY, offers the private-uv fetch once per session (remembered via the session
  marker; a visible re-offer per session, never a silent download).
- `hooks/hooks.json` routes through the door (`sh …/bin/interrupted --hook`): missing
  Python → ONE reason once per session on stdout, exit 0 — the session never breaks and
  the floor probe classifies WORKS, not SILENT. The stderr/`|| true` swallowing that hid
  every failure is gone; the door itself guarantees the never-breaks contract.
- The kit ships in `portable/` too (the portable hook command repoints
  `bin/interrupted` → `scripts/interrupted`, no top-level `bin/`); a `bin/door-kit` shim
  lets rtc-ship's drift gate verify the vendored copy at ship time.
- New `tests/test_doors.py` (routing pin; reason path: one line / once per session /
  rc 0 / a stub curl never invoked; happy path; kit-sourcing guard) and
  `tests/test_doors.sh` (both doors probed at the base floor via
  `floor-sandbox.sh macos --probe`, asserting WORKS/REASON — never a skip).
  `rtc-ship.json` declares `shell_floor: "3.2"` + `python_floor: "3.9"` with the door
  tests as the floor commands — declared only after `rtc-ship.sh --test-only` printed
  `python floor (3.9): pass` and `shell floor (bash 3.2): pass` (receipt in the commit
  message). RED-first: old-code probes were SILENT (hook) + CRASH 127 (CLI) with 10
  failing door tests; four mutations (hooks.json revert, stderr reason, marker bypass,
  planted curl) each turned a specific guard RED before restore.

## [0.10.0] — 2026-12-10 — obs 0188 + 0224: tail #N=1-based line + uuid + --full/--record lossless; no-arg shim/hook contract pinned

### Added — the `interrupted tail` view is now addressable and lossless

- obs 0188: `#N` in the tail is now the **1-based JSONL line number** (stated in the header), every row carries its record `uuid`, `--full` untruncates all text, and `--record <N|uuid>` prints one full raw record. The `--json` form carries the same uuid + line index, so the parseable form leads back to the lossless source. SKILL.md documents `--record`/`--full`.
- obs 0224: the no-argument contract is pinned through the REAL PATH shim (bare `interrupted` = CLI `--list`) and the installed hook file (no args + hook JSON on stdin = hook mode) in `tests/test_shortcuts.py`; SKILL.md notes that dogfooding a release must drive CLI scenarios through the shim and hook scenarios through the installed hook file, asserting the installed version.
- Tests: 10 new checks in `tests/test_detect.py` + the shim/hook pin in `tests/test_shortcuts.py`. Mutants RED-checked (0-based index / no uuid, no --full, no --record). Gates: detect 372/372, shortcuts PASS, portable 8/8.
- Pre-existing debt, untouched: SKILL.md body is 3966 words, over the 1500 SKILL-BUDGET (was already 3964 before this change).

## [0.9.1] — 2026-12-08

### Fixed — crash-proofing and contract hardening from the post-release review

- A picked-up marks file whose values are not objects no longer crashes the CLI
  (`mark-picked-up` output or any list/hook run); corrupt entries fail open.
- Lineage-journal lines that are valid JSON but not objects are skipped like
  unparseable lines — valid `wall`/`launch` events around them still bind.
- `idle_since` tolerates records with `"message": null`.
- A `--by` session id containing glob metacharacters is matched literally (and the
  exact `<id>.jsonl` is preferred over a prefix glob).
- The "N other unanswered prompts" hint no longer counts picked-up sessions.
- An invalid `FA_TAKEOVER_DIR` / `RESUME_INTERRUPTED_STATE_DIR` override now warns
  once on stderr instead of being silently skipped.
- `getmtime` on files deleted mid-scan can no longer crash the list/hook paths.
- `picked_up_by` results are cached per (path, mtime) within a process, removing the
  per-row transcript re-reads on large project folders.
- Docs: the module docstring no longer claims unqualified read-only.
- Tests: the suite always overrides the takeover/state env vars (a live value could
  previously leak in), and the 0.8.4 liveness check uses a real process start time
  instead of a wall-clock timestamp (flake at the ps-tolerance boundary).

## [0.9.0] — 2026-12-07

### Added — never offer a session whose work was already picked up

- A session whose work was already continued is suppressed from the SessionStart notice,
  `recommended`, `list` and `tail`, when any of four routes says so: **resumed** after its
  kill (the live registry entry's `startedAt` is AFTER the kill — a manual
  `claude --resume`/in-app `/resume`, not a lingering corpse), **marked** via the new
  `interrupted mark-picked-up <old-sid> --by <new-sid>` (the tool's first writable path: the
  picked-up marks file, atomic, 0600), **continued** under a newer transcript that shares
  its last record uuid (a resumed fork), or **taken over** by a free-agents takeover
  successor (lineage journal via `FA_TAKEOVER_DIR`; absent → today's behaviour). The 0.8.4
  rule — the kill outranks the registry — is unchanged for true corpses, now tested against
  a real live process whose start precedes the kill.
- The picker-upper is offered instead, labelled `continuing "<old title>"`, when it is
  itself interrupted — the newest context wins.
- A resumed-but-idle session — resumed, but no assistant work since — is never a
  candidate: one side-note line after the candidates, verbatim: "<title> (<sid8>) was
  resumed at HH:MM but has done nothing since. You may want to look at it."
- A limit-killed session with a takeover lineage gets a driver-naming notice
  ("Taken over by <sid8> — alive|ended") that offers to check the successor instead of
  resuming; before a reset it never suggests resuming the killed session; after a reset it
  offers `fa-takeover takeback <sid8>` as one option. A dead takeover successor's notice
  names its lineage, so the resumer never assumes it was the sole successor.
- `--json` gained `picked_up_by` (items and `tail`) and a top-level `resumed_idle`;
  `tail` reports a picked-up session instead of implying a resume.
- SKILL.md: after resuming X in this session, run `interrupted mark-picked-up X --by <this
  sid>`; the side-note and lineage wording are documented there.

## [0.8.8] — 2026-11-30

### Changed — finding a session by its window title (skill guidance)

- The `📡 <model> · <xx>` name lives in `custom-title` records inside the transcript (or the session's
  `custom-title.json` sidecar), JSON-escaped: the separator may be written literally or as `·`. The skill now
  says to decode the record before matching — a text grep for one spelling finds nothing — and to prefer an exact
  match over a prefix match.
- A name with a collision suffix is often a RESUMED FORK: a new session id whose transcript copies the original's
  history and shares its message uuids (distinct from the session's own `subagents/`). Map the forks first and act
  only on the named copy's unique tail; the work usually continued in the fork (task-observer observation 171).

## [0.8.7] — 2026-11-29

### Changed — headless transcripts no longer flood the interrupted list

- `list`, `recommended`, the orphaned-queued-notes check and the SessionStart notice now skip
  headless transcripts — those whose records carry `"entrypoint":"sdk-cli"` (a `claude -p` run,
  e.g. a free-lane background worker or a probe). They are not interrupted work, and 67 of the
  last 396 transcripts on one machine were of this kind (user decision 2026-11-29).
- `--include-headless` shows them again. Transcripts with no `entrypoint` field (older files)
  stay listed, and `tail <id>` is explicit, so it is never filtered.

## [0.8.6] — 2026-11-19

### Fixed — targeted resume: `tail` argument order, cross-project lookup, skill arguments

- `interrupted`: the subcommand may now come after options. `interrupted --project P tail ID`
  failed with `unknown argument tail` because only `argv[0]` was checked, while the skill
  teaches options-first.
- `interrupted tail <id-prefix>`: when no `--project`/`--dir` is given and the current
  project's folder has no match, it now searches EVERY project folder (session ids are
  unique). A prefix that matches in several folders is a loud `ambiguous` error. An explicit
  `--project`/`--dir` stays strict, and `tail --all-projects` skips straight to all folders.
- `SKILL.md`: new `argument-hint` and a "Targeted invocation" section before everything else.
  `/resume-interrupted <id>` resumes THAT session via `interrupted tail <id>`, with no list,
  `recommended` or candidate picker (a real case resumed the wrong, "recommended" session).
  Also documents the CLI shape and what an `unknown argument` error means on old copies.
- `portable/` rebuilt.

## [0.8.5] — 2026-11-16

### Fixed — pyright clean (0 errors repo-wide)

- `hooks/detect-interrupted.py`: the `extra` dict in `_collect_rows` is now annotated
  `dict[str, object]` (bool + str values no longer trip reportArgumentType);
  removed dead `_run_list` (nothing referenced it; the CLI owns `--list`).
- `tests/test_detect.py`: assert the `ModuleSpec`/loader are present before
  `module_from_spec`/`exec_module`; narrow the optional `limit_constraint_stale`
  result inside each check; monkeypatch via `__dict__` (pyright rejects attribute
  assignment on ModuleType, ruff B010 rejects constant-name `setattr`);
  `open(detect.__file__ or SCRIPT)`.
- `portable/` rebuilt (build-portable.py) so the shipped copy is byte-current.
- Gates: pyright 0 errors (pytest venv pythonpath), test_detect 269/269 (twice),
  test_shortcuts PASS, test_portable 8/8.

## [0.8.4] — 2026-11-16

### Fixed — a terminal API-error kill now outranks the live-registry filter

- The detector checked `session_live()` before `classify()`, so a session whose transcript
  *ends* in a terminal API error (limit-kill / api-error / connection-drop) was hidden
  whenever its launcher process still answered `kill(0)` (ps state `Ss+`) — measured
  2026-11-16: two budget-killed sessions (pids 9233/6594) never appeared in
  `interrupted list` / `recommended` / the SessionStart offer. Now `classify()` runs first
  and the registry only filters *ambiguous* tails (stalled / mid-tool / between-turns /
  clean), so a live, progressing session is still never a candidate. `tail` no longer prints
  "LIVE session -- do not double-drive" for a killed session; it says the registry process
  is alive but the transcript ended in a terminal API error (`registry_live` in `--json`).
- Recency within the actually-interrupted set is unchanged (newest first, first substantive
  non-may-running row is recommended) and now actually reachable for kills.

### Added — suggestion mode follows the invoking directory

- `interrupted` / `interrupted recommended` now print a `mode:` line (also a `mode` field in
  `--json`). Invoked from inside a repo checkout: *project-scoped*, preferring the same
  repo's project folder (resolved via the git toplevel, so a subdir cwd still lands on the
  repo's transcripts). Invoked from home or any non-repo folder: *all projects*.
  `--project`/`--dir`/`--all-projects` override explicitly.

### Changed — the skill's routine now offers candidates via AskUserQuestion

- SKILL.md: when the listing holds several plausible candidates, offer them with
  AskUserQuestion (recommended row first, labelled "(Recommended)", plus the next few
  substantive `[work]` rows; description = project + reason + dangling prompt), and state the
  applied mode to the user. Documents the kill-outranks-registry liveness rule.

- Tests: `tests/test_detect.py` v0.8.4 section (kill-vs-live-pid precedence, ambiguous-tail
  guard, recency, mode selection from repo vs non-repo cwd, SKILL.md pins). 269/269.

## [0.8.3] — 2026-11-15

### Added — Phase 5 Wave C: committed portable package (COORDINATION C1/C2)

- New `scripts/build-portable.py` (from the reviewed pilot pattern) generates the committed
  `portable/` package: same-name manifest, the skill, the SessionStart detect hook, and the
  bash launcher at `scripts/interrupted` (moved from `bin/`; it derives the plugin root as
  `SCRIPT_DIR/..`, so the verbatim copy works from `scripts/`). The skill's PATH-guidance
  sentences are rewritten for the portable layout (no `bin/` on PATH there). Emits
  `portable/PORTABLE-BUILD.json` (haiggoh-portable-build/1) and a deterministic dist zip.
- `tests/test_portable.py` pins freshness, same-name manifest, no `bin/`, the host->portable
  set (byte-identical launcher move, rewritten skill lines), closure, C2 schema, zip, and a
  functional check that the launcher prints its usage from the portable root.

All notable changes to `resume-interrupted` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

**Provenance.** This file was reconstructed on 2026-09-03, after the fact, from the complete
first-parent Git history. Each commit was read together with the release it actually shipped in —
that is, the next version bump at or after it, *not* the version its own message happens to mention,
which is usually the previous release. Release dates are the date of the commit that set
`.claude-plugin/plugin.json` to that version. Entries therefore summarise recorded commits rather
than reproducing notes written at release time.

## [0.8.2] — 2026-10-31

### Changed
- The plugin description (plugin.json, and the marketplace listing it feeds) is rewritten to describe
  the plugin's full current capabilities.

## [0.8.1] - 2026-10-31 — ⚡️: the recovery-offer context leads with the mark

- The repo's GitHub About emoji (⚡️) now leads the model-facing recovery-offer context — the
  plugin's credit moment (it just recovered a lost session). The user-visible boxed banner already
  carried the ⚡️ caps header upstream (with the VS16 presentation note); the all-clean note stays
  unbranded (idle surface). Plan 2026-10-28, §Wave 3 Task 11 — at 0.8.0 the line had drifted from
  the plan's :881 survey to :907; located fresh.
- The `bin/interrupted` CLI carries no idle banner (it prints data rows), so no CLI surface to
  brand — the plan's "CLI banner" premise decayed; recorded rather than invented.
- A ≤3-line Branding section in the SKILL.md, the plugin.json description, and the README h1 carry
  the mark; tests/test_detect.py pins the offer prefix, the unbranded-prefix absence, and the
  all-clean note's continued plainness.

## [0.8.0] - 2026-10-30

Three detection gaps closed, all measured on real interrupted sessions.

### Added
- **(T) between-turns death shape** (`hooks/detect-interrupted.py`): the last human turn was
  answered and the transcript ends in an `api-request` that never got a response — the
  session died issuing the next request. Measured 2026-10-29 (session 0a39d429, tail
  `tool_result → attachment → api-request-blob → api-request`): every prior shape checks a
  record against its completion, so this death read as "not interrupted" and a
  half-finished two-deliverable request sat unnoticed ~22h. Classified after (S): an
  unanswered prompt followed by its own in-flight request stays a stall; (E) still outranks.
- **`--all-projects`** on `list`/`recommended`: scan every project folder under the projects
  root instead of only the launch dir's — sessions run in project or worktree checkouts
  were invisible from a home launch. Rows (and JSON) carry the project folder and the
  session's custom window title (sidecar `custom-title.json`; missing/corrupt degrades to
  empty, read as utf-8 with replacement so a non-UTF-8 locale never loses a title).
  Subagent transcripts never enter the listing — depth-1 scan plus an explicit guard for
  one symlinked to project level. The scan is bounded to the last 14 days of writes
  (`RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S` seconds overrides, `0` disables, invalid is
  a loud error) so an ancient multi-GB store cannot hang it. Scan approach borrowed from
  cc-transcript's cross-project session discovery.
- `RESUME_INTERRUPTED_PROJECTS_ROOT` overrides the projects root (tests, unusual installs);
  set but not a directory is an error for `--all-projects`, never a silent fallback.

### Changed
- The skill's candidate-pick rule: **a session the user names is an instruction, not a
  suggestion** — resume it without re-litigating against the newest interrupted session,
  regardless of verdict; concurrent sessions each resume their own named target instead of
  racing to the same latest one. `not interrupted` is not `nothing to resume`.

## [0.7.0] - 2026-10-30

### Added
- `interrupted tail <session-id-or-path>`: a read-only transcript tail parser. It prints the
  detector's verdict, the last `--records N` conversational records condensed (tool calls and
  results, errors flagged), every unanswered prompt with `queue-operation` records tagged as
  such, any unanswered `tool_use`, and a reset-boundary check. `--json` gives the same as one
  object; `--chars N` clips each record. Replaces the inline python every recovery used to
  hand-roll.
- Soft dependency on audit-loose-ends: when it is installed, `tail` appends its `audit-scan.py`
  digest of the resumed session, run on the explicit transcript path (never `--last`, which
  ranks by mtime). Resolved from `RESUME_INTERRUPTED_AUDIT_SCAN` (set but unusable is an
  error), then `installed_plugins.json`, then the highest NUMERIC cache version. Absent means
  silently skipped; a crashing scanner is reported inside the digest section and never fails the
  tail. `--no-audit` opts out. `RESUME_INTERRUPTED_PLUGINS_DIR` relocates the search.

### Changed
- SKILL.md documents the precedence (E) > (M) > (S) and that a mid-tool or stalled death can
  still be a quota kill when the kill left no error turn; the reset-boundary check is offered
  for every interrupted session by `tail`, labelled with when it applies. Detector logic is
  unchanged: the precedence is now pinned by tests.

## [0.6.0] - 2026-10-26

- **A live session is never offered as a resume candidate** (batch F). The launcher's
  registry (`~/.claude/sessions/<pid>.json`) is consulted: a session is live only on
  positive evidence — a matching entry whose pid is running AND whose recorded `startedAt`
  matches the process (compared via `ps -o etime=`, since `etimes` is Linux-only and the
  `procStart` string can sit a timezone frame away from ps's locale-formatted `lstart`;
  measured live on this machine's DST boundary, 2026-10-25). Live sessions are excluded
  from the recommendation, the orphaned-note walk and the listing.
- **Registry can't answer ⇒ honest hedging**: a transcript written within 10 minutes is
  reported as "may still be running" instead of a confident stalled verdict (`may_be_running`
  in `--json`, a listing marker, and such sessions are not recommended either). An explicit
  `RESUME_INTERRUPTED_SESSIONS_DIR` override that is set but invalid is named on stderr and
  treated as absent for that run — never a silent fallthrough to the default.
- **(M) mid-tool kills**: a session whose last assistant turn emitted a `tool_use` that no
  later `tool_result` answers is now detected — a third structural shape beside (E)/(S).
  Measured 2026-10-25: a 7-hour autonomous session died in exactly this shape, matched
  neither (E) nor (S), and was invisible to every automated resume surface. New banner
  wording; no limit constraint is inferred for it.
- **Queue-record harvest**: `queued_prompts()` also reads `queue-operation` records — a
  prompt typed mid-turn can exist ONLY as such a record (absorbed into the running turn,
  never a user turn), so a user-role scan loses it entirely. Deduped against user turns.
- Tests 174 → 201 (liveness fixtures: live / dead-pid / pid-reused / no-startedAt /
  corrupt-json / invalid-override; mid-tool shapes; queue-record dedup; two mutation
  checks), all in temp dirs — the real registry is never touched.

**Tags.** Annotated tags exist from ``v0.3.0`` onward, each on the commit that set `plugin.json` to
that version. Earlier versions are deliberately untagged: they are early-development releases nobody
would cite.

## [Unreleased]

## [0.5.3] - 2026-10-25

### Fixed
- Removed a stray `_Nothing yet._` line that the 2026-09-03 CHANGELOG reconstruction left
  between the 0.4.1 and 0.4.0 sections. Cosmetic only; no entry changed.

## [0.5.2] - 2026-10-25

### Added
- SKILL.md: how to find the right session when its last prompt is not a good hint — the
  `interrupted` list orders by last prompt, so search transcripts by topic (`grep -l`
  across the session files, then read the forks under the session's `subagents/`
  directory).

## [0.5.1] - 2026-10-25

### Added
- SKILL.md: read recorded history (an interrupted session, a to-do note, a plan) *before*
  starting a task that has any — a prior pass's findings, and the constraints the user
  recorded there, still bind.
- SKILL.md: during a down phase, harvest *every* unanswered user turn queued in the stalled
  session, not just the trailing one — users queue several notes, and the last is not
  necessarily the most valuable.
- SKILL.md: transcripts embed the instruction file that was active when they ran, so old
  transcripts double as an instruction-file version history.
- SKILL.md: a session killed mid-background-workflow leaves a `journal.jsonl` and per-agent
  transcripts that outlive the ephemeral task output — recover completed-but-unsaved
  workflow results from there before concluding the work is lost.
- SKILL.md: session-summary files are not the user's words; read the transcript's own user
  records before attributing a quote.
- `docs/DESIGN.md`: the detection contract, de-dup decisions, independence directive and
  shape rationale, so the plugin's design history is public and durable.

## [0.5.0] - 2026-10-03

### Added
- A `shortcuts` file at the plugin root declares `interrupted`, so `get-haiggoh` (0.8.0 or
  later) can put it on your own shell `PATH` through a version-independent shim. Nothing
  changes for the command itself or for the Bash-tool `PATH` entry Claude Code already adds.

## [0.4.1] - 2026-09-11

### Fixed
- `reason` no longer reports every API-error death as a usage-limit kill. `classify()` returned
  `"limit-kill"` unconditionally whenever the last assistant turn was an error, so a dropped wifi
  connection told the next session a quota had been hit — feeding the exact budget misread this
  plugin's own resume notice is meant to prevent. The reason now names what actually happened:
  `limit-kill` (a 429 quota refusal, the only kind that carries a constraint into the next
  session), `connection-drop` (the request never reached the provider — DNS failure, refused or
  reset socket, stalled stream) or `api-error` (reached the provider, which failed or was busy).
  The kind is decided on `apiErrorStatus` first, because a status code is structural and survives
  a change of error wording; the message text is consulted only when no status was recorded.
- The reset-staleness inference stays scoped to a real quota kill, so a connection drop no longer
  produces an "a limit reset has passed" line about a limit that was never reached. The banner and
  the model-facing context both name the real cause instead of the generic "usage-limit/API error".

### Notes
- Measured against 118 real quota kills and 15 transport deaths in live transcripts: every quota
  refusal carried `apiErrorStatus=429` and every transport death carried no status at all, so the
  status field alone separates them. Adding `ENOTFOUND` to `ERROR_SIGNATURES` — the obvious-looking
  fix — would have been dead code: those turns are already detected structurally.
- 16 new assertions (174 total), mutation-tested 5/5.

## [0.4.0] — 2026-08-31

### Added
- `interrupted` CLI command, reachable directly from the Bash tool with no plugin path, `CLAUDE_PLUGIN_ROOT`, or model round-trip. The wrapper defaults to **browse** mode on empty argv (it supplies `--list`), whereas the underlying hook script still defaults to SessionStart-hook mode and waits on stdin — so the same detector serves both callers without either having to pass a flag.
- Argument surface for browse mode: `list`/`recommended`, `--project PATH` (real transcript path, encoding handled for you), `--dir DIR` (already-encoded), `--limit`/`--page`/`--max-chars` (page by items *and* characters), `--all`, `--json`, `--help`.

### Changed
- `SKILL.md` now instructs `interrupted` first; the old path-construction advice is demoted to a not-found fallback.
- CLI mode no longer swallows exceptions (the hook path still does, so a traceback can never land in a session start).

## [0.3.1] — 2026-08-17

### Fixed
- Banner header now uses the session's own event time, not the file's mtime, so the header and the kill-time line agree on date and timezone.

## [0.3.0] — 2026-08-14

### Added
- On resume, a usage/quota (limit) kill now reports whether the constraint is still current, comparing reset *periods* rather than calendar dates so provider propagation lag is part of the boundary.
- Boundary configurable via `RESUME_INTERRUPTED_RESET_UTC_HOUR` and `RESUME_INTERRUPTED_RESET_PROPAGATION_MIN`.

### Fixed
- Limit-kill resume no longer carries the dead "out of allowance" constraint forward as a confident, wrong caution once the provider's reset has passed.

## [0.2.17] — 2026-07-25

### Added
- On resume, review a "secondary transcript store" — sessions run through a proxy/relay/alternate client that don't persist a native transcript in `~/.claude/projects` — and correct any bad state left there.

## [0.2.16] — 2026-07-24

### Added
- `--list` now shows a per-row work-turn count and a downtime-note flag.

### Fixed
- `classify()` now skips Claude Code auto-continuation stubs ("Continue from where you left off." / "No response requested.") when finding the last genuine human turn, so an earlier real never-answered turn is no longer masked by a later stub's filler reply.

## [0.2.15] — 2026-07-19

### Fixed
- `--list` command now runs from the Bash tool: the old `$CLAUDE_PLUGIN_ROOT` path is empty outside a hook, so it failed with "No such file". Replaced with a Bash-tool-safe path built from the skill's base directory, with a marketplace-agnostic fallback that globs the newest installed copy under `~/.claude/plugins/cache`.

## [0.2.14] — 2026-07-18

### Changed
- Queued-note content now appears directly in the interrupted-session banner (previously only a count), using the same word-boundary-safe extraction as the model-facing context.

### Fixed
- Restored README content and corrected the marketplace-add instructions (`claude-code-desktop-sync` → `get-haiggoh`).

## [0.2.13] — 2026-07-17

### Fixed
- Orphaned-queued-notes walk now scans sessions *newer* than the clean top-of-stack session (the observed production failure mode), stopping at the first session with real work. Recency window is anchored to wall-clock "now" rather than the clean session's mtime.

## [0.2.12] — 2026-07-17

### Added
- When the full resume offer is suppressed, a lightweight one-shot notice surfaces orphaned queued notes a user typed into an earlier interrupted session during a down phase (e.g. "I fixed that bug and pushed it") that never got a reply.

### Fixed
- Documented that a sufficiently abrupt kill can leave zero transcript trace and is unrecoverable by design.

## [0.2.11] — 2026-07-16

### Added
- If `no-hidden-changes` is installed and enabled, briefly poll its done-flag before deciding this hook's own banner, so banners land in a predictable order.

### Changed
- Recovery procedure in `SKILL.md` now reads back at least 3 real turns before the interruption point, since a single trailing message can be a queued note sent while an earlier action was still in flight.

## [0.2.10] — 2026-07-15

### Fixed
- Stale last-prompt marker no longer causes false-positive stalled detection: after a prompt like "wrap" gets answered (even via a skill round-trip), the marker's echo no longer masks an already-answered session as freshly stalled.

## [0.2.9] — 2026-07-15

### Added
- Optional one-way cross-plugin banner-order signal: writes a session-scoped "done" flag on exit so any other plugin's `SessionStart` hook may optionally poll it to sequence its banner after this one.

## [0.2.8] — 2026-07-15

### Fixed
- ⚡ emoji now renders as a colour emoji instead of a monochrome glyph (added explicit VS16 suffix).

## [0.2.7] — 2026-07-14

### Added
- Boxed WARNING banner ("⚡ INTERRUPTED SESSION" header, rules, action footer) and harvest of all queued down-phase notes surfaced in `--list` and the model-facing context.

## [0.2.6] — 2026-07-13

### Changed
- Interruption banner now prefixed with a ⚡ high-voltage emoji as a prominent at-a-glance alarm signal.

## [0.2.5] — 2026-07-12

### Changed
- Docs note the reciprocal relationship with the waypoints plugin.

## [0.2.4] — 2026-07-10

### Changed
- Banner prompt-quote cap raised from 70 to ~100 characters; word-boundary + ellipsis logic unchanged.

## [0.2.3] — 2026-07-10

### Changed
- Banner wording is now reason-aware: a limit-kill reads "cut off by a usage/API limit mid-task" while a stall reads "left a request unanswered". Prompt quotes are trimmed on a word boundary and marked with a single ellipsis, fixing mid-word cuts.

## [0.2.2] — 2026-07-10

### Changed
- Limit-kill detection now uses the transcript's structural markers (`isApiErrorMessage` / `apiErrorStatus`) before falling back to anchored error-text matching, surviving error-wording changes and covering error kinds never enumerated.

## [0.2.1] — 2026-07-09

### Fixed
- Limit-kill detection no longer misfires when a healthy turn merely quotes an error phrase: switched to the transcript's structural marker with an anchored `startswith()` fallback, and counting a turn that quotes an error phrase as real work.

## [0.2.0] — 2026-07-09

### Added
- User-visible banner on detection (alongside the model context) and `--list` mode listing all interrupted sessions, including bare probes, with the recommended substantive candidate marked.

### Changed
- Skill gains a browse-and-select flow with a probe-transparency caveat.

## [0.1.0] — 2026-07-09

### Added
- Detects an interrupted prior session (API/limit kill or stalled tail) on the most recent substantive session and offers to resume, via a `SessionStart` hook and skill. Stdlib-only, never blocks a session.
