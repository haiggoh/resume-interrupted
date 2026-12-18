# ⚡️ resume-interrupted

A Claude Code plugin that notices when your **most recent session was cut off mid-task**
and proactively offers to pick up where you left off.

When a session dies on a usage/credit limit, a crash, or a dropped connection, **no
compute happens afterward** — so nothing can record that the work was unfinished. The
interruption is invisible to your next session, and the task quietly falls through the
cracks. This plugin recovers it from the transcript.

## What it does

- A **SessionStart hook** inspects your most recent *substantive* prior session in the
  current project. If it was interrupted, it shows a **user-visible banner** *and* gives
  Claude the context to offer to resume — naming the likely dangling request.
- A bundled **skill** (`resume-interrupted`) carries the recovery procedure: locate the
  transcript, read its tail, reconstruct intent, and continue — invoked on the notice or
  whenever you say "continue" / "pick up where we left off".
- **Browse mode:** run `interrupted` (or ask Claude to "list interrupted sessions") to see
  *every* unresumed session — most recent first, recommendation marked — so you can jump
  back into any of them, not just the last. Headless (`sdk-cli`) transcripts are skipped
  unless `--include-headless` is passed (user decision 2026-11-29); the SessionStart
  notice always uses the default. `interrupted --all-projects` scans every
  project folder (sessions launched from project or worktree checkouts are invisible to
  the plain list from a home launch), labelling each row with its project and window title;
  the scan is bounded to the last 14 days of writes
  (`RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S` overrides, `0` disables).
- **Tail mode:** `interrupted tail <session-id-or-path>` condenses one transcript's end —
  last records, every unanswered prompt (including `queue-operation` ones), unanswered tool
  calls, the verdict and a reset-boundary check. If the optional **audit-loose-ends** plugin
  is installed it also appends its digest of what that session changed; without it, that part
  is silently skipped. Read-only.

### Re-offering vs. nagging

The auto-offer is **not** a one-shot. It re-appears each startup while your most recent
substantive session is interrupted — so if the session that *made* the offer is itself
killed before you reply, you'll be reminded again. It goes quiet only once you've had a
clean substantive session (you've moved on). Use browse mode to revisit anything later.

## How it detects an interruption

A session was interrupted (not ended intentionally) if **any** of:

- **(E) Limit / API kill** — its last assistant turn is an API/budget error
  (`Budget has been exceeded`, `API Error: Request rejected`, …).
- **(S) Stalled** — the final human input never got an assistant reply (last prompt
  unanswered, or a prompt that only reached a trailing `last-prompt` marker). Covers
  crashes and dropped connections, not just metered-gateway limits.
- **(M) Mid-tool kill** — the last assistant turn emitted a `tool_use` whose result never
  arrived: the session died between the call and the tool's completion.
- **(T) Between-turns kill** — the last human turn WAS answered, but the transcript ends in
  an `api-request` that never received a response: the session died issuing the next
  request, after its last completed turn. Every other shape checks a record against its
  completion; this death lands in the gap *between* turns.

And a session that is **still alive is never offered**: the launcher's live-session
registry is consulted (a matching entry whose pid is running *and* whose recorded start
time matches the process — a recycled pid is a different process wearing the same number).
When no registry can answer, a transcript written in the last ~10 minutes is hedged as
"may still be running" rather than confidently stalled.

It is **self-denoising**: it only considers your most recent session that had *real work*
(≥1 assistant turn), so bare "are we back yet?" availability probes during an outage are
skipped, and once you've completed a clean substantive session it goes quiet.

> The `(E)` budget/credit strings are specific to metered gateways; on a normal setup
> they simply never match and detection falls back to the universal `(S)` structural
> signal. Edit `ERROR_SIGNATURES` in `hooks/detect-interrupted.py` to add your own.

## A limit kill expires; a crash doesn't

`(E)` and `(S)` differ in something that outlives the interruption. A crash tells you nothing
about the world now. A **usage/quota kill** says "you were out of allowance" — true when the
session died, and false again after the provider's next reset. So on resuming a limit kill,
the notice also states whether that constraint is **still current**:

```text
⚡️ INTERRUPTED SESSION — likely unfinished work
Last session (2026-08-13 23:52) was cut off by a usage/API limit mid-task.
Last request: "build the thing"
↻ A limit reset has passed since then — that limit is no longer current.
```

Claude is told, in the same breath, not to warn you about that limit or quietly scale work
down because of it. Without this, yesterday's exhausted allowance gets carried into today as
confident, wrong caution.

- Scoped to `(E)` only — a crash or dropped connection gets no such inference.
- **No allowance value is read, stored, or invented**, and none is assumed to exist: if you
  are never limited you never get a limit kill, so this never fires for you.
- Compares **reset periods, not calendar dates**, so a kill at 23:50 and a resume at 00:05
  correctly count as the same period — nothing has reset yet.
- Kill time comes from the transcript's own last timestamp where present, falling back to the
  file's mtime, and the notice says **which** — the day boundary is exactly where those two
  can disagree.

| Variable | Default | Meaning |
|---|---|---|
| `RESUME_INTERRUPTED_RESET_UTC_HOUR` | `0` | Hour (UTC) the provider's allowance resets |
| `RESUME_INTERRUPTED_RESET_PROPAGATION_MIN` | `10` | Minutes of propagation lag after that hour, part of the boundary rather than an error bar around it |
| `RESUME_INTERRUPTED_FOREIGN_BUDGET_S` | `2.0` | Wall-clock seconds for the SessionStart hook's cross-project "interrupted and unowned" scan; `0` skips the scan; invalid or negative warns once and uses the default |

## Relationship to waypoints

A distinct companion to [`waypoints`](https://github.com/haiggoh/waypoints): separate plugin,
separate store, separate banner label; no code-level dependency either way. The two answer
different questions:

- **resume-interrupted** — *"was my last session cut off?"* Recovers an **interrupted** session, and
  **self-denoises** once you've had a clean substantive session.
- **waypoints** — *"what did I leave open that isn't done yet?"* Carries **deliberate** open to-dos
  forward and **persists** each until you mark it done (it never self-denoises).

Use them together: resume-interrupted catches the *accidental* loose thread; waypoints tracks the
*intentional* ones.

**Optional banner ordering:** after deciding whether to print, this hook always writes a
session-scoped "done" flag to `$TMPDIR-or-/tmp/claude-sessionstart-banners/<session_id>.resume-interrupted.done`.
Any other plugin's SessionStart hook may poll for that file (with its own short, bounded timeout)
to sequence its own banner after this one — resume-interrupted itself never checks for or waits on
anything from the other side. waypoints does exactly this, so resume-interrupted's banner (when it
has one) reliably lands before waypoints'.

## The `interrupted` command

Browse mode is also a plain command. Claude Code puts an enabled plugin's `bin/` directory
on the Bash tool's `PATH`, so `interrupted` works with **no plugin path, no environment
variables, and no model round-trip** — including from Claude Code's shell mode:

```
! interrupted
```

In your own terminal, `get-haiggoh apply` (0.8.0 or later) puts `interrupted` on your shell
`PATH` too, through the `shortcuts` file at this plugin's root.

```
interrupted                        # list interrupted sessions, newest first
interrupted list                   # the same, said explicitly
interrupted recommended            # only the session most worth resuming
interrupted --list                 # compatibility alias for `list`
```

Options:

| Option | What it does |
| --- | --- |
| `--project PATH` | Read the project whose working directory is `PATH` instead of the current one. The transcript-directory encoding is done for you, so pass a real path such as `"$HOME"` — never a hand-built `~/.claude/projects/-Users-…` path. |
| `--dir DIR` | Read an already-encoded transcript directory (diagnostics; `--project` is the friendlier form). |
| `--limit N` / `--page N` | Page by item count. The footer names the total and prints the exact next-page command. |
| `--max-chars N` | End a page before it exceeds `N` characters (default 26000). Because titles and queued notes vary in length, a character budget uses the available space better than a fixed item count. `0` disables it. |
| `--all` | No item and no character limit — for an ordinary terminal or a redirection. |
| `--json` | Complete machine-readable output. **Never paginated**, so it stays a stable contract. |
| `--include-headless` | Also list headless (`sdk-cli`) transcripts. They are skipped by default in `list`/`recommended` and in the SessionStart notice — headless runs are probes, not work. |

Three guarantees worth knowing, because each is enforced by a test:

- **The recommendation is computed from the complete set, never from a page** — paginating
  can't move or duplicate the `>` marker.
- **No session is ever silently unreachable.** A page always carries at least one whole
  session; if the character budget is too small to hold even one, the session still ships
  and the output *says* the budget couldn't be honoured rather than overshooting quietly.
- **Read-only, with two named exceptions.** No recovery state is modified; the SessionStart
  hook never writes. `mark-picked-up` writes the picked-up marks file, and
  `interrupted prune-temp` (dry run by default) can quarantine, then purge, throwaway
  temp project dirs older than 14 days (floor 7), aged by the newest write anywhere in
  the dir, so a live session's transcript is never a candidate.

The `interrupted` command and the plugin's SessionStart hook are the same file in two
modes, split on one rule: **no arguments means hook mode** (the hook is invoked with none,
and reads its JSON from stdin), so anything with arguments is the CLI. `--list` keeps
behaving exactly as it always did.

## Install

This plugin is listed in the `haiggoh` marketplace (hosted in the
`get-haiggoh` repo):

```
/plugin marketplace add haiggoh/get-haiggoh   # or: update haiggoh
/plugin install resume-interrupted@haiggoh
```

Restart Claude Code so the SessionStart hook loads.

## Requirements and floor

| feature | needs | on the floor | root-free route |
|---|---|---|---|
| SessionStart hook (`hooks/detect-interrupted.py` via the `bin/interrupted` door) | Python ≥ 3.9, POSIX sh | no Python: ONE reason once per session on stdout, exit 0; with Python (CLT floor): works — banner when a prior session was interrupted, quiet otherwise | `xcode-select --install`, or run `interrupted` once on a terminal to fetch a private Python via uv (~20 MB, no admin rights) |
| `interrupted` CLI (`bin/interrupted` door → `hooks/detect-interrupted.py`) | Python ≥ 3.9, POSIX sh | no Python, no TTY: ONE reason on stderr, exit 1; on a TTY: offers the private-uv fetch once per session; with Python: full CLI | same as above |

Full compatibility at the floor: **yes** — both doors WORK or print ONE reason naming the
dependency and its root-free route (never SILENT, never CRASH). The vendored door kit
(`lib/door/`, checksum-pinned in `lib/door/door-kit.json`) makes the doors bash-3.2 /
POSIX-sh safe; `rtc-ship.json` declares `shell_floor: "3.2"` and `python_floor: "3.9"`,
enforced by `tests/test_doors.sh` (floor probes) and `tests/test_doors.py` (routing, reason
path, never-downloads) at ship time.

- Claude Code (the SessionStart hook + skill are Claude Code features).
- **Python 3.9+** on `PATH` (standard library only — no pip installs). Without it the
  doors explain instead of failing silently: the hook prints one reason per session and
  exits 0 (it never blocks a session), the CLI prints one reason and exits 1.

## Safety

- The hook **never blocks a session**: any error → it prints nothing and exits 0.
- It only **reads** transcripts; it writes no state and mutates no files.

## For Claude Desktop / claude.ai

There's no plugin system there. Paste `templates/custom-instructions.md` into your
Custom Instructions to get the resume behavior (the automated detection hook is
Claude-Code-only).

## License

MIT — see [LICENSE](LICENSE). Not affiliated with Anthropic.
