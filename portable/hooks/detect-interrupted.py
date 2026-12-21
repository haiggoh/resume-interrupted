#!/usr/bin/env python3
"""resume-interrupted — interrupted-session detector.

Two modes:

  (default, SessionStart hook)  Reads the hook JSON on stdin, looks at the MOST RECENT
      *substantive* prior session in the same project, and if it was cut off mid-task
      emits a user-visible banner (systemMessage) + a model-facing notice
      (hookSpecificOutput.additionalContext) so Claude can offer to resume.

  (CLI, any arguments)          The public `interrupted` command (bin/interrupted).
      `list` / `--list` prints ALL interrupted sessions in the project (most recent
      first), probes included, headless (sdk-cli) transcripts excepted — those are
      skipped by default and shown with --include-headless (user decision 2026-11-29),
      with the most likely resume candidate marked, for the
      on-demand "show me everything I haven't picked back up" flow. `recommended`
      prints just the one pick. --project does Claude Code's transcript-directory
      encoding for you; --dir takes an already-encoded directory. --limit/--page/
      --max-chars page the output by item count AND character budget; --json is the
      complete, never-paginated contract. Read-only except `mark-picked-up` (the
      picked-up marks file) and `prune-temp --apply/--purge` (throwaway temp project dirs,
      quarantined first). The SessionStart hook path never writes.

      The split between the two modes is exactly "does argv carry anything": the hook
      is invoked with NO arguments, so an empty argv always stays hook mode. That is
      what keeps the hook contract intact while the CLI grows.

Why: a session that dies on a usage/credit limit, a crash, or a dropped connection can't
record afterward that its work was unfinished. The only trace is the transcript.

Design guarantees: never blocks a session (any error -> print nothing, exit 0); stdlib
only; reads transcripts.

Optional cross-plugin coordination, downstream: after deciding whether to print a
banner, this hook writes a session-scoped "done" flag to
`$TMPDIR-or-/tmp/claude-sessionstart-banners/<session_id>.resume-interrupted.done`
— always, whether or not it printed. Any OTHER plugin's SessionStart hook may poll for
that file (with its own short, bounded timeout) to sequence its own banner after this
one (waypoints does this), without resume-interrupted knowing or caring that the other
plugin exists. One-way, best-effort, presence-only.

Optional cross-plugin coordination, upstream: symmetrically, if no-hidden-changes is
installed AND enabled (checked via ~/.claude/settings.json's `enabledPlugins`, never a
code import), this hook briefly polls no-hidden-changes' own analogous flag
(`<session_id>.no-hidden-changes.done`) before deciding its own banner — so
no-hidden-changes' banner (meant to read as the most foundational/always-on notice)
lands first, this one second, and waypoints' (via the downstream flag above) third.
Waiting is capped at BANNER_WAIT_S and always falls through regardless of whether the
flag showed up — this hook must never suppress or meaningfully delay its own banner
just because no-hidden-changes is slow, absent, or the flag format changes. If
no-hidden-changes isn't installed/enabled, no wait happens at all.

Detection — a session was interrupted if EITHER:
  (E) ERROR DEATH the last assistant turn is an API error — recognised by the transcript's
                  own `isApiErrorMessage`/`apiErrorStatus` marker, or (fallback) an error
                  signature at the START of the turn. A turn that merely *discusses* an
                  error phrase mid-text is NOT a kill. The KIND is then reported, because
                  only one of the three carries a constraint into the next session:
                    limit-kill       quota/budget refusal (429) — the provider said no, and
                                     that fact expires at the next reset boundary.
                    connection-drop  the request never reached the provider (DNS failure,
                                     refused/reset socket, stalled stream). Nothing was used
                                     up, so there is nothing to reset.
                    api-error        reached the provider, which failed or was busy (5xx).
                  Reporting all three as a limit kill is what made a resumed session warn
                  about a budget that was never the problem.
  (S) STALLED     the final human input (last user record, or an orphaned last-prompt)
                  never received an assistant reply.

De-noising: the auto banner considers only the most recent *substantive* session (>=1
real assistant turn). Bare "are we back yet?" probes are skipped for the recommendation,
so the offer re-appears after a killed/empty session but goes quiet once a clean
substantive session exists (i.e. you've moved on). --list still shows probes, for
transparency, since a "probe" is occasionally a real request typed on a dead connection.

Orphaned queued notes (secondary surfacing): the clean-session suppression above stops the
full resume offer, but it must NOT silently bury real notes a user typed into dead-end probe
sessions AFTER the newest substantive session ("I fixed that bug and pushed it", typed while
checking "are we back yet?" during a down phase). New sessions are created per retry, so
those probes are chronologically NEWER than the clean top-of-stack — the clean session being
older does not mean the user has moved past notes typed after it. So when the full offer is
suppressed, we still scan the NEWER, has_work=False probes ahead of the clean top (bounded to
a recent window, ORPHANED_NOTE_WINDOW_S, and stopping at the first has_work=True session in
that range) and, if any hold queued notes, emit a distinct, lightweight one-shot notice (NOT
the resume banner). This surfaces the content without reopening the moved-on task or nagging.

Platform limitation (not fixable here): a sufficiently abrupt kill can terminate the client
before ANYTHING is flushed to the session's own .jsonl — no error turn, no dangling prompt,
no queued note, nothing on disk. Such a session leaves zero transcript trace, so it is
unrecoverable by design; there is nothing for this script's logic to detect or resume. This
is a Claude Code platform behaviour, not a bug in this detector.
"""

import sys, os, json, glob, re, time, datetime, subprocess, shutil, copy

ERROR_SIGNATURES = ("Budget has been exceeded", "API Error: Request rejected", "usage limit reached")

# --- Limit-kill constraint staleness -------------------------------------------------
# A limit kill is the only interruption that carries a CONSTRAINT forward: "you are out of
# quota" is true at the moment of death and false again once the provider resets. A crash or
# a dropped connection carries no such state, so this inference is scoped to
# reason == "limit-kill" and is never applied to anything else.
#
# Nothing here learns, stores, or guesses a cap VALUE, and nothing assumes a cap exists: a
# user who is never limited never gets a limit kill, so this code never runs for them. The
# entire finding is "a reset boundary has passed since the kill" — which needs no cap.
#
# The boundary is HOUR:MINUTE UTC, where the minute is the provider's propagation lag rather
# than an error bar around midnight: a resume 3 minutes after 00:00 UTC is deliberately NOT
# treated as reset yet. Both are configurable for providers on other schedules.
RESET_UTC_HOUR = int(os.environ.get("RESUME_INTERRUPTED_RESET_UTC_HOUR") or 0)
RESET_PROPAGATION_MIN = int(os.environ.get("RESUME_INTERRUPTED_RESET_PROPAGATION_MIN") or 10)

# --- Live-session registry (v0.6.0) ---------------------------------------------------
# Claude Code's launcher records each RUNNING session in ~/.claude/sessions/<pid>.json as
# {pid, sessionId, startedAt (epoch ms), procStart, ...}. A session that is still alive must
# never be offered as a resume candidate, whatever its transcript tail looks like: a busy
# autonomous session can go hours between user turns, so a healthy-but-quiet session reads
# exactly like a stalled one. When the registry cannot answer at all, a transcript written
# within MAYBE_RUNNING_S is hedged as "may still be running" instead of confidently stalled.
MAYBE_RUNNING_S = 600                 # no registry answered: a session written this recently MAY be alive
START_MATCH_TOLERANCE_MS = 120_000    # ps-elapsed vs startedAt slack (clock rounding, ps sampling)
_registry_warned = {"done": False}
_journal_warned = {"done": False}
_state_warned = {"done": False}


def _warn_once(flag, msg):
    """stderr, once per process — an invalid override must never be silently skipped."""
    if flag["done"]:
        return
    try:
        sys.stderr.write("resume-interrupted: %s\n" % msg)
    except Exception:
        pass
    flag["done"] = True

# A terminal error turn in the transcript is positive evidence the SESSION is dead, and it
# OUTRANKS the registry: a budget kill ends the API session while the launcher process can
# stay alive (ps state Ss+) long afterwards, so registry liveness alone would hide real kills
# (measured 2026-11-16: pids 9233/6594 alive, transcripts ended in the 422 budget kill).
# The registry decides only AMBIGUOUS tails (stalled / mid-tool / between-turns / clean),
# where a live, progressing session must never be offered as a resume candidate.
_ERROR_KILL_REASONS = ("limit-kill", "api-error", "connection-drop")


def _terminal_kill(info):
    """True when classify() saw the session die on a terminal API-error turn (E)."""
    return bool(info.get("interrupted")) and info.get("reason") in _ERROR_KILL_REASONS


def _registry_dir():
    """(dir, error) for the live-session registry. RESUME_INTERRUPTED_SESSIONS_DIR overrides
    the default; an override that is SET but unusable is reported on stderr and treated as
    absent for this run — never a silent fallthrough to the default."""
    d = os.environ.get("RESUME_INTERRUPTED_SESSIONS_DIR")
    if d:
        d = os.path.expanduser(d)
        if not os.path.isdir(d):
            return "", ("RESUME_INTERRUPTED_SESSIONS_DIR=%r is not a directory — the "
                        "live-session registry is treated as absent for this run" % d)
        return d, ""
    return os.path.expanduser("~/.claude/sessions"), ""


def _registry_ok():
    d, err = _registry_dir()
    return (not err) and os.path.isdir(d)


def _safe_mtime(path):
    """getmtime that cannot raise — a file deleted mid-scan sorts as oldest, never crashes."""
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # the process exists and belongs to someone else
    except OSError:
        return False


def _ps_start_matches(pid, started_at_ms):
    """True when the RUNNING process's start matches the record's startedAt (epoch ms).

    Compared via `ps -o etime=` (elapsed time) against now - startedAt, which sidesteps both
    the timezone frames (a recorded procStart string can sit an hour away from ps's local
    lstart on a DST boundary) and ps's locale-formatted output. etime is the portable
    keyword (etimes is Linux-only); its MM:SS / HH:MM:SS / [DD-]HH:MM:SS shapes are parsed
    defensively. argv is never read. Fails OPEN: when ps has nothing to say, a missing
    guard must not read a live session as dead — the pid-reuse risk it exists for is
    narrower than the damage of suppressing a real session."""
    try:
        p = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)],
                           capture_output=True, text=True, timeout=5)
    except Exception:
        return True
    out = (p.stdout or "").strip()
    if p.returncode != 0 or not out:
        return True
    try:
        days = 0
        rest = out
        if "-" in out:
            days, rest = int(out.split("-", 1)[0]), out.split("-", 1)[1]
        parts = [int(x) for x in rest.split(":")]
        while len(parts) < 3:
            parts.insert(0, 0)
        hh, mm, ss = parts[-3:]
        elapsed_s = days * 86400 + hh * 3600 + mm * 60 + ss
    except ValueError:
        return True
    started_ms = (time.time() - elapsed_s) * 1000
    return abs(started_at_ms - started_ms) <= START_MATCH_TOLERANCE_MS


_REGISTRY_CACHE = {}


def _load_registry_rec(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _registry_records(d):
    """[(path, parsed JSON)] for every readable *.json in d. The directory listing is live on every call
    (a new entry is seen at once); only the per-file parse is memoized by file identity. Liveness
    (pid alive, ps start) is NOT cached: callers check it on each call."""
    out = []
    for path in glob.glob(os.path.join(d, "*.json")):
        try:
            out.append((path, _memo(_REGISTRY_CACHE, path, _load_registry_rec)))
        except Exception:
            continue
    return out


def session_live(session_id, registry_dir=None):
    """True when a registry entry for session_id names a process that is running AND whose
    start time matches the recorded one — a recycled pid is a DIFFERENT process wearing the
    same number. Only ever True on positive evidence; any uncertainty answers False."""
    if not session_id:
        return False
    d = registry_dir
    if d is None:
        d, err = _registry_dir()
        if err:
            if not _registry_warned["done"]:
                try:
                    sys.stderr.write("resume-interrupted: %s\n" % err)
                except Exception:
                    pass
                _registry_warned["done"] = True
            return False
    try:
        entries = _registry_records(d)
    except Exception:
        return False
    for path, rec in entries:
        if rec.get("sessionId") != session_id:
            continue
        try:
            pid = int(rec.get("pid") or 0)
        except (TypeError, ValueError):
            continue
        if not pid or not _pid_alive(pid):
            continue
        started = rec.get("startedAt")
        if isinstance(started, (int, float)) and not _ps_start_matches(pid, float(started)):
            continue  # the pid was recycled: the recorded session is gone
        return True
    return False


def _sid_of(path):
    return os.path.splitext(os.path.basename(path))[0]


def _maybe_running(path, registry_ok):
    """True when the registry could NOT answer (absent/unreadable) but the transcript was
    written so recently that the session may still be alive. Such a session is hedged as
    'may still be running' — never a confident 'never got a reply'."""
    if registry_ok:
        return False  # the registry answered; liveness is decided there
    try:
        return (time.time() - os.path.getmtime(path)) < MAYBE_RUNNING_S
    except OSError:
        return False


def _records(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    except Exception:
        pass
    return out


def _stat_key(path):
    """File identity for the per-run memos: (path, mtime_ns, size), or None when the file cannot be
    stat'd. An append (a live session writing) changes the size, so a stale entry is never served."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (path, st.st_mtime_ns, st.st_size)


def _memo(cache, path, load):
    """load(path), cached under the file's current identity; a None key means load uncached."""
    key = _stat_key(path)
    if key is None:
        return load(path)
    hit = cache.get(path)
    if hit is not None and hit[0] == key:
        return hit[1]
    val = load(path)
    cache[path] = (key, val)
    return val


_CLASSIFY_CACHE = {}


def _human_text(msg):
    c = msg.get("content")
    if isinstance(c, str):
        t = c
    elif isinstance(c, list):
        t = ""
        for b in c:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_result":
                return None
            if b.get("type") == "text":
                t = b.get("text", "")
                break
    else:
        return None
    if not t or t.lstrip().startswith("<"):
        return None
    return t.strip()


def _assistant_text(msg):
    c = msg.get("content")
    if isinstance(c, str):
        return c
    t = ""
    if isinstance(c, list):
        for b in c:
            if isinstance(b, dict) and b.get("type") == "text":
                t += b.get("text", "")
    return t


def _norm(s):
    return " ".join((s or "").split())


def _quote(s, n=100):
    """Trim a dangling prompt for the banner: cap length (~100 chars keeps the banner to
    about one line while giving enough of the prompt to recognise the thread), cut on a
    WORD boundary, and mark
    truncation with a single '…'. A mid-word cut ("…from a human persp") reads as if the
    text itself were severed — a false signal in a tool whose job is flagging severed
    sessions. Claude Code's own last-prompt marker may already end in '…'; normalise so we
    never double it and never lose the truncation cue."""
    s = _norm(s)
    upstream_cut = s.endswith("…")
    core = s[:-1].rstrip() if upstream_cut else s
    if len(core) <= n:
        return core + "…" if upstream_cut else core
    cut = core[:n].rstrip()
    if " " in cut:
        cut = cut[:cut.rfind(" ")].rstrip()
    return cut + "…"


def _is_error_turn(rec, text):
    """True if this assistant record is the API/limit error the session died on.

    Trust the transcript's own structural marker first (`isApiErrorMessage`, set by the
    client on real error turns). Fall back to an ANCHORED text match — an error signature
    at the START of the turn — so a healthy turn that merely *quotes* an error phrase
    mid-paragraph (e.g. documenting how to recognise a budget kill) is not mistaken for
    one. An unanchored `sig in text` match conflates "died on" with "wrote about".
    """
    # Structural marker first — wording-agnostic. The client tags real error turns with
    # isApiErrorMessage / apiErrorStatus regardless of the message text, so this keeps
    # working when the error wording changes (e.g. the budget cap message) and covers
    # error kinds we never enumerated (overloaded, rate-limit, server error).
    if rec.get("isApiErrorMessage") or rec.get("apiErrorStatus"):
        return True
    # Legacy fallback for transcripts/harnesses lacking the marker: an error signature at
    # the START of the turn (anchored — a turn that merely discusses the phrase is not a kill).
    return _norm(text).startswith(ERROR_SIGNATURES)


# Transport-failure wording. These are deaths where the request never reached the provider —
# a DNS failure, a refused connection, a reset socket, a stream that stopped arriving. They
# carry NO forward constraint: nothing has been used up, so there is nothing to reset. The
# quota inference must never be applied to them.
_TRANSPORT_SIGNATURES = (
    "unable to connect", "can't reach the api", "cannot reach the api", "connection refused",
    "enotfound", "econnreset", "econnrefused", "etimedout", "socket hang up",
    "response stalled mid-stream", "the response stopped arriving", "network",
)

# Provider-side capacity refusals: the request DID reach the provider, which declined it.
# Transient by nature and self-clearing without a reset boundary, so they are neither a
# quota kill nor a transport failure.
_BUSY_STATUSES = (500, 502, 503, 504, 529)


def _error_kind(rec, text):
    """Which KIND of error death this turn is: 'limit-kill' | 'connection-drop' | 'api-error'.

    Only meaningful for a record `_is_error_turn` already accepted. The distinction matters
    because ONE of the three carries a constraint into the next session: a quota kill means
    "you are out of budget", which is true at the moment of death and false after the
    provider's reset boundary. A dropped connection and a busy server mean nothing of the
    kind — so labelling them 'limit-kill' makes the next session warn about a budget that
    was never the problem, which is precisely the misread we tell the agent to avoid.

    Decided on the STATUS CODE first, because it is structural and wording-independent; the
    text is only consulted when the client recorded no status. Measured against this
    project's own transcripts: all 118 real quota kills carry apiErrorStatus=429, while
    every transport death (ENOTFOUND, ECONNRESET, connection refused, stalled stream)
    carries no status at all — so the status field alone separates the two cleanly.
    """
    status = rec.get("apiErrorStatus")
    if status is not None:
        try:
            status = int(status)
        except (TypeError, ValueError):
            status = None
    if status == 429:
        return "limit-kill"
    if status in _BUSY_STATUSES:
        return "api-error"
    s = _norm(text).lower()
    if any(sig in s for sig in _TRANSPORT_SIGNATURES):
        return "connection-drop"
    if status is not None:
        return "api-error"
    # No status and no transport wording. Fall back to the quota signatures, which is where
    # a legacy transcript's budget kill lands; anything else is an unclassified API error
    # rather than an assumed quota kill.
    if _norm(text).startswith(ERROR_SIGNATURES) or "usage limit" in s or "budget has been exceeded" in s:
        return "limit-kill"
    return "api-error"


# Availability-probe noise the user types into a dead connection ("are we back yet?"). We
# drop these when harvesting queued notes so real queued work isn't buried. Conservative:
# only a SHORT message that is (or clearly contains) an availability check is dropped — a
# real note is never sacrificed to over-eager filtering.
_PROBE_EXACT = {
    "", "?", "hi", "hey", "hello", "yo", "test", "ping", "u there", "you there",
    "anyone", "anyone there", "alive", "still there", "back", "back yet", "we back",
    "you back", "are we back", "are we back yet", "ready", "working", "working now",
    "still blocked", "still down", "still stuck", "you up", "up yet", "you alive",
}
_PROBE_KEYWORDS = (
    "back yet", "are we back", "you there", "still there", "still blocked", "still down",
    "still stuck", "working now", "you up ", "back online", "are you there",
    "budget back", "unblocked yet", "you alive", "back yet",
)


def _is_probe_text(t):
    """True if t is an availability probe ('are we back?') rather than a real queued note."""
    n = _norm(t).lower().rstrip("?!. ")
    if n in _PROBE_EXACT:
        return True
    if len(n) <= 30 and any(k in n for k in _PROBE_KEYWORDS):
        return True
    return False


def queued_prompts(recs):
    """Every unanswered human note queued AFTER the last real assistant work turn, de-noised.

    During a usage/limit down phase the user often queues several valuable notes into a
    blocked session; none get a reply. Harvesting only the trailing prompt (what the banner
    quotes) loses the earlier ones. So: find the last assistant turn that did real work
    (non-empty, not an error), then collect every human turn after it, skipping bare
    availability probes. Queue-operation records are read too: a prompt typed (or absorbed)
    mid-turn can exist ONLY as such a record and never as a user turn, so a user-role scan
    alone loses it. Order preserved, user turns deduped against queue records. Returns []
    when nothing was queued.
    """
    last_work_idx = -1
    for i, o in enumerate(recs):
        m = o.get("message", {})
        if m.get("role") == "assistant":
            at = _assistant_text(m)
            if at and not _is_error_turn(o, at):
                last_work_idx = i
    out = []
    seen = set()
    for o in recs[last_work_idx + 1:]:
        m = o.get("message", {})
        if m.get("role") == "user":
            t = _human_text(m)
            if t and not _is_probe_text(t):
                out.append(t)
                seen.add(_norm(t)[:60])
    for o in recs[last_work_idx + 1:]:
        if o.get("type") != "queue-operation":
            continue
        t = _norm(o.get("content") or "")
        if not t or _is_probe_text(t) or _norm(t)[:60] in seen:
            continue
        out.append(t)
        seen.add(_norm(t)[:60])
    return out


def _is_stale_last_prompt(recs, last_prompt):
    """True if last_prompt merely echoes an EARLIER human turn that already received an
    assistant reply, rather than genuinely new, unanswered input.

    Claude Code's last-prompt marker tracks the last plain-text prompt but isn't refreshed
    by slash-command/skill invocations — so after a command round-trips cleanly, the file
    can still end with one or more last-prompt records echoing the prompt from BEFORE that
    command, making an already-answered session look like it has fresh dangling input.
    """
    norm_lp = _norm(last_prompt)[:60]
    if not norm_lp:
        return False
    for i, o in enumerate(recs):
        m = o.get("message", {})
        if m.get("role") != "user":
            continue
        t = _human_text(m)
        if t and _norm(t)[:60] == norm_lp:
            if any(recs[j].get("message", {}).get("role") == "assistant" for j in range(i + 1, len(recs))):
                return True
    return False


# Auto-continuation stubs Claude Code injects when a dead/blocked session is resumed while its
# previous turn never got a genuine reply. These are NOT real human input: a later stub's
# filler reply ("No response requested.") makes an EARLIER real, never-answered turn look
# "answered", masking it. classify() therefore skips stubs when finding the last genuine human
# turn and when deciding "answered". Matched normalized, lower-cased, trailing-punctuation-stripped.
_CONTINUATION_STUBS = {
    "continue from where you left off",
    "continue from where we left off",
    "no response requested",
}


def _is_continuation_stub(t):
    """True if t is a Claude Code auto-continuation stub rather than genuine human input."""
    return _norm(t).lower().rstrip(".!? ") in _CONTINUATION_STUBS


def _unanswered_tool_uses(recs):
    """[(id, tool name)] for every tool_use in the LAST assistant turn carrying tool_use blocks
    that no later tool_result record answers — the persisted, structurally-detectable mark of a
    session killed between emitting a tool call and receiving its result."""
    last_idx, calls = -1, []
    for i, o in enumerate(recs):
        m = o.get("message", {})
        if m.get("role") == "assistant" and isinstance(m.get("content"), list):
            block_calls = [(b.get("id"), b.get("name") or "?") for b in m["content"]
                           if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id")]
            if block_calls:
                last_idx, calls = i, block_calls
    if last_idx < 0:
        return []
    answered = set()
    for o in recs[last_idx + 1:]:
        c = (o.get("message") or {}).get("content")
        if isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    answered.add(b.get("tool_use_id"))
    return [(tid, name) for tid, name in calls if tid not in answered]


def _unmatched_tool_use(recs):
    """True if the LAST tool-calling assistant turn has a call no later tool_result answers."""
    return bool(_unanswered_tool_uses(recs))


def _between_turns_death(recs):
    """True when the transcript's trailing records end in an api-request (or api-request-blob)
    that never received a response: the session died with a request in flight, AFTER its last
    completed turn. Walks from the end skipping attachment records; anything else following the
    request — a reply, further activity, an error turn — means that flight completed."""
    for o in reversed(recs):
        if o.get("type") == "attachment":
            continue
        return o.get("type") in ("api-request", "api-request-blob")
    return False


def _entrypoint(recs):
    """The session's entrypoint ('cli', 'sdk-cli', ...) from the first record carrying the
    field. '' when no record has it — old transcripts predate the field and stay listable."""
    for o in recs:
        if isinstance(o, dict) and o.get("entrypoint"):
            return str(o["entrypoint"])
    return ""


def _headless(info):
    """True for a headless (sdk-cli) transcript. The interrupted list and the SessionStart
    notice skip these by default (user decision 2026-11-29); the CLI's --include-headless
    opts back in. Transcripts with no entrypoint field are never headless."""
    return info.get("entrypoint") == "sdk-cli"


def classify(path):
    """Memoized per file identity (the detector classifies the same transcript several times per run).
    The caller gets a private copy: some callers mutate the returned dict."""
    return copy.deepcopy(_memo(_CLASSIFY_CACHE, path, _classify_uncached))


def _classify_uncached(path):
    """Return dict: interrupted, has_work, dangling, reason ('limit-kill'|'connection-drop'|'api-error'|'stalled'|'mid-tool'|'between-turns'|''),
    work_count (int: genuine assistant work turns), is_downtime_note (bool: the surfaced
    unanswered turn is a queued downtime note masked by a later continuation stub, i.e. not
    the primary session to resume — the primary-vs-downtime CHOICE stays in the orchestration
    layer, this is just the raw signal)."""
    recs = _records(path)
    if not recs:
        return {"interrupted": False, "has_work": False, "dangling": "", "reason": "",
                "work_count": 0, "is_downtime_note": False, "entrypoint": ""}
    ep = _entrypoint(recs)
    last_prompt = ""
    last_human_idx = -1              # last GENUINE (non-stub) human turn
    last_assistant_is_error = False
    last_error_kind = ""             # kind of the LAST error turn seen (see _error_kind)
    work = 0
    human_ctx_is_stub = False        # is the current human context an auto-continuation stub?
    for i, o in enumerate(recs):
        if o.get("type") == "last-prompt":
            last_prompt = o.get("lastPrompt") or ""
        m = o.get("message", {})
        role = m.get("role")
        if role == "user" and _human_text(m) is not None:
            if _is_continuation_stub(_human_text(m)):
                human_ctx_is_stub = True          # skip: not a genuine last human turn
            else:
                human_ctx_is_stub = False
                last_human_idx = i
        elif role == "assistant":
            at = _assistant_text(m)
            last_assistant_is_error = _is_error_turn(o, at)
            if last_assistant_is_error:
                last_error_kind = _error_kind(o, at)
            # A filler reply to a stub (assistant under stub context) is not real work.
            if at and not last_assistant_is_error and not human_ctx_is_stub:
                work += 1
    has_work = work >= 1
    last_human = _human_text(recs[last_human_idx]["message"]) if last_human_idx >= 0 else ""

    # Downtime-note signal: a continuation stub appears AFTER the last genuine human turn,
    # meaning that turn was queued while a prior session was dead and later auto-continued.
    is_downtime_note = False
    if last_human_idx >= 0:
        for o in recs[last_human_idx + 1:]:
            mm = o.get("message", {})
            if (mm.get("role") == "user" and _human_text(mm) is not None
                    and _is_continuation_stub(_human_text(mm))):
                is_downtime_note = True
                break

    def _res(interrupted, dangling, reason):
        return {"interrupted": interrupted, "has_work": has_work, "dangling": dangling,
                "reason": reason, "work_count": work, "is_downtime_note": is_downtime_note,
                "entrypoint": ep}

    if last_assistant_is_error:
        # The KIND of error death, not an assumed quota kill. Before this, every api-error
        # death was labelled "limit-kill", so a dropped wifi connection told the next session
        # a usage limit had been hit.
        return _res(True, last_prompt or last_human, last_error_kind or "api-error")
    # (M) MID-TOOL: the last assistant turn emitted tool_use whose result never arrived —
    # the session died between the call and the tool's completion. Neither (E) (no error
    # turn: the death beat the API reply) nor (S) (the last real prompt WAS answered: work
    # was underway). Structural and wording-agnostic. Measured 2026-10-25: a 7-hour
    # autonomous session died in exactly this shape and matched neither (E) nor (S), so no
    # automated surface flagged it at all.
    if _unmatched_tool_use(recs):
        return _res(True, last_prompt or last_human, "mid-tool")
    answered = False                 # did the LAST real human turn get a genuine reply?
    if last_human_idx >= 0:
        # "answered" = a GENUINE assistant reply after the last real human turn. A filler reply
        # under a continuation-stub context does NOT count (else the stub masks the real turn's
        # lack of a reply). Gap-timing heuristic (item 4, NO logic yet): a future pass could
        # compare the gap between last real content and a trailing marker's timestamp to the
        # ~3-min retry-exhaustion window — no observed case warrants it (12 examples all <75s).
        ctx_stub = False
        for j in range(last_human_idx + 1, len(recs)):
            mj = recs[j].get("message", {})
            rj = mj.get("role")
            if rj == "user" and _human_text(mj) is not None:
                ctx_stub = _is_continuation_stub(_human_text(mj))
            elif rj == "assistant" and not ctx_stub:
                answered = True
                break
        if not answered:
            return _res(True, last_human, "stalled")
        if (last_prompt and _norm(last_prompt)[:60] != _norm(last_human)[:60]
                and not _is_stale_last_prompt(recs, last_prompt)):
            return _res(True, last_prompt, "stalled")
    elif last_prompt and not _is_stale_last_prompt(recs, last_prompt):
        return _res(True, last_prompt, "stalled")
    # (T) BETWEEN-TURNS: the last human turn WAS answered and the transcript still ends in an
    # api-request that never got a response — the session died issuing the next request.
    # Measured 2026-10-29 (cc-setup-54): tail tool_result -> attachment -> api-request-blob ->
    # api-request; every shape above checks a record against its completion, so the death in
    # the gap BETWEEN turns read as "not interrupted" and half-finished work sat unnoticed
    # ~22h. Kept AFTER (S) on purpose: an UNANSWERED prompt followed by its own in-flight
    # request is a stall (the request is just the mechanism), and (E) already outranks this.
    if answered and _between_turns_death(recs):
        return _res(True, last_prompt or last_human, "between-turns")

    return _res(False, "", "")


def _mtime_str(path):
    return datetime.datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M")


def _session_time_str(path, recs=None):
    """Display time for a session, from the EVENT time when one exists.

    The banner previously took its header time from the file's mtime while the kill-time line
    took the transcript's own last timestamp. Two sources for one session, and they disagree in
    two independent ways: by SOURCE (mtime is when the file was last written, not when the
    session died — restoring transcripts from a backup or a machine migration resets it, and the
    header then shows a different DATE from the kill line) and by ZONE (the header rendered local
    time against a kill line in UTC, so even a healthy session showed a UTC-offset gap).

    Both are fixed here by rendering the same instant _kill_time_utc reports, in local time, with
    the zone named — so the header and the kill line are reconcilable by inspection instead of
    looking like a contradiction. When there is no usable event time we fall back to mtime and SAY
    so, because an unlabelled fallback is what made the original disagreement unreadable.
    """
    dt, source = _kill_time_utc(path, recs)
    if dt is None:
        return _mtime_str(path)
    local = dt.astimezone()
    zone = local.strftime("%Z") or "local"
    stamp = "%s %s" % (local.strftime("%Y-%m-%d %H:%M"), zone)
    return stamp if source == "event" else "%s, file mtime" % stamp


def _parse_iso_utc(s):
    """'2026-08-13T15:22:26.936Z' -> aware UTC datetime; None if unparseable or naive.

    A naive timestamp is REFUSED rather than assumed to be UTC — guessing the zone would
    silently shift the day boundary this whole feature turns on.
    """
    if not isinstance(s, str) or not s.strip():
        return None
    try:
        dt = datetime.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(datetime.timezone.utc)


def _kill_time_utc(path, recs=None):
    """When the session died, as (aware-UTC datetime, source).

    source is "event" when it comes from the transcript's OWN last timestamp (the real event
    time) and "mtime" when we fell back to the file's modification time. The two are reported
    distinctly and never blurred: mtime is when the file was last WRITTEN, which is usually
    but not always when the session died.
    """
    if recs is None:
        recs = _records(path)
    for o in reversed(recs):
        dt = _parse_iso_utc(o.get("timestamp"))
        if dt:
            return dt, "event"
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(path),
                                               datetime.timezone.utc), "mtime"
    except OSError:
        return None, ""


def _reset_period_start(dt):
    """The most recent reset boundary at or before `dt` (both aware UTC)."""
    boundary = dt.replace(hour=RESET_UTC_HOUR, minute=RESET_PROPAGATION_MIN,
                          second=0, microsecond=0)
    if dt < boundary:
        boundary -= datetime.timedelta(days=1)
    return boundary


def limit_constraint_stale(path, recs=None, now=None):
    """Has a limit reset happened since this session was killed?

    Returns None when the question can't be answered (no readable kill time). Otherwise:
      stale     — True iff a reset boundary fell between the kill and now
      kill_utc  — aware UTC datetime of the kill
      source    — "event" (transcript timestamp) or "mtime" (file fallback)
      boundary  — the reset boundary that has since passed, else None

    CALLER CONTRACT: only meaningful for reason == "limit-kill". Comparing reset PERIODS (not
    calendar dates) is what makes the propagation minute count — a kill at 23:50 and a resume
    at 00:05 are the same period, so nothing is declared stale.
    """
    kill, source = _kill_time_utc(path, recs)
    if kill is None:
        return None
    now = now or datetime.datetime.now(datetime.timezone.utc)
    killed_in = _reset_period_start(kill)
    now_in = _reset_period_start(now)
    stale = now_in > killed_in
    return {"stale": stale, "kill_utc": kill, "source": source,
            "boundary": now_in if stale else None}


# --- Task 10: Picked-up session detection ------------------------------------------------

def _state_dir(create=False):
    """Directory for the picked-up marks file.

    RESUME_INTERRUPTED_STATE_DIR overrides the default; an override that is SET but
    invalid aborts loudly (CLI path). The HOOK path stays fail-open (exit 0, print nothing).
    create=True (the CLI write path) makes the default dir; readers never create.
    """
    d = os.environ.get("RESUME_INTERRUPTED_STATE_DIR")
    if d:
        d = os.path.expanduser(d)
        if not os.path.isdir(d):
            _warn_once(_state_warned,
                       "RESUME_INTERRUPTED_STATE_DIR=%r is not a directory — the picked-up "
                       "marks are treated as absent for this run" % d)
            return "", ("RESUME_INTERRUPTED_STATE_DIR=%r is not a directory" % d)
        return d, ""
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    d = os.path.join(base, "resume-interrupted")
    if create:
        try:
            os.makedirs(d, mode=0o700, exist_ok=True)
        except Exception:
            return "", ("could not create state dir %s" % d)
        return d, ""
    if not os.path.isdir(d):
        return "", ("state dir %s does not exist (nothing marked yet)" % d)
    return d, ""


def _marks_file(create=False):
    """Path to the picked-up marks file. Returns (path, error)."""
    d, err = _state_dir(create)
    if err:
        return "", err
    return os.path.join(d, "picked-up.json"), ""


def _read_marks():
    """Read the picked-up marks file. Returns dict or {} on any error (hook-safe)."""
    path, err = _marks_file()
    if err:
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _write_marks_atomic(marks):
    """Atomically write the picked-up marks file (tmp + os.replace, mode 0600).

    Raises on error (CLI path); hook path should catch and stay fail-open.
    """
    path, err = _marks_file(create=True)
    if err:
        raise _CliError(err)
    tmp = path + ".tmp.%d" % os.getpid()
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(marks, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass
        raise


def _lineage_journal_root():
    """Root directory for free-agents lineage journals.

    Returns (root, error). Absent -> (None, "") to signal 'skip' not 'fail'.
    """
    override = os.environ.get("FA_TAKEOVER_DIR")
    if override:
        d = os.path.expanduser(override)
        if not os.path.isdir(d):
            _warn_once(_journal_warned,
                       "FA_TAKEOVER_DIR=%r is not a directory — the lineage journal is "
                       "skipped for this run" % d)
            return None, "FA_TAKEOVER_DIR=%r is not a directory" % d
        # FA_TAKEOVER_DIR is the TAKEOVER ROOT (producer semantics — free-agents'
        # fa_lineage.journal_path writes <root>/lineage/<sid>.jsonl). Append lineage/
        # under the override; a root without a lineage/ subdir still reads as a bare
        # lineage dir, so neither shape silently reads nothing.
        with_lineage = os.path.join(d, "lineage")
        if os.path.isdir(with_lineage):
            return with_lineage, ""
        return d, ""
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    d = os.path.join(base, "free-agents", "takeovers", "lineage")
    if not os.path.isdir(d):
        return None, ""
    return d, ""


_JOURNAL_CACHE = {}


def _parse_journal(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                if isinstance(ev, dict):
                    out.append(ev)   # a valid-JSON non-object line is not an event
    except Exception:
        pass
    return out


def _read_lineage_journal(root, root_sid):
    """Read a lineage journal for root_sid. Returns list of parsed JSON lines, or [] on error/absent.
    Parsed once per file identity (an appended event changes the size and is re-read); callers get a
    fresh list over the shared event dicts, which no caller mutates."""
    path = os.path.join(root, "%s.jsonl" % root_sid)
    return list(_memo(_JOURNAL_CACHE, path, _parse_journal))


def _find_takeover_successor(root, source_sid):
    """NEWEST wall->launch pair for source_sid across all lineage journals.

    Returns (successor_sid, journal_root_sid, wall_event) or (None, None, None).
    (0.10.2) the FIRST pair used to win; on an append-only journal that is the
    OLDEST takeover, so a dead successor stayed the named driver after newer
    takeovers launched (d2736f10 reported 42b0315d instead of live 07358ddf).
    Launches pair with their wall by tk; a tk-less wall (legacy fixture shape)
    pairs with the most recent such wall."""
    best = None   # (wall_ts_epoch or -1.0, seq, succ, journal_sid, wall_ev)
    seq = 0
    try:
        for fname in sorted(os.listdir(root)):
            if not fname.endswith(".jsonl"):
                continue
            journal_sid = fname[:-6]
            events = _read_lineage_journal(root, journal_sid)
            wall_tks = {ev.get("tk") for ev in events
                        if ev.get("kind") == "wall" and ev.get("tk")}
            pending = {}      # tk -> wall event (walls of source_sid carrying tk)
            last_wall = None  # most recent tk-less wall of source_sid (legacy shape)
            for ev in events:
                seq += 1
                if ev.get("kind") == "wall" and ev.get("sid") == source_sid:
                    if ev.get("tk"):
                        pending[ev["tk"]] = ev
                    else:
                        last_wall = ev
                elif ev.get("kind") == "launch":
                    succ = ev.get("successor")
                    if not succ:
                        continue
                    ltk = ev.get("tk")
                    wall_ev = pending.pop(ltk, None) if ltk else None
                    # legacy shape only: a tk-less launch, or a launch whose tk matches
                    # no wall in this journal — never a foreign session's launch
                    if wall_ev is None and (not ltk or ltk not in wall_tks):
                        wall_ev, last_wall = last_wall, None   # consumed after pairing
                    if wall_ev is None:
                        continue
                    ts = _parse_iso_utc(wall_ev.get("ts"))
                    key = ts.timestamp() if ts is not None else -1.0
                    if best is None or (key, seq) >= (best[0], best[1]):
                        best = (key, seq, succ, journal_sid, wall_ev)
    except Exception:
        pass
    if best is None:
        return None, None, None
    return best[2], best[3], best[4]


def _takeover_root_of(journal_root):
    """The takeover root owning journal_root (producer shape <root>/lineage/), else
    None for a bare lineage dir (test override) — then no tk-* packages exist."""
    if journal_root and os.path.basename(os.path.normpath(journal_root)) == "lineage":
        return os.path.dirname(os.path.normpath(journal_root))
    return None


def _pkg_read(root, tk_id, name):
    try:
        with open(os.path.join(root, tk_id, name), encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


def _pkg_json(root, tk_id, name):
    try:
        return json.loads(_pkg_read(root, tk_id, name) or "")
    except Exception:
        return None


def _superseded_chain_tip(root, tk_id, max_hops=25):
    """Follow <root>/<tk>/SUPERSEDED markers (free-agents fa_capture.mark_superseded
    writes the NEWER package id there) to the chain tip; None on loop/absence."""
    if not root:
        return None
    seen = set()
    cur = tk_id
    for _ in range(max_hops):
        if not cur or cur in seen:
            return None
        seen.add(cur)
        if not os.path.isdir(os.path.join(root, cur)):
            return None
        nxt = (_pkg_read(root, cur, "SUPERSEDED") or "").strip()
        if not nxt:
            return cur
        cur = nxt
    return None


def _package_successor(root, tk_id):
    lj = _pkg_json(root, tk_id, "launch.json")
    if isinstance(lj, dict) and lj.get("successor_session_id"):
        return lj["successor_session_id"]
    return None


_PKG_INDEX_CACHE = {}   # takeover root -> (fingerprint, {source_sid: (package, key)})


def _package_fingerprint(root):
    """(root mtime_ns, sorted ((tk-* name, package-dir mtime_ns), ...)): changes when a
    package is added or removed (root dir) or when a file is CREATED inside a package
    (its dir) — which is how SUPERSEDED / launch.json appear. shortcut: a file rewritten
    IN PLACE inside an existing package changes neither; packages are write-once by
    design, upgrade to per-file stats if that stops being true. Raises OSError."""
    top = os.stat(root).st_mtime_ns
    names = []
    for name in os.listdir(root):
        if name.startswith("tk-"):
            try:
                names.append((name, os.stat(os.path.join(root, name)).st_mtime_ns))
            except OSError:
                continue   # vanished between listdir and stat: not a package any more
    return (top, tuple(sorted(names)))


def _package_index(root):
    """{source_sid: (package, key)} for the newest non-superseded tk-* package per source
    session, built in ONE pass over root and cached per process by _package_fingerprint.
    0.10.5 re-listed and re-read every package on every _latest_package_for call (profiled
    56.3 s over 11 calls at load 28). Rules preserved exactly: a non-blank SUPERSEDED skips
    the package; key = max(created_at, dir mtime) with -1.0 when created_at is unusable;
    selection is strict `>` from -1.0 in os.listdir order, so ties keep the earlier entry."""
    if not root:
        return {}
    try:
        fp = _package_fingerprint(root)
    except OSError:
        return {}
    hit = _PKG_INDEX_CACHE.get(root)
    if hit is not None and hit[0] == fp:
        return hit[1]
    best = {}
    try:
        names = os.listdir(root)
    except OSError:
        return {}
    for name in names:
        if not name.startswith("tk-"):
            continue
        if (_pkg_read(root, name, "SUPERSEDED") or "").strip():
            continue
        m = _pkg_json(root, name, "manifest.json")
        if not isinstance(m, dict):
            continue
        sid = (m.get("source") or {}).get("session_id")
        if not isinstance(sid, str):
            continue   # callers look up by str session id; a non-str id can never match
        ts = _parse_iso_utc(m.get("created_at") or "")
        key = ts.timestamp() if ts is not None else -1.0
        try:
            key = max(key, os.path.getmtime(os.path.join(root, name)))
        except OSError:
            pass
        cur = best.get(sid)
        if key > (cur[1] if cur is not None else -1.0):
            best[sid] = (name, key)
    _PKG_INDEX_CACHE[root] = (fp, best)
    return best


def _latest_package_for(root, source_sid):
    """Newest non-superseded tk-* package whose manifest source.session_id matches
    (mirrors free-agents fa_capture.latest_package_for_session). Answered from
    _package_index — see there for the rules and the cache."""
    hit = _package_index(root).get(source_sid)
    return hit[0] if hit is not None else None


def _source_active_after(path, floor_dt):
    """True when the transcript shows real conversational activity after floor_dt: a
    user prompt (tool_result bookkeeping excluded) or a non-error assistant turn.
    Kill records (isApiErrorMessage/apiErrorStatus) and last-prompt markers do NOT
    count — d2736f10's transcript grew 2146 -> 2151 lines of pure death records
    after its wall, which must not read as a revival."""
    if floor_dt is None:
        return False
    for rec in _records(path):
        ts = _parse_iso_utc(rec.get("timestamp"))
        if ts is None or ts <= floor_dt:
            continue
        m = rec.get("message") or {}
        role = m.get("role")
        if role == "user":
            content = m.get("content")
            if isinstance(content, str):
                t = content.strip()
                if t and not t.startswith("<local-command-stdout>"):
                    return True
                continue
            items = content if isinstance(content, list) else []
            for i in items:
                if isinstance(i, dict) and i.get("type") == "text":
                    t = (i.get("text") or "").strip()
                    if t and not t.startswith("<local-command-stdout>"):
                        return True
            continue
        if role == "assistant" and not rec.get("isApiErrorMessage") and not rec.get("apiErrorStatus"):
            return True
    return False


def _resolve_takeover(path, journal_root, sid):
    """The ACTIVE takeover's successor for sid, or None when the takeover is stale
    (the source transcript shows activity after the takeover's wall/created_at) or
    no successor ever launched."""
    succ, _, wall_ev = _find_takeover_successor(journal_root, sid)
    floor = _parse_iso_utc((wall_ev or {}).get("ts")) if wall_ev else None
    root = _takeover_root_of(journal_root)
    if root:
        tk0 = (wall_ev or {}).get("tk")
        tip_tk = _superseded_chain_tip(root, tk0) if tk0 else None
        if tip_tk is None:
            tip_tk = _latest_package_for(root, sid)
        if tip_tk:
            ps = _package_successor(root, tip_tk)
            if ps:
                succ = ps   # the chain tip's launched successor displaces the journal's
            m = _pkg_json(root, tip_tk, "manifest.json")
            pf = _parse_iso_utc(m.get("created_at") or "") if isinstance(m, dict) else None
            if pf is None:
                try:   # no parseable created_at: the package dir mtime is the floor
                    pf = datetime.datetime.fromtimestamp(
                        os.path.getmtime(os.path.join(root, tip_tk)), datetime.timezone.utc)
                except OSError:
                    pf = None
            if pf is not None and (floor is None or pf > floor):
                floor = pf
    if succ and _source_active_after(path, floor):
        return None
    return succ


def _grace_s(env_name, default):
    """Positive-int env tunable; a set-but-invalid value aborts LOUDLY naming the var
    (never a silent fallthrough to the default)."""
    raw = os.environ.get(env_name)
    if raw is None or raw == "":
        return default
    try:
        v = int(raw)
    except ValueError:
        v = -1
    if v <= 0:
        raise ValueError("%s must be a positive integer, got %r" % (env_name, raw))
    return v


def _transcript_for_sid(sid, proj_dir):
    """The successor's transcript: this project dir first, then any project dir under the
    projects root (takeover successors may be launched from another cwd). Newest wins."""
    if not sid:
        return None
    if proj_dir:
        p = os.path.join(proj_dir, sid + ".jsonl")
        if os.path.isfile(p):
            return p
    try:
        cands = glob.glob(os.path.join(_projects_root(), "*", glob.escape(sid) + ".jsonl"))
    except Exception:
        return None
    if not cands:
        return None
    return max(cands, key=_safe_mtime)


def _wall_events(journal_root, sid):
    """Every wall event naming sid, across all lineage journals."""
    out = []
    try:
        for fname in os.listdir(journal_root):
            if not fname.endswith(".jsonl"):
                continue
            for ev in _read_lineage_journal(journal_root, fname[:-6]):
                if ev.get("kind") == "wall" and ev.get("sid") == sid:
                    out.append(ev)
    except Exception:
        pass
    return out


def _launch_route_for(journal_root, succ, tk):
    """The route of the launch event that named succ (paired by tk when known).
    Display-only: detection never gates on route values."""
    if not journal_root or not succ:
        return None
    try:
        for fname in os.listdir(journal_root):
            if not fname.endswith(".jsonl"):
                continue
            for ev in _read_lineage_journal(journal_root, fname[:-6]):
                if (ev.get("kind") == "launch" and ev.get("successor") == succ
                        and (not tk or ev.get("tk") == tk)):
                    return ev.get("route")
    except Exception:
        pass
    return None


_OUTCOME_CACHE = {}


def _takeover_count_for(journal_root, sid):
    """How many real takeovers (paired launches) this sid has across its journals.
    Pairing mirrors _find_takeover_successor: a launch pairs by tk with a wall naming sid
    (a tk-less launch pairs with any tk-less wall of sid)."""
    if not journal_root:
        return 0
    walls = _wall_events(journal_root, sid)
    wall_tks = {ev.get("tk") for ev in walls if ev.get("tk")}
    tkless_wall = any(not ev.get("tk") for ev in walls)
    n = 0
    try:
        for fname in os.listdir(journal_root):
            if not fname.endswith(".jsonl"):
                continue
            for ev in _read_lineage_journal(journal_root, fname[:-6]):
                if ev.get("kind") != "launch" or not ev.get("successor"):
                    continue
                if ev.get("tk"):
                    if ev.get("tk") in wall_tks:
                        n += 1
                elif tkless_wall:
                    n += 1
    except Exception:
        pass
    return n


def takeover_outcome(path, proj_dir, registry_dir=None):
    """Classify this session's takeover evidence -> (outcome, succ|None, tip_tk|None).

    outcome in {"none", "stale", "unlaunched", "effective", "failed"}; precedence (first
    match wins): none -> stale -> unlaunched -> effective -> failed.
    - none: no wall evidence, or a fresh wall whose capture is still in progress.
    - stale: the source shows real activity after the takeover capture floor (0.10.2 rule).
    - unlaunched: wall exists, the chain tip has no real launch (window "none" / no
      successor_session_id), and the wall is older than RESUME_INTERRUPTED_WALL_GRACE_S.
    - effective: a successor exists AND (it is live in the registry, OR its transcript has
      real work, OR it is still inside RESUME_INTERRUPTED_SUCCESSOR_GRACE_S — provisional).
    - failed: a successor was launched but is not live, did no work, and its transcript is
      older than the successor grace (the 4e8e3313 shape).
    """
    ck = (path, _safe_mtime(path), proj_dir, registry_dir)
    if ck in _OUTCOME_CACHE:
        return _OUTCOME_CACHE[ck]
    r = _takeover_outcome_uncached(path, proj_dir, registry_dir)
    _OUTCOME_CACHE[ck] = r
    return r


def _takeover_outcome_uncached(path, proj_dir, registry_dir):
    sid = _sid_of(path)
    journal_root, _ = _lineage_journal_root()
    if not journal_root:
        return ("none", None, None)
    walls = _wall_events(journal_root, sid)
    succ, _journal_sid, wall_ev = _find_takeover_successor(journal_root, sid)
    epoch_min = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    newest_wall = max(walls, key=lambda e: (_parse_iso_utc(e.get("ts")) or epoch_min)) if walls else None
    if newest_wall is not None and (wall_ev is None
                                    or (_parse_iso_utc(newest_wall.get("ts")) or epoch_min)
                                    > (_parse_iso_utc((wall_ev or {}).get("ts")) or epoch_min)):
        # The NEWEST wall is the active capture: an older pair's launch is obsolete for
        # it (a source can be re-walled after a takeover — the 4e07a35f shape). The
        # chain-tip package below restores a successor when one is actually driving.
        wall_ev = newest_wall
        succ = None
    wall_ts = _parse_iso_utc((wall_ev or {}).get("ts")) if wall_ev else None
    # the unlaunched grace ages the NEWEST wall, not the paired one: a fresh wall whose
    # capture is still in progress must not read as "unlaunched" via an older pair's age
    newest_wall_ts = _parse_iso_utc((newest_wall or {}).get("ts")) if newest_wall else None
    floor = wall_ts
    root = _takeover_root_of(journal_root)
    tip = None
    if root:
        tk0 = (wall_ev or {}).get("tk")
        tip = _superseded_chain_tip(root, tk0) if tk0 else None
        if tip is None:
            tip = _latest_package_for(root, sid)
        if tip:
            ps = _package_successor(root, tip)
            if ps:
                succ = ps   # a launched package's successor binds even without a journal launch
            m = _pkg_json(root, tip, "manifest.json")
            pf = _parse_iso_utc(m.get("created_at") or "") if isinstance(m, dict) else None
            if pf is None:
                try:
                    pf = datetime.datetime.fromtimestamp(
                        os.path.getmtime(os.path.join(root, tip)), datetime.timezone.utc)
                except OSError:
                    pf = None
            if pf is not None and (floor is None or pf > floor):
                floor = pf
    if not walls and not succ:
        return ("none", None, tip)
    if _source_active_after(path, floor):
        return ("stale", succ, tip)
    wall_grace = _grace_s("RESUME_INTERRUPTED_WALL_GRACE_S", 600)
    wall_age = ((datetime.datetime.now(datetime.timezone.utc) - newest_wall_ts).total_seconds()
                if newest_wall_ts is not None else None)
    tip_aborted = False
    if root and tip:
        lj = _pkg_json(root, tip, "launch.json")
        # an aborted/refused takeover: explicit window "none", a launch.json with no
        # successor id (real shape: outcome NOT_STARTED, successor_session_id null),
        # or no launch.json at the chain tip at all
        if not isinstance(lj, dict) or lj.get("window") == "none" \
                or not lj.get("successor_session_id"):
            tip_aborted = True
    if tip_aborted:
        succ = None   # the chain tip's launch never happened — an older pair's succ is stale
    if (succ is None or tip_aborted) and wall_age is not None and wall_age > wall_grace:
        return ("unlaunched", None, tip)
    if not succ:
        return ("none", None, tip)
    succ_grace = _grace_s("RESUME_INTERRUPTED_SUCCESSOR_GRACE_S", 600)
    succ_path = _transcript_for_sid(succ, proj_dir)
    live = session_live(succ, registry_dir)
    if succ_path is None:
        # No transcript findable anywhere: a real failed launch still leaves a stub file
        # (the 4e8e3313 shape), so a MISSING file cannot prove failure — headless or
        # other-store successors live outside projects/. Stay suppressed (effective).
        return ("effective", succ, tip)
    work = classify(succ_path)["has_work"]
    fresh = (time.time() - _safe_mtime(succ_path)) < succ_grace
    if live or work or fresh:
        return ("effective", succ, tip)
    return ("failed", succ, tip)


def _registry_live_started_at(session_id, registry_dir=None):
    """startedAt (epoch ms) of the LIVE registry entry for session_id, else None.

    The same evidence chain as session_live: sessionId match, live pid, ps-start
    match (a recycled pid is a different process). Only positive evidence returns."""
    if not session_id:
        return None
    d = registry_dir
    if d is None:
        d, err = _registry_dir()
        if err:
            return None
    try:
        entries = _registry_records(d)
    except Exception:
        return None
    for path, rec in entries:
        if rec.get("sessionId") != session_id:
            continue
        try:
            pid = int(rec.get("pid") or 0)
        except (TypeError, ValueError):
            continue
        if not pid or not _pid_alive(pid):
            continue
        started = rec.get("startedAt")
        if isinstance(started, (int, float)) and _ps_start_matches(pid, float(started)):
            return float(started)
    return None


def resumed_after_kill(session_id, kill_ts, registry_dir=None):
    """True when a LIVE registry entry for session_id started AFTER kill_ts.

    A manual resume keeps the session id in a new pid (Phase 0 receipt c), so its
    startedAt sits after the kill: a RESUMED process, not a lingering corpse. The
    0.8.4 corpse (process started BEFORE the kill) stays a candidate — that
    precedence is untouched; this only recognises the resumed case."""
    if not session_id or kill_ts is None:
        return False
    started_ms = _registry_live_started_at(session_id, registry_dir)
    return started_ms is not None and started_ms > kill_ts.timestamp() * 1000


def idle_since(path, started_at_ms):
    """True when no assistant record in the transcript has a timestamp after started_at_ms.

    Transcript records carry ISO timestamp; parse with existing _parse_iso_utc.
    Missing/absent timestamps: treat as idle-favouring only when NO assistant record
    carries any timestamp after the startedAt — absence of evidence of work is what
    this function checks; be conservative exactly as the plan words it.
    """
    recs = _records(path)
    for rec in recs:
        m = rec.get("message") or {}   # a record may carry "message": null
        if m.get("role") != "assistant":
            continue
        ts = _parse_iso_utc(rec.get("timestamp"))
        if ts is not None:
            if ts.timestamp() * 1000 > started_at_ms:
                return False
    # No assistant record with timestamp after started_at_ms -> idle
    return True


def _resumed_idle_sessions(proj, current_sid=None, mtime_floor=None):
    """Sessions killed by a terminal API error whose registry entry is a LATER process
    (a manual resume) and whose transcript shows no assistant work after that resume:
    the resumed-but-idle heads-up set. Information only — never candidates (the
    picked-up suppression removes them from every offer surface). mtime_floor bounds
    the cross-project scan the same way the list path bounds its rows."""
    out = []
    for f in _prior_files(proj, current_sid or ""):
        if mtime_floor and _safe_mtime(f) < mtime_floor:
            continue
        info = classify(f)
        if not info["interrupted"] or _headless(info) or not _terminal_kill(info):
            continue
        kill_ts, _ = _kill_time_utc(f, None)
        if kill_ts is None:
            continue
        started_ms = _registry_live_started_at(_sid_of(f))
        if started_ms is None or started_ms <= kill_ts.timestamp() * 1000:
            continue
        if not idle_since(f, started_ms):
            continue
        out.append({"session_id": _sid_of(f), "path": f,
                    "title": _session_title(f), "started_at_ms": started_ms})
    return out


def _stall_grace_s():
    """The dead-man grace, mirroring fa_lineage.stall_grace_s (hold cap + 120 s) with a
    30-minute floor: free-lane turns legitimately run ~20 min, so a small grace false-fires
    on healthy drivers. A set-but-invalid FA_HOLD_CAP_S aborts loudly (ValueError)."""
    cap = 600
    raw = os.environ.get("FA_HOLD_CAP_S")
    if raw:
        try:
            cap = int(raw)
        except ValueError:
            raise ValueError("FA_HOLD_CAP_S must be a positive integer, got %r" % raw) from None
        if cap <= 0:
            raise ValueError("FA_HOLD_CAP_S must be a positive integer, got %r" % raw) from None
    return max(cap, 1800) + 120


def _stalled_driver_note(proj, registry_dir=None):
    """G7: one side-note line when the active takeover driver is alive but has done nothing
    since its process started, past the dead-man grace (mirrors fa_lineage.driver_stalled
    read-only — the plugin must work with free-agents absent). None otherwise; never a
    candidate by itself."""
    journal_root, _ = _lineage_journal_root()
    if not journal_root:
        return None
    for f in _prior_files(proj, ""):
        info = classify(f)
        if not info["interrupted"] or _headless(info):
            continue
        out = _outcome_safe(f, proj, registry_dir)
        if out[0] != "effective" or not out[1]:
            continue
        succ = out[1]
        started_ms = _registry_live_started_at(succ, registry_dir)
        if started_ms is None:
            continue  # not a live driver
        sp = _transcript_for_sid(succ, proj)
        if not sp:
            continue
        # idle = no assistant work since the later of (process start, last work); a driver
        # that emitted one early record and then hung IS stalled
        last_work = started_ms
        for rec in _records(sp):
            m = rec.get("message") or {}
            if m.get("role") != "assistant":
                continue
            ts = _parse_iso_utc(rec.get("timestamp"))
            if ts is None:
                continue
            ms = ts.timestamp() * 1000
            if ms > started_ms:
                last_work = max(last_work, ms)
        try:
            grace = _stall_grace_s()
        except ValueError as e:
            _warn_once(_grace_warned, "resume-interrupted: %s" % e)
            return None
        if (time.time() * 1000 - last_work) < grace * 1000:
            continue  # inside the grace: a long turn reads as idle
        return ("driver %s is alive but idle since %s — the lineage may be unwatched; "
                "check it before resuming anything."
                % (succ[:8], datetime.datetime.fromtimestamp(last_work / 1000).strftime("%H:%M")))
    return None


def _hold_delta_notes(proj):
    """G10/G11: side-note lines, information only — repair is free-agents' business.
    A hold past its cap with no release/cancel, and a terminal delta never acked."""
    journal_root, _ = _lineage_journal_root()
    if not journal_root:
        return []
    out = []
    now = datetime.datetime.now(datetime.timezone.utc)
    try:
        names = [n for n in os.listdir(journal_root) if n.endswith(".jsonl")]
    except OSError:
        return []
    for fname in names:
        events = _read_lineage_journal(journal_root, fname[:-6])
        closed = {e.get("tk") for e in events if e.get("kind") in ("released", "cancelled")}
        closed |= {e.get("tk") for e in events
                   if e.get("kind") == "launch" and e.get("tk")}  # a launch closes its hold
        seen_holds = set()
        for e in events:
            cap_at = _parse_iso_utc(e.get("cap_at"))
            tk = e.get("tk")
            if (e.get("kind") == "held" and tk and tk not in closed and tk not in seen_holds
                    and cap_at is not None and now > cap_at):
                seen_holds.add(tk)
                out.append("a takeover hold for %s expired at %s with no launch — the wall "
                           "may be unowned." % (str(e.get("sid", ""))[:8], e.get("cap_at")))
        acks = {e.get("delta_id") for e in events if e.get("kind") == "ack"}
        seen_deltas = set()
        for e in events:
            did = e.get("delta_id")
            if (e.get("kind") == "delta" and did and did not in acks and did not in seen_deltas
                    and e.get("what") in ("standdown", "handover", "resume", "delta")):
                seen_deltas.add(did)
                out.append("successor %s never acked the last handoff delta (%s)."
                           % (str(e.get("to", ""))[:8], e.get("what", "delta")))
    return out


FOREIGN_GAP_WINDOW_S = 48 * 3600
# Work cap on the hook-path cross-project scan: classify parses whole transcripts, so the
# in-window file count is bounded. Since 0.10.5 the TIME bound is FOREIGN_GAP_BUDGET_S
# (wall clock); this cap only bounds how many candidates get classified — and it keeps
# the NEWEST 400, not the first 400 in directory order.
FOREIGN_GAP_SCAN_MAX_FILES = 400

# Project dirs Claude Code creates for throwaway sessions (probe/bash cwd's) — skipped in
# the CROSS-PROJECT scan only (measured 2026-12-16: ~98% of ~/.claude/projects dirs).
# The current project and the CLI --all-projects walk are untouched (plan R1).
_FOREIGN_TEMP_PREFIXES = ("-private-var-folders-", "-var-folders-", "-private-tmp-", "-tmp-")

_FOREIGN_GAP_BUDGET_DEFAULT_S = 2.0
_FOREIGN_BUDGET_WARNED = {"done": False}


def _budget_from_env():
    """RESUME_INTERRUPTED_FOREIGN_BUDGET_S, seconds — the cross-project scan's wall-clock
    budget. Invalid or negative: warn once naming the variable, use the default.
    0 is valid and means 'skip the scan'."""
    raw = os.environ.get("RESUME_INTERRUPTED_FOREIGN_BUDGET_S")
    if raw is None or raw == "":
        return _FOREIGN_GAP_BUDGET_DEFAULT_S
    try:
        v = float(raw)
    except ValueError:
        _warn_once(_FOREIGN_BUDGET_WARNED,
                   "RESUME_INTERRUPTED_FOREIGN_BUDGET_S=%r is not a number — using the default %s s"
                   % (raw, _FOREIGN_GAP_BUDGET_DEFAULT_S))
        return _FOREIGN_GAP_BUDGET_DEFAULT_S
    if v < 0:
        _warn_once(_FOREIGN_BUDGET_WARNED,
                   "RESUME_INTERRUPTED_FOREIGN_BUDGET_S=%r is negative — using the default %s s"
                   % (raw, _FOREIGN_GAP_BUDGET_DEFAULT_S))
        return _FOREIGN_GAP_BUDGET_DEFAULT_S
    return v


FOREIGN_GAP_BUDGET_S = _budget_from_env()


def _foreign_gap_scan(proj, now=None, window_s=FOREIGN_GAP_WINDOW_S, budget_s=None):
    """G8-as-a-constraint: ONE bounded extra pass over OTHER project dirs (the hook path
    only; the CLI keeps full --all-projects walks). Returns (path, pdir, info) for the
    newest interrupted, unowned, in-window session, or None — fail-open, never raises
    into the session. Newest-first with early exit: candidates are collected by mtime
    (stat only), sorted (-mtime, pdir, path), and classified in that order, so the FIRST
    survivor is by construction the newest; a same-mtime tie resolves to the smallest
    project DIR (pdir), and inside one dir to the smallest path (was listdir order).
    The wall-clock budget (FOREIGN_GAP_BUDGET_S; env RESUME_INTERRUPTED_FOREIGN_BUDGET_S)
    bounds the pass: the deadline is checked per project dir, before each classify and
    before each picked_up_by, so the bound is budget plus one candidate. On expiry it
    returns nothing. Temp-prefix project dirs are skipped here only."""
    effective = FOREIGN_GAP_BUDGET_S if budget_s is None else budget_s
    if effective <= 0:
        return None
    deadline = time.monotonic() + effective
    now = time.time() if now is None else now
    root = _projects_root()
    try:
        entries = list(os.scandir(root))
    except OSError:
        return None
    norm_proj = os.path.normpath(proj)
    dirs = []
    for e in entries:
        if e.name.startswith(_FOREIGN_TEMP_PREFIXES):
            continue
        pdir = os.path.join(root, e.name)
        if os.path.normpath(pdir) == norm_proj or not e.is_dir():
            continue
        try:
            dmt = e.stat().st_mtime
        except OSError:
            continue
        dirs.append((dmt, pdir))
    dirs.sort(key=lambda t: -t[0])
    cands = []
    for _, pdir in dirs:
        if time.monotonic() > deadline:
            break
        try:
            files = [os.path.join(pdir, f) for f in os.listdir(pdir) if f.endswith(".jsonl")]
        except OSError:
            continue
        for f in files:
            if "subagents" in os.path.realpath(f).split(os.sep):
                continue  # same guard as the --all-projects path: never a session transcript
            mt = _safe_mtime(f)
            if mt < now - window_s:
                continue  # outside the recency window — not a recovery target
            cands.append((mt, pdir, f))
    cands.sort(key=lambda t: (-t[0], t[1], t[2]))
    for _mt, pdir, f in cands[:FOREIGN_GAP_SCAN_MAX_FILES]:
        if time.monotonic() > deadline:
            break
        info = classify(f)
        if not info["interrupted"] or _headless(info) or not info["has_work"]:
            continue
        if session_live(_sid_of(f)) and not _terminal_kill(info):
            continue
        if not _terminal_kill(info) and _maybe_running(f, _registry_ok()):
            continue  # registry silent + fresh transcript: may still be running
        if time.monotonic() > deadline:
            break
        if picked_up_by(f, pdir):
            continue
        return (f, pdir, info)
    return None


def _lineage_of_successor(sid):
    """(lineage_root, source_sid) when sid is a takeover SUCCESSOR in some lineage
    journal, else None. The source is the wall the launch pairs with (by tk)."""
    root, _ = _lineage_journal_root()
    if not root:
        return None
    try:
        names = os.listdir(root)
    except OSError:
        return None
    for fname in names:
        if not fname.endswith(".jsonl"):
            continue
        events = _read_lineage_journal(root, fname[:-6])
        last_wall = None
        wall_by_tk = {}
        for ev in events:
            if ev.get("kind") == "wall":
                last_wall = ev.get("sid")
                if ev.get("tk"):
                    wall_by_tk[ev["tk"]] = ev.get("sid")
            elif ev.get("kind") == "launch" and ev.get("successor") == sid:
                # pair by tk when present (mirror _find_takeover_successor) so an
                # interleaved wall from another session cannot misattribute the source
                source = (wall_by_tk.get(ev["tk"]) if ev.get("tk") else None) or last_wall or ""
                return (fname[:-6], source)
    return None


def _continuing_label(picker_path, proj):
    """'continuing "<old title>"' when picker_path is itself the picker-upper of some
    picked-up session in proj — the notice-path half of the plan's Candidates bullet
    (the CLI list path builds the same label in _collect_rows)."""
    try:
        for f in _prior_files(proj, ""):
            if f == picker_path:
                continue
            info = classify(f)
            if not info["interrupted"] or _headless(info):
                continue
            pu = picked_up_by(f, proj)
            if pu and pu[0] == _sid_of(picker_path) and pu[1] in ("marked", "continued"):
                return "continuing \"%s\"" % (_session_title(f) or _norm(info["dangling"])[:60])
    except Exception:
        return None
    return None


def _taken_over_session(proj, current_sid=None):
    """The newest interrupted session with an EFFECTIVE takeover:
    (path, info, succ, route, tip, n_later) or None.

    v0.10.4: the _terminal_kill gate is gone — any interrupted reason (stalled/mid-tool
    included) with effective takeover evidence reaches the notice, so a stalled source is
    no longer silently invisible."""
    journal_root, _ = _lineage_journal_root()
    for f in _prior_files(proj, current_sid or ""):
        info = classify(f)
        if not info["interrupted"] or _headless(info):
            continue
        out = _outcome_safe(f, proj)
        if out[0] != "effective" or not out[1]:
            continue
        succ, tip = out[1], out[2]
        wall_ev = None
        if journal_root:
            _s, _js, wall_ev = _find_takeover_successor(journal_root, _sid_of(f))
        route = _launch_route_for(journal_root, succ, tip or (wall_ev or {}).get("tk"))
        n_later = max(0, _takeover_count_for(journal_root, _sid_of(f)) - 1) if journal_root else 0
        return (f, info, succ, route, tip, n_later)
    return None


_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_UUID_BYTES_RE = re.compile(rb"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_UUID_TOKENS_CACHE = {}


def _last_uuid(path):
    """The last record's truthy 'uuid' (same skip rules as _records: blank / bad-JSON lines are skipped),
    found by scanning from the end so a long transcript is not fully parsed."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().split("\n")   # NOT splitlines(): it also splits U+2028/2029/0085, which `for line in fh` does not
    except Exception:
        return None
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        uid = rec.get("uuid") if isinstance(rec, dict) else None
        if uid:
            return uid
    return None


def _load_uuid_tokens(path):
    with open(path, "rb") as fh:
        return frozenset(m.decode("ascii") for m in _UUID_BYTES_RE.findall(fh.read()))


def _uuid_tokens(path):
    """Every uuid-shaped run in the file (memoized per file identity): one read answers every candidate."""
    return _memo(_UUID_TOKENS_CACHE, path, _load_uuid_tokens)


def _find_continuation_by_uuid(proj, path):
    """Find a newer transcript in proj_dir containing this transcript's last record uuid.

    Returns (continuation_sid, continuation_path) or (None, None).
    Files newer than this one only. A uuid-shaped needle is looked up in the file's memoized token set
    (each newer file is read once per run, not once per candidate); anything else falls back to the
    substring scan. shortcut: an abutting uuid-shaped run (>= 28 adjacent hex/dash chars glued to the
    needle) could shadow it; upgrade only if a real transcript shows one.
    """
    last_uuid = _last_uuid(path)
    if not last_uuid:
        return None, None
    tokenized = isinstance(last_uuid, str) and _UUID_RE.fullmatch(last_uuid) is not None

    try:
        this_mtime = os.path.getmtime(path)
    except OSError:
        return None, None
    for f in _prior_files(proj, ""):
        try:
            if os.path.getmtime(f) <= this_mtime:
                continue
        except OSError:
            continue  # a file deleted mid-scan is simply not a continuation
        try:
            if tokenized:
                if last_uuid in _uuid_tokens(f):
                    return _sid_of(f), f
                continue
            with open(f, encoding="utf-8", errors="replace") as fh:
                content = fh.read()
            if last_uuid in content:
                return _sid_of(f), f
        except Exception:
            continue
    return None, None


_PICKED_UP_CACHE = {}


def picked_up_by(path, proj_dir, registry_dir=None):
    """Cached per (path, mtime) within a process — the hook/list paths call this per
    row, and each call re-classifies the transcript (O(rows) reads without this)."""
    ck = (path, _safe_mtime(path), proj_dir, registry_dir)
    if ck in _PICKED_UP_CACHE:
        return _PICKED_UP_CACHE[ck]
    r = _picked_up_by_uncached(path, proj_dir, registry_dir)
    _PICKED_UP_CACHE[ck] = r
    return r


def _picked_up_by_uncached(path, proj_dir, registry_dir=None):
    """Return (by_sid, how) where how in {'resumed', 'marked', 'continued', 'takeover'}.

    Checked in order:
    1. resumed_after_kill (by_sid = the live registry session's sessionId; how="resumed")
    2. marks file (how="marked")
    3. newer transcript with this transcript's last uuid (how="continued")
    4. active takeover of this sid — newest journal wall->launch pair, SUPERSEDED
       chain tip, launched takeover packages — unsuppressed only when the source
       shows no activity after the takeover (how="takeover")
    """
    sid = _sid_of(path)
    info = classify(path)

    # 1. resumed_after_kill - need the kill timestamp
    if info.get("reason") in ("limit-kill", "api-error", "connection-drop"):
        kill_ts, _ = _kill_time_utc(path)
        if kill_ts and resumed_after_kill(sid, kill_ts, registry_dir):
            # The "by_sid" is the live registry session's sessionId (which is the same sid)
            return (sid, "resumed")

    # 2. marks file
    marks = _read_marks()
    entry = marks.get(sid)
    if isinstance(entry, dict):   # a non-dict mark value is corruption, not a pickup
        by_sid = entry.get("by")
        if by_sid:
            return (by_sid, "marked")

    # 3. continuation by uuid
    cont_sid, _ = _find_continuation_by_uuid(proj_dir, path)
    if cont_sid:
        return (cont_sid, "continued")

    # 4. takeover journal + takeover packages (0.10.2/0.10.4: only an EFFECTIVE takeover
    #    suppresses — failed / unlaunched / stale sources stay resume candidates)
    out = _outcome_safe(path, proj_dir, registry_dir)
    if out[0] == "effective" and out[1]:
        return (out[1], "takeover")

    return None


def _format_side_note(title, sid8, resume_time_local):
    """Format the side note text verbatim per Global Constraint 4."""
    return '%s (%s) was resumed at %s but has done nothing since. You may want to look at it.' % (
        title, sid8, resume_time_local.strftime("%H:%M")
    )


class _CliError(Exception):
    pass


def _cli_mark_picked_up(old_sid, new_sid):
    """Handle 'interrupted mark-picked-up <old-sid> --by <new-sid>'."""
    if not old_sid:
        raise _CliError("mark-picked-up needs an old session id: "
                        "mark-picked-up <old-sid> --by <new-sid>")
    if not new_sid:
        raise _CliError("mark-picked-up needs --by <new-sid>")

    marks = _read_marks()
    marks[old_sid] = {"by": new_sid, "at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    _write_marks_atomic(marks)
    print("Marked %s as picked up by %s" % (old_sid, new_sid))
    return 0


PRUNE_FLOOR_DAYS = 7
PRUNE_DEFAULT_DAYS = 14
_QUARANTINE_MANIFEST = "quarantine-manifest.json"


def _raise_oserror(e):
    raise e


def _write_manifest(qman, data):
    with open(qman + ".tmp", "w") as fh:
        json.dump(data, fh, indent=1)
    os.replace(qman + ".tmp", qman)


def _tree_stats(p):
    """(newest_file_mtime, newest_dir_mtime, files, bytes) over the WHOLE tree: a write
    into subagents/ bumps neither the top dir nor any top-level file. lstat, no symlinks."""
    newest_f = 0.0
    newest_d = os.lstat(p).st_mtime
    files = nbytes = 0
    for dp, dns, fns in os.walk(p, onerror=_raise_oserror):  # unreadable subtree -> OSError -> kept
        for n in dns:
            newest_d = max(newest_d, os.lstat(os.path.join(dp, n)).st_mtime)
        for n in fns:
            st = os.lstat(os.path.join(dp, n))
            newest_f = max(newest_f, st.st_mtime)
            files += 1
            nbytes += st.st_size
    return newest_f, newest_d, files, nbytes


def select_stale_temp_projects(root, now, min_age_d, prefixes):
    """Temp-prefix project dirs whose newest mtime anywhere in the tree (dirs and files)
    is older than min_age_d days, sorted by path. Unreadable dirs are skipped (kept)."""
    out = []
    cutoff = now - min_age_d * 86400.0
    for name in sorted(os.listdir(root)):
        p = os.path.join(root, name)
        if not name.startswith(prefixes) or os.path.islink(p) or not os.path.isdir(p):
            continue
        try:
            newest_f, newest_d, files, nbytes = _tree_stats(p)
        except OSError:
            continue
        newest = max(newest_f, newest_d)
        if newest < cutoff:
            out.append({"dir": p, "dir_mtime": os.lstat(p).st_mtime, "newest_file_mtime": newest_f,
                        "age_days": (now - newest) / 86400.0, "files": files, "bytes": nbytes})
    return out


def _cli_prune_temp(opts):
    """'interrupted prune-temp [--older-than N] [--apply | --purge]' — dry run by default."""
    root = _projects_root()
    if not os.path.isdir(root):
        raise _CliError("projects root %s is not a directory" % root)
    state, err = _state_dir(create=opts["apply"])
    if err or not state:
        raise _CliError(err or "no state dir")
    qdir = os.path.join(state, "quarantine")
    qman = os.path.join(qdir, _QUARANTINE_MANIFEST)
    if opts["purge"]:
        return _prune_purge(qdir, qman)
    if opts["apply"] and os.path.exists(qman):
        raise _CliError("a quarantine is already held at %s — run `interrupted prune-temp --purge` "
                        "(or restore it by hand) before quarantining another batch" % qdir)
    now = time.time()
    cands = select_stale_temp_projects(root, now, opts["older_than"], _FOREIGN_TEMP_PREFIXES)
    for c in cands:
        print("%6.1f d  %6d files  %12d bytes  %s" % (c["age_days"], c["files"], c["bytes"], os.path.basename(c["dir"])))
    total_f = sum(c["files"] for c in cands)
    total_b = sum(c["bytes"] for c in cands)
    print("%d dirs, %d files, %d bytes older than %d days under %s"
          % (len(cands), total_f, total_b, opts["older_than"], root))
    if not opts["apply"]:
        print("Dry run: nothing changed. --apply moves these to %s (reversible)." % qdir)
        return 0
    if not cands:
        return 0
    os.makedirs(qdir, mode=0o700, exist_ok=True)
    if os.stat(qdir).st_dev != os.stat(root).st_dev:
        raise _CliError("the quarantine %s is on another volume than %s: a move would be a copy, "
                        "not a reversible rename. Point RESUME_INTERRUPTED_STATE_DIR at a dir on "
                        "the same volume" % (qdir, root))
    head = {"created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "projects_root": root, "older_than_days": opts["older_than"]}
    _write_manifest(qman, dict(head, dirs=cands))  # first: a crash mid-move leaves nothing unnamed
    cutoff = now - opts["older_than"] * 86400.0
    moved = []
    for c in cands:
        dest = os.path.join(qdir, os.path.basename(c["dir"]))
        try:
            if os.path.exists(dest):
                raise OSError("already in the quarantine")
            newest_f, newest_d, _, _ = _tree_stats(c["dir"])
            if max(newest_f, newest_d) >= cutoff:
                raise OSError("written to since the scan")
            os.rename(c["dir"], dest)  # same volume: a rename, fully reversible
            moved.append(c)
        except OSError as e:
            sys.stderr.write("interrupted: could not quarantine %s: %s\n" % (c["dir"], e))
    if moved:
        _write_manifest(qman, dict(head, dirs=moved))  # names exactly what is in the quarantine
    else:
        os.remove(qman)  # nothing held: never leave a manifest that blocks the next --apply
    print("Quarantined %d of %d dirs in %s (manifest: %s). Nothing deleted; "
          "`interrupted prune-temp --purge` deletes them." % (len(moved), len(cands), qdir, qman))
    return 0 if len(moved) == len(cands) else 1


def _prune_purge(qdir, qman):
    """Delete ONLY quarantine/<basename> for each manifest entry whose tree still matches
    the manifest (newest file mtime + file count); vanished or changed entries are skipped."""
    try:
        with open(qman) as fh:
            entries = json.load(fh)["dirs"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise _CliError("no readable quarantine manifest at %s (%s)" % (qman, e)) from None
    purged = 0
    kept = []
    for e in entries:
        name = os.path.basename(os.path.normpath(str(e.get("dir", ""))))  # never a path from the manifest
        p = None if name in ("", ".", "..", _QUARANTINE_MANIFEST) else os.path.join(qdir, name)
        try:
            if p is None:
                raise OSError("%r is not a quarantined dir name" % (e.get("dir"),))
            if os.path.islink(p) or not os.path.isdir(p):
                raise OSError("vanished from the quarantine")
            newest_f, _, files, _ = _tree_stats(p)
            if newest_f != e.get("newest_file_mtime") or files != e.get("files"):
                raise OSError("changed since it was quarantined")
            shutil.rmtree(p)
            purged += 1
        except OSError as err:
            if p and os.path.isdir(p):
                kept.append(e)  # still quarantined: stays in the manifest, never orphaned
            sys.stderr.write("interrupted: skipped %s: %s\n" % (name or e.get("dir"), err))
    if kept:
        _write_manifest(qman, {"dirs": kept})
    else:
        os.remove(qman)
    print("Purged %d dirs from %s; %d still held." % (purged, qdir, len(kept)))
    return 0


def _cli(argv):
    """The public `interrupted` command."""
    try:
        opts = _parse_cli(argv)
    except _CliError as e:
        sys.stderr.write("interrupted: %s\n" % e)
        return 2

    if opts["cmd"] == "help":
        sys.stdout.write(CLI_USAGE)
        return 0

    if opts["cmd"] == "tail":
        try:
            return _run_tail(opts)
        except _CliError as e:
            sys.stderr.write("interrupted: %s\n" % e)
            return 2

    if opts["cmd"] == "mark-picked-up":
        try:
            return _cli_mark_picked_up(opts.get("target"), opts.get("by"))
        except _CliError as e:
            sys.stderr.write("interrupted: %s\n" % e)
            return 2

    if opts["cmd"] == "prune-temp":
        try:
            return _cli_prune_temp(opts)
        except _CliError as e:
            sys.stderr.write("interrupted: %s\n" % e)
            return 2

    return _cli_list_surface(opts)


def _cli_list_surface(opts):
    """The list / recommended / --json browse surface (restored verbatim behaviour:
    mode resolution, pagination, the complete JSON contract)."""
    all_projects = opts["all_projects"]
    mode_label = None
    auto_proj = None
    mtime_floor = None
    if opts.get("project") or opts.get("dir"):
        mode_label = "project (explicit --project/--dir)"
    elif all_projects:
        mode_label = "all projects (--all-projects)"
    else:
        mode, auto_proj, label = _suggest_mode()
        mode_label = "auto — " + label
        if mode == "all":
            all_projects = True
    if all_projects:
        root = _projects_root()
        if os.environ.get("RESUME_INTERRUPTED_PROJECTS_ROOT") and not os.path.isdir(root):
            sys.stderr.write("interrupted: RESUME_INTERRUPTED_PROJECTS_ROOT is set but %r is "
                             "not a directory\n" % root)
            return 2
        try:
            mtime_floor = _all_projects_mtime_floor()
        except _CliError as e:
            sys.stderr.write("interrupted: %s\n" % e)
            return 2
        rows, rec_path, picked_rows = _collect_rows(None, all_projects=True, mtime_floor=mtime_floor,
                                                    include_headless=opts["include_headless"])
        proj = root
    else:
        proj = _resolve_project_dir(opts) if (opts.get("project") or opts.get("dir")) else auto_proj
        if proj is None:  # unreachable in practice (mode "all" flips all_projects above); fail loud, never guess
            sys.stderr.write("interrupted: could not resolve a project directory for this mode\n")
            return 2
        if not os.path.isdir(proj):
            if opts["json"]:
                print(json.dumps({"project_dir": proj, "total": 0, "items": [],
                                  "error": "no such project transcript directory",
                                  "mode": mode_label}))
            else:
                print("mode: %s" % mode_label)
                print("No project transcript directory found (%s)." % proj)
            return 0
        rows, rec_path, picked_rows = _collect_rows(proj, include_headless=opts["include_headless"])

    # --include-picked-up (v0.10.4, G6): the suppressed picked-up rows join the text list,
    # recency-bounded like ORPHANED_NOTE_WINDOW_S so history cannot flood the output.
    # Both populations show: real pickups AND non-effective takeover evidence (failed /
    # unlaunched / stale rows are normal candidates already; effective takeovers land in
    # picked_rows), each labelled with its picked_up_by block and takeover_outcome.
    picked_shown = []
    if opts.get("include_picked_up"):
        cutoff = time.time() - ORPHANED_NOTE_WINDOW_S
        picked_shown = [(f, i) for f, i in picked_rows if _safe_mtime(f) >= cutoff]

    if opts["cmd"] == "recommended":
        rec = [(f, i) for f, i in rows if f == rec_path]
        if opts["json"]:
            print(json.dumps({"project_dir": proj, "mode": mode_label,
                              "recommended": _row_json(rec[0][0], rec[0][1], rec_path)
                              if rec else None}))
        else:
            print("mode: %s" % mode_label)
            if rec:
                print(_render_row(rec[0][0], rec[0][1], rec_path))
            else:
                print("No interrupted session with substantive work across all project folders."
                      if all_projects
                      else "No interrupted session with substantive work in this project.")
        return 0

    if opts["json"]:
        # Never paginated: the JSON contract is the complete set — including the
        # suppressed picked-up sessions, flagged with picked_up_by (the human
        # surfaces suppress them; the machine contract reports the state).
        if all_projects:
            idle = []
            for pd in _all_project_dirs():
                idle.extend(_resumed_idle_sessions(pd, mtime_floor=mtime_floor))
        else:
            idle = _resumed_idle_sessions(proj)
        merged = sorted(list(rows) + list(picked_rows),
                        key=lambda fi: _safe_mtime(fi[0]), reverse=True)
        print(json.dumps({"project_dir": proj, "mode": mode_label, "total": len(merged),
                          "items": [_row_json(f, i, rec_path) for f, i in merged],
                          "resumed_idle": [
                              {"session_id": r["session_id"], "title": r["title"] or "",
                               "resumed_at": datetime.datetime.fromtimestamp(
                                   r["started_at_ms"] / 1000).strftime("%H:%M")}
                              for r in idle]}))
        return 0

    listed = sorted(list(rows) + picked_shown, key=lambda fi: _safe_mtime(fi[0]), reverse=True)
    if not listed:
        print("mode: %s" % mode_label)
        print("No interrupted sessions found across all project folders." if all_projects
              else "No interrupted sessions found in this project.")
        return 0

    blocks = [_render_row(f, i, rec_path) for f, i in listed]
    # The budget is a ceiling on the WHOLE output, so the fixed header, trailer and
    # pagination footer are charged to it rather than being allowed to push a page
    # over the edge.
    budget = opts["max_chars"]
    if budget:
        budget = max(1, budget - (len(LIST_HEADER_CROSS if all_projects else LIST_HEADER)
                                  + len(LIST_TRAILER) + FOOTER_RESERVE))
    shown, start, has_more = _paginate(blocks, opts["limit"], budget, opts["page"])
    if not shown:
        print("Page %d is past the end (%d session(s) total)." % (opts["page"], len(listed)))
        return 0

    parts = ["mode: %s" % mode_label,
             LIST_HEADER_CROSS if all_projects else LIST_HEADER]
    parts.extend(shown)
    if start or has_more:
        parts.append("\n  Showing %d-%d of %d." % (start + 1, start + len(shown), len(listed)))
        if has_more:
            parts.append("  Next: %s" % _next_page_cmd(opts, opts["page"] + 1))
    parts.append(LIST_TRAILER)
    text = "\n".join(parts)
    if opts["max_chars"] and len(text) > opts["max_chars"]:
        # A page always carries at least one WHOLE session, so a budget too small to
        # hold one session plus the fixed header cannot be honoured. Shipping the
        # session and saying so beats both a silent overshoot and a session that no
        # page could ever reach.
        text += ("\n  (--max-chars %d is smaller than one session plus this header, "
                 "so one session is shown anyway.)" % opts["max_chars"])
    print(text)
    return 0


def _parse_cli(argv):
    """Hand-rolled rather than argparse so that --list stays a first-class alias for
    the list subcommand, and so an unrecognised flag is a loud error instead of a
    silent no-op. argv is the full sys.argv."""
    args = list(argv[1:])
    opts = {"cmd": None, "project": None, "dir": None, "limit": 0, "page": 1,
            "max_chars": CLI_MAX_CHARS_DEFAULT, "json": False, "all": False,
            "all_projects": False, "include_picked_up": False,
            "target": None, "records": TAIL_RECORDS_DEFAULT, "chars": TAIL_CHARS_DEFAULT,
            "no_audit": False, "include_headless": False,
            "older_than": PRUNE_DEFAULT_DAYS, "apply": False, "purge": False}
    # The subcommand may sit anywhere, not only first: `interrupted --project P tail ID`
    # failed with "unknown argument tail" (2026-11-18) because the skill teaches options
    # first. A valued option consumes its value below, so `--project tail` is never misread.
    subcommands = ("list", "recommended", "tail", "help", "mark-picked-up", "prune-temp")
    valued = {"--project": "project", "--dir": "dir", "--limit": "limit",
              "--page": "page", "--max-chars": "max_chars",
              "--records": "records", "--chars": "chars", "--by": "by", "--record": "record",
              "--older-than": "older_than"}
    floors = {"page": 1, "records": 1, "chars": 20, "older_than": PRUNE_FLOOR_DAYS}
    while args:
        a = args.pop(0)
        if a in valued:
            key = valued[a]
            if not args:
                raise _CliError("%s needs a value" % a)
            v = args.pop(0)
            if key in ("limit", "page", "max_chars", "records", "chars", "older_than"):
                try:
                    v = int(v)
                except ValueError:
                    raise _CliError("%s needs a whole number, not %s" % (a, v))
                floor = floors.get(key, 0)
                if v < floor:
                    raise _CliError("%s must be %d or more" % (a, floor))
            opts[key] = v
        elif a in ("--apply", "--purge"):
            opts[a[2:]] = True
        elif a == "--no-audit":
            opts["no_audit"] = True
        elif a == "--full":
            opts["full"] = True
        elif a == "--include-headless":
            opts["include_headless"] = True
        elif a == "--include-picked-up":
            opts["include_picked_up"] = True
        elif a in subcommands and opts["cmd"] is None:
            opts["cmd"] = a
        elif opts["cmd"] in ("tail", "mark-picked-up") and not a.startswith("-") and opts["target"] is None:
            opts["target"] = a
        elif a == "--list":
            if opts["cmd"] is None:
                opts["cmd"] = "list"
        elif a == "--json":
            opts["json"] = True
        elif a == "--all":
            opts["all"] = True
            opts["limit"] = 0
            opts["max_chars"] = 0
        elif a == "--all-projects":
            opts["all_projects"] = True
        elif a in ("-h", "--help"):
            opts["cmd"] = "help"
        else:
            raise _CliError("unknown argument %s (try: interrupted --help)" % a)
    if opts["all_projects"] and (opts["project"] or opts["dir"]):
        raise _CliError("--all-projects scans every project folder; --project/--dir pick ONE")
    if opts["cmd"] is None:
        opts["cmd"] = "list"
    if (opts["apply"] or opts["purge"]) and opts["cmd"] != "prune-temp":
        raise _CliError("--apply/--purge belong to prune-temp")
    if opts["apply"] and opts["purge"]:
        raise _CliError("prune-temp takes --apply OR --purge, not both")
    return opts


def _prior_files(proj, current_sid):
    files = [f for f in glob.glob(os.path.join(proj, "*.jsonl"))
             if os.path.basename(f) != "%s.jsonl" % current_sid]
    files.sort(key=os.path.getmtime, reverse=True)
    return files


def _recommended(proj, current_sid):
    """Auto-mode candidate: the most recent SUBSTANTIVE session, iff it was interrupted.
    A clean substantive session (you moved on) suppresses; a killed/empty one is skipped
    so the offer re-appears; a LIVE session (registry says its process is running) is never
    a candidate — UNLESS the transcript itself ended in a terminal API error, which proves
    the session dead even while the process lingers — and neither is one that may still be
    running (no registry answered and the transcript is fresh). Returns (path, info) or
    (None, None)."""
    for f in _prior_files(proj, current_sid):
        info = classify(f)
        if _headless(info):
            continue  # SessionStart notice uses the default: headless transcripts stay out
        if session_live(_sid_of(f)) and not _terminal_kill(info):
            continue
        if picked_up_by(f, proj):
            continue  # v0.9.0: someone already picked this up — never re-offer it
        if not info["has_work"]:
            continue
        if _maybe_running(f, _registry_ok()):
            continue
        return (f, info) if info["interrupted"] else (None, None)
    return (None, None)


# How far forward (in wall-clock terms, i.e. how recent relative to now) to look for
# orphaned queued notes when the full resume-offer is suppressed. Rationale: queued notes
# are near-term, actionable follow-ups ("I fixed the bug and pushed it", "important data
# point") worth surfacing for a couple of weeks, but NOT resurrecting a note from months ago
# the first time this check happens to run. 14 days is a deliberately conservative window:
# long enough to cover a realistic gap between the dead-end probes and the next real session,
# short enough that stale threads go quiet on their own.
ORPHANED_NOTE_WINDOW_S = 14 * 24 * 60 * 60


def _orphaned_queued_notes(proj, current_sid):
    """Queued notes stranded by suppression, from dead-end probes typed AFTER the last clean
    substantive session.

    Real-world shape this fixes (confirmed against this project's own transcripts, not
    hypothetical): a session dies on a kill abrupt enough to leave NOTHING on disk (the
    separately-documented, unfixable platform limitation). The user retries into a brand new
    session; if the API is still down, THAT one is a bare probe too (has_work=False) — often
    several in a row, each just an unanswered "are we back yet?" or, sometimes, a real note
    ("heads up: I manually fixed a bug you created, already pushed") typed while checking.
    Eventually the API recovers and a genuine, clean, substantive session happens.

    _recommended() correctly walks past those has_work=False probes to find the newest
    SUBSTANTIVE session for the resume decision — but that substantive session is
    chronologically OLDER than the probes (new session per retry means retries sort newer,
    since they were created later in wall-clock time). So "the newest substantive session is
    clean" does NOT mean the user has seen or moved past notes queued into probes typed AFTER
    it — it means the opposite: those probes came LATER and are still unacknowledged.

    So this walks the NEWER end of `_prior_files`' newest-first list — i.e. everything before
    the clean top-of-stack substantive session index — collecting queued notes from
    has_work=False probes. It stops if it hits ANY has_work=True session in that newer range:
    that would mean real work actually happened after the probes, which is the caller's
    responsibility (either _recommended's own check, if newest, or a sign the probes were
    already superseded by acknowledged work) — not this function's to reach past.

      - Only runs when the top-of-stack substantive session is clean (suppression active).
        If the newest substantive session was itself interrupted, the full resume banner
        fires instead and this is not consulted.
      - Bounded by ORPHANED_NOTE_WINDOW_S measured back from NOW (not from the clean top's
        mtime — these probes are typically newer than "now minus a bit", so anchoring on the
        clean top would under-cover exactly the sessions we care about). A probe older than
        the window is treated as stale and dropped.

    An "older than a clean session, from an even earlier interrupted session" case was also
    considered (walking backwards past top_idx) but is not exercised here: given sessions are
    created strictly forward in time on each retry, an interrupted session that predates a
    clean session was, by construction, already superseded by that later clean session — the
    user chronologically moved past it. Only the newer-than-clean-top direction reflects how
    sessions actually get created.

    Returns a list of (path, mtime_str, [notes...]) newest-first, or [] if nothing qualifies.
    """
    files = _prior_files(proj, current_sid)
    # Find the newest substantive session and confirm it's the clean one that suppressed.
    top_idx = None
    for i, f in enumerate(files):
        info = classify(f)
        if _headless(info):
            continue  # headless transcripts are not notice material (default skip)
        if info["has_work"]:
            top_idx = i
            break
    if top_idx is None:
        return []
    top = files[top_idx]
    if classify(top)["interrupted"]:
        return []  # newest substantive session is interrupted -> full banner handles it
    cutoff = time.time() - ORPHANED_NOTE_WINDOW_S
    out = []
    for f in files[:top_idx]:  # newer than the clean top, newest-first
        info = classify(f)
        if _headless(info):
            continue  # headless transcripts are not notice material (default skip)
        if session_live(_sid_of(f)) and not _terminal_kill(info):
            continue  # a live probe session is not a dead-end retry; its notes may still land
            # (a probe whose transcript ended in a terminal API error IS dead — kill wins)
        if info["has_work"]:
            break  # real work happened after the probes -> not this function's to reach past
        try:
            if os.path.getmtime(f) < cutoff:
                continue  # this probe is stale; a newer one in the same walk may still qualify
        except OSError:
            continue
        notes = queued_prompts(_records(f))
        if notes:
            out.append((f, _session_time_str(f), notes))
    return out


def _idle_note_lines(idle_notes):
    """The verbatim per-session side-note lines (Global Constraint 4 wording)."""
    out = []
    for r in idle_notes or []:
        when = datetime.datetime.fromtimestamp(r["started_at_ms"] / 1000)
        out.append(_format_side_note(r.get("title") or "untitled session",
                                     r["session_id"][:8], when))
    return out


_grace_warned = {"done": False}


def _outcome_safe(path, proj_dir, registry_dir=None):
    """takeover_outcome with the hook-path env contract: an invalid grace env writes one
    stderr line (loud, once per process) and reads as no-takeover, never a silent default."""
    try:
        return takeover_outcome(path, proj_dir, registry_dir)
    except ValueError as e:
        _warn_once(_grace_warned, "resume-interrupted: %s" % e)
        return ("none", None, None)


def _emit_auto(path, info, others, idle_notes=None, lineage=None, continuing=None,
               takeover=None, extra_lines=None):
    ts = _session_time_str(path)
    d = _quote(info["dangling"])
    queued = queued_prompts(_records(path))
    extra = ("" if others <= 0 else
             " (%d other unanswered prompt%s also exist — ask me to list them.)"
             % (others, "s" if others != 1 else ""))
    # Reason-aware wording: a limit-kill answered the prompt and then died mid-work, so
    # "the request was never completed" (only true for a stall) would misreport it.
    # A limit kill carries a constraint forward; a stall does not. So the reset check runs
    # here and nowhere else (see limit_constraint_stale's caller contract).
    # A quota kill is the ONLY reason that carries a constraint forward, so the reset check
    # runs for it alone (see limit_constraint_stale's caller contract). A connection drop or
    # a busy-server refusal used nothing up: there is no reset to have passed.
    fresh = limit_constraint_stale(path) if info["reason"] == "limit-kill" else None
    if info["reason"] == "limit-kill":
        line = "Last session (%s) was cut off by a usage/API limit mid-task." % ts
        req = "Last request: \"%s\"" % d
    elif info["reason"] == "connection-drop":
        # Named for what it was. Reporting this as a limit made the next session warn about a
        # budget that was never the problem — the exact misread the resume notice must avoid.
        line = "Last session (%s) lost its connection to the API mid-task." % ts
        req = "Last request: \"%s\"" % d
    elif info["reason"] == "api-error":
        line = "Last session (%s) was cut off by an API error mid-task." % ts
        req = "Last request: \"%s\"" % d
    elif info["reason"] == "mid-tool":
        line = "Last session (%s) died between a tool call and its result mid-task." % ts
        req = "Last request: \"%s\"" % d
    else:
        line = "Last session (%s) left a request unanswered." % ts
        req = "Unfinished: \"%s\"" % d
    # Boxed WARNING banner: a SessionStart hook's systemMessage can't emit ANSI colour, so
    # prominence comes from box rules + a caps ⚡ header + blank spacing, not colour. Made
    # visually dominant so it's hard to overlook regardless of where it lands relative to
    # other plugins' SessionStart lines (cross-plugin ordering isn't controllable here).
    # U+26A1 defaults to TEXT presentation without an explicit VS16 (U+FE0F) suffix, so most
    # terminals render it as a plain glyph, not the colour emoji — unlike waypoints' U+1F9ED,
    # which defaults to emoji presentation on its own.
    rule = "━" * 46
    lines = [rule, "⚡️ INTERRUPTED SESSION — likely unfinished work", line, req]
    if continuing:
        # v0.9.0 final-review fix: the notice labels the offered picker-upper the same
        # way the list rows do — it continues the work of the session it picked up.
        lines.append("· %s" % continuing)
    if takeover and takeover[0] in ("failed", "unlaunched", "stale"):
        # v0.10.4: this source is a candidate AGAIN because its takeover was not effective.
        outcome, succ_sid, _tip = takeover
        if outcome == "failed":
            lines.append("· The takeover launch (%s) never did anything (no work records) — "
                         "the unfinished work is still in THIS session." % ((succ_sid or "")[:8]))
        elif outcome == "unlaunched":
            lines.append("· A budget wall was captured but no successor was ever launched — "
                         "this work is unowned.")
        else:
            lines.append("· Its takeover was stale — the source kept working after the capture.")
        lines.append("  Resume with: claude --resume %s" % _sid_of(path))
    if fresh and fresh["stale"]:
        lines.append("↻ A limit reset has passed since then — that limit is no longer current.")
    if queued:
        lines.append("＋ %d queued note%s from that session:"
                     % (len(queued), "s" if len(queued) != 1 else ""))
        for note in queued:
            lines.append("  · \"%s\"" % _quote(note, 90))
    lines += ["Say \"continue\" to resume, or \"list interrupted\" to browse."]
    # v0.9.0: resumed-but-idle sessions are flagged AFTER the candidates — never as
    # candidates or picker rows themselves (they are suppressed upstream).
    for note in _idle_note_lines(idle_notes):
        lines.append(note)
    if lineage:
        lines.append("Takeover lineage: root %s — this session was the successor of %s."
                     % ((lineage[0] or "")[:8], (lineage[1] or "")[:8]))
    lines.extend(extra_lines or [])
    lines.append(rule)
    banner = "\n".join(lines)
    # Name the cause the transcript actually recorded. The generic "usage-limit/API error"
    # phrasing invited the agent to assume a quota problem after a mere network blip.
    cause = {"limit-kill": "a usage/limit error",
             "connection-drop": "a lost connection to the API",
             "api-error": "an API error",
             "mid-tool": "a tool call that never returned its result",
             "stalled": "an unanswered prompt"}.get(info["reason"], "an unanswered prompt or API error")
    ctx = ("⚡️ resume-interrupted: your most recent substantive session (%s) appears to have been "
           "interrupted mid-task (%s), so no note that "
           "the work was unfinished could be written at the time. Likely dangling request: \"%s\". "
           "Proactively offer to pick up where it left off — read the tail of that session's "
           "transcript to recover context, then continue. If the user has clearly moved on, "
           "mention it once and don't push.%s" % (ts, cause, d, extra))
    if fresh:
        # The reason this matters: whatever limit stopped that session was a fact about a
        # PAST period. Carrying it into this one produces confident, wrong caution — the
        # agent throttles work, or tells the user they're blocked, on evidence that expired.
        when = fresh["kill_utc"].strftime("%Y-%m-%d %H:%M UTC")
        how = ("the transcript's own timestamp" if fresh["source"] == "event"
               else "the transcript file's last-modified time, not a recorded event time")
        if fresh["stale"]:
            ctx += (" IMPORTANT — that interruption was a usage/limit error, and at least one "
                    "limit reset boundary (%s) has passed since it happened (kill time %s, from "
                    "%s). The limit that stopped that session is therefore NOT in force now: do "
                    "not warn the user about it, do not treat it as a current constraint, and do "
                    "not scale down the plan because of it. If you need the present state, get it "
                    "from a live signal rather than from that session's error."
                    % (fresh["boundary"].strftime("%Y-%m-%d %H:%M UTC"), when, how))
        else:
            ctx += (" Note: that interruption was a usage/limit error and NO reset boundary has "
                    "passed since (kill time %s, from %s), so the limit may still be in force — "
                    "confirm against a live signal before assuming either way." % (when, how))
    if queued:
        # Keep this universal: surface the lost notes and let the user decide how to keep
        # them (a follow-up, a to-do, whatever tool they use). Do NOT name a specific
        # sibling plugin here — this feature stands alone and must work with none installed.
        ctx += (" That session also has %d earlier note%s queued during the down phase that never "
                "got a reply — surface these and offer to help the user capture each as a "
                "follow-up so it isn't lost: %s"
                % (len(queued), "s" if len(queued) != 1 else "",
                   "; ".join("\"%s\"" % _quote(q, 120) for q in queued)))
    if idle_notes:
        ctx += " Also: " + " ".join(_idle_note_lines(idle_notes))
    if continuing:
        ctx += " (%s — the work of the earlier session continues in this one.)" % continuing
    if takeover and takeover[0] in ("failed", "unlaunched", "stale"):
        outcome, succ_sid, _tip = takeover
        full_sid = _sid_of(path)
        if outcome == "failed":
            ctx += (" Its takeover launch (%s) never did anything, so the unfinished work is "
                    "still here — resume with: claude --resume %s" % ((succ_sid or "")[:8], full_sid))
        elif outcome == "unlaunched":
            ctx += (" A budget wall was captured but no successor was ever launched; this work "
                    "is unowned — resume with: claude --resume %s" % full_sid)
        else:
            ctx += " Its takeover was stale (activity after the capture floor)."
    if lineage:
        ctx += (" This session belongs to a takeover lineage (root %s, source %s): do not "
                "assume it is the sole successor — its source may have been resumed or have "
                "taken back control." % ((lineage[0] or "")[:8], (lineage[1] or "")[:8]))
    if extra_lines:
        ctx += " " + " ".join(extra_lines)
    print(json.dumps({"systemMessage": banner,
                      "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}))


def _emit_orphaned_queued_notes(groups, idle_notes=None, extra_lines=None):
    """Lightweight surfacing (NOT the full resume banner) of queued notes stranded in
    dead-end probe sessions typed AFTER the last clean substantive session. Distinct wording
    so it never reads as "resume a task" — there's no task to resume, just unacknowledged
    notes typed while checking whether a down phase had cleared, worth capturing before
    they're lost. `groups` is the list from _orphaned_queued_notes(). idle_notes (v0.9.0
    final-review fix): resumed-but-idle sessions are folded in here too, so the side note
    surfaces exactly once whatever notice wins the turn."""
    total = sum(len(notes) for _, _, notes in groups)
    rule = "─" * 46
    lines = [rule,
             "✎ QUEUED NOTES from dead-end retry sessions may be unaddressed",
             "Your last substantive session was clean, but %d note%s typed into later "
             "probe/retry session%s never got a reply:"
             % (total, "s" if total != 1 else "", "s" if total != 1 else "")]
    for _, ts, notes in groups:
        for note in notes:
            lines.append("  · (%s) \"%s\"" % (ts, _quote(note, 90)))
    for note in _idle_note_lines(idle_notes):
        lines.append(note)
    lines += ["Ask me to help capture any of these as a follow-up, or say \"list interrupted\"."]
    lines.extend(extra_lines or [])
    lines.append(rule)
    banner = "\n".join(lines)
    flat = "; ".join("\"%s\" (%s)" % (_norm(n)[:120], ts)
                     for _, ts, notes in groups for n in notes)
    ctx = ("resume-interrupted: your most recent SUBSTANTIVE session was clean, so the full "
           "resume offer is intentionally suppressed (there's no unfinished task to resume). "
           "HOWEVER, one or more dead-end probe/retry sessions typed AFTER that clean session "
           "(e.g. while checking whether a down phase had cleared) still hold %d user note%s "
           "that never got a reply and would otherwise be lost forever. Do NOT offer to resume "
           "anything — just surface these once and offer to help capture each as a "
           "follow-up/to-do so nothing actionable is dropped: %s"
           % (total, "s" if total != 1 else "", flat))
    if idle_notes:
        ctx += " Also: " + " ".join(_idle_note_lines(idle_notes))
    if extra_lines:
        ctx += " " + " ".join(extra_lines)
    print(json.dumps({"systemMessage": banner,
                      "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}))


def _emit_lineage_taken_over(f, succ_sid, idle_notes=None, reason="limit-kill",
                             succ_work=0, route=None, n_later=0, extra_lines=None):
    """v0.10.4: the notice for an EFFECTIVELY taken-over session — two states only,
    alive-and-driving / ended-after-work (failed and unlaunched render in _emit_auto via
    its takeover kwarg, because those sources are candidates again). A route=="resume"
    relaunch is worded as a driver, never a "successor". The cause is always the
    transcript's own reason, never an assumed limit. Before a reset the notice NEVER
    suggests resuming; after the reset it names `fa-takeover takeback` as one option."""
    ts = _session_time_str(f)
    alive = session_live(succ_sid)
    cause = {"limit-kill": "was cut off by a usage/API limit mid-task",
             "api-error": "was cut off by an API error",
             "connection-drop": "lost its connection to the API mid-task",
             "mid-tool": "died between a tool call and its result mid-task",
             "stalled": "had an unanswered prompt"}.get(reason,
                                                       "was cut off by an API error mid-task")
    rule = "━" * 46
    if route == "resume":
        head = "⚡️ INTERRUPTED SESSION — driver relaunched"
        if alive:
            state_line = "Driver %s is ALIVE and driving the work." % succ_sid[:8]
        elif succ_work:
            state_line = ("Driver %s ended after %d replies. Resume it: claude --resume %s"
                          % (succ_sid[:8], succ_work, succ_sid))
        else:
            state_line = "Driver %s has ended." % succ_sid[:8]
    else:
        head = "⚡️ INTERRUPTED SESSION — taken over by a successor"
        if alive:
            state_line = ("Taken over by %s — ALIVE and driving the work. Do not resume the "
                          "killed session; look at the successor." % succ_sid[:8])
        elif succ_work:
            state_line = ("Taken over by %s — ended after %d replies. Resume that one: "
                          "claude --resume %s" % (succ_sid[:8], succ_work, succ_sid))
        else:
            state_line = "Taken over by %s — ended." % succ_sid[:8]
    lines = [rule, head,
             "Last session (%s) %s." % (ts, cause),
             state_line]
    if n_later:
        lines.append("· %d other takeover%s exist in this lineage; current driver %s."
                     % (n_later, "s" if n_later != 1 else "", succ_sid[:8]))
    fresh = limit_constraint_stale(f)
    if fresh and fresh["stale"]:
        lines.append("↻ A limit reset has passed since the kill — taking back control is one "
                     "option: fa-takeover takeback %s." % succ_sid[:8])
    for note in _idle_note_lines(idle_notes):
        lines.append(note)
    lines.extend(extra_lines or [])
    lines.append(rule)
    ctx = ("⚡️ resume-interrupted: your most recent substantive session (%s) %s and a "
           "takeover driver (%s, %s) took over its work. Do not resume the killed "
           "session while the driver drives — look at the driver instead."
           % (ts, cause, succ_sid[:8], "alive" if alive else "ended"))
    if n_later:
        ctx += " %d other takeover(s) exist in this lineage; current driver %s." % (n_later, succ_sid[:8])
    if not alive and succ_work:
        ctx += (" The driver ended after %d replies — resume it with: claude --resume %s"
                % (succ_work, succ_sid))
    if fresh and fresh["stale"]:
        ctx += (" A limit reset has passed since the kill (kill time %s UTC), so taking back "
                "control with `fa-takeover takeback %s` is one option if the user wants it "
                "— a suggestion, not an instruction."
                % (fresh["kill_utc"].strftime("%Y-%m-%d %H:%M UTC"), succ_sid[:8]))
    if idle_notes:
        ctx += " Also: " + " ".join(_idle_note_lines(idle_notes))
    if extra_lines:
        ctx += " " + " ".join(extra_lines)
    print(json.dumps({"systemMessage": "\n".join(lines),
                      "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}))


def _emit_idle_side_notes(idle_notes, extra_lines=None):
    """v0.9.0: the lightweight notice when there is nothing to resume but sessions were
    resumed and have sat idle since — one side-note line per session, verbatim wording,
    never a resume offer."""
    rule = "─" * 46
    lines = [rule, "⏳ RESUMED BUT IDLE — no resume offer, just a heads-up"]
    lines.extend(_idle_note_lines(idle_notes))
    lines.extend(extra_lines or [])
    lines.append(rule)
    ctx = ("resume-interrupted: %d session(s) in this project were resumed but have done "
           "nothing since their new process started: %s Surface this once as a suggestion; "
           "do not push, and do not offer them as resume candidates."
           % (len(idle_notes), " ".join(_idle_note_lines(idle_notes))))
    if extra_lines:
        ctx += " " + " ".join(extra_lines)
    print(json.dumps({"systemMessage": "\n".join(lines),
                      "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}))


def _encode_project_path(path):
    """Claude Code's transcript-directory encoding for a real filesystem path:
    /Users/me/Work.dir -> -Users-me-Work-dir. Exposed as its own function so the
    CLI can do this FOR the user (--project) instead of making them hand-build a
    path like ~/.claude/projects/-Users-me-Work-dir."""
    return os.path.abspath(os.path.expanduser(path)).replace("/", "-").replace(".", "-")


def _projects_root():
    # RESUME_INTERRUPTED_PROJECTS_ROOT overrides the projects root (tests; unusual installs).
    # Returned as-is: the CLI validates it loudly where it CONSUMES it (--all-projects), while
    # the hook path stays fail-open (a bad override must not fail every session's startup).
    return os.environ.get("RESUME_INTERRUPTED_PROJECTS_ROOT") or os.path.expanduser("~/.claude/projects")


def _project_dir_from_cwd():
    return os.path.join(_projects_root(), _encode_project_path(os.getcwd()))


def _git_toplevel(path):
    """The git work-tree root containing `path`, or None. Never reads argv; fails closed."""
    try:
        p = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, timeout=5)
    except Exception:
        return None
    if p.returncode != 0:
        return None
    top = (p.stdout or "").strip()
    return os.path.realpath(top) if top else None


def _suggest_mode():
    """(mode, project_dir_or_None, label) — where a resume suggestion looks by default.

    Invoked from inside a repo checkout: project-scoped — prefer sessions from the SAME
    repo's project folder (the encoded folder of the git toplevel, so a subdir cwd still
    lands on the repo's own transcripts). Invoked from home or any folder not inside a
    repo: all projects — home is where cross-repo work happens, and the home project
    folder alone would hide every other repo's interruptions. --project/--dir/--all-projects
    override this auto mode explicitly.
    """
    cwd = os.getcwd()
    top = _git_toplevel(cwd)
    home = os.path.realpath(os.path.expanduser("~"))
    if top and top != home:
        return ("project", os.path.join(_projects_root(), _encode_project_path(top)),
                "project-scoped (%s)" % top)
    return ("all", None,
            "all projects (%s is not inside a repo)" % cwd)


def _all_project_dirs():
    """Every project transcript directory under the projects root, for --all-projects."""
    root = _projects_root()
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return []
    return [os.path.join(root, e) for e in entries if os.path.isdir(os.path.join(root, e))]


def _all_projects_mtime_floor():
    """--all-projects bounds its work to RECENT sessions: classify() parses whole transcripts,
    so an ancient multi-GB store must not hang the listing (review finding 2026-10-31), and a
    recovery target is a recent interruption anyway. Default 14 days; 0 disables the bound;
    set-but-invalid is a loud error (explicit overrides fail loudly)."""
    raw = os.environ.get("RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S")
    if raw is None:
        return time.time() - 14 * 86400
    try:
        window = float(raw)
    except ValueError as err:
        raise _CliError("RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S must be a number of "
                        "seconds, not %r" % raw) from err
    if window < 0:
        raise _CliError("RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S must be >= 0, not %r" % raw)
    return time.time() - window if window > 0 else None


def _session_title(path):
    """The session's custom window title, from the sidecar <sid>/custom-title.json next to the
    transcript (shape: {"customTitle": "..."}). Missing, corrupt or unreadable -> \"\" — a
    title is decoration, never fatal."""
    sid = _sid_of(path)
    sidecar = os.path.join(os.path.dirname(path), sid, "custom-title.json")
    try:
        with open(sidecar, encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    title = data.get("customTitle")
    return title if isinstance(title, str) else ""


# ----------------------------------------------------------------------------
# Public CLI (bin/interrupted). The SessionStart hook invokes this script with NO
# arguments and hook JSON on stdin; the CLI is therefore everything WITH arguments,
# which is what keeps the two modes from ever being confused for one another.
# ----------------------------------------------------------------------------

# Claude Code returns roughly 30,000 characters of a successful command's output
# inline before switching to a preview plus a saved file. Default a page just under
# that so the common invocation stays readable in-session; --all opts out.
CLI_MAX_CHARS_DEFAULT = int(os.environ.get("RESUME_INTERRUPTED_MAX_CHARS") or 26000)

# `interrupted tail`: how much of a transcript's end to condense by default, and the ceiling on
# an audit digest appended to it (a digest is a pointer to the full scan, not the scan itself).
TAIL_RECORDS_DEFAULT = 12
TAIL_CHARS_DEFAULT = 240
AUDIT_DIGEST_MAX_CHARS = 6000
AUDIT_SCAN_TIMEOUT_S = 60

CLI_USAGE = """interrupted -- list the sessions that were cut off mid-task.

Where it looks (the mode is printed on the first output line as "mode: ..."):
  invoked from inside a repo checkout -> project-scoped: sessions from the same repo's
      project folder first (the git toplevel's transcripts, so a subdir cwd still lands
      on the repo's own). Invoked from home or any folder not inside a repo -> ALL
      projects. --project/--dir pin one project explicitly; --all-projects forces all.
  A session whose transcript ENDS in a terminal API error (limit-kill / api-error /
  connection-drop) is dead even if its launcher process still shows alive in the
  registry — the kill outranks the registry. The registry only filters ambiguous
  tails, so a live, progressing session is never offered.

Usage:
  interrupted                        list interrupted sessions, newest first
  interrupted list [options]         the same, said explicitly
  interrupted recommended [options]  only the session most worth resuming
  interrupted --list [options]       compatibility alias for list
  interrupted tail SESSION [options] read one transcript's tail: the last conversational
                                     records condensed, every unanswered prompt (queue-operation
                                     records included), unanswered tool calls, the detector's
                                     verdict, a reset-boundary check, and -- when the
                                     audit-loose-ends plugin is installed -- its digest.
                                     SESSION is a transcript path or a session-id prefix:
                                     looked up in the current project's folder, then in
                                     EVERY project folder (a session id is unique). An
                                     explicit --project/--dir pins the lookup to that one
                                     folder; --all-projects skips straight to all of them.
  interrupted mark-picked-up OLD --by NEW
                                     record that OLD's work was picked up in session NEW —
                                     the resume-interrupted skill runs this after it resumes
                                     OLD in the current session. Writes ONLY the picked-up
                                     marks file; every other path stays read-only. A marked
                                     session is no longer offered anywhere.
  interrupted prune-temp [--older-than N] [--apply | --purge]
                                     throwaway temp project dirs (-tmp-, -private-tmp-,
                                     -var-folders-, -private-var-folders-) whose newest
                                     write ANYWHERE in the tree is older than N days
                                     (default %d, floor %d). Default: dry run, changes
                                     nothing. --apply moves them to <state dir>/quarantine
                                     (a same-volume rename; one batch at a time).
                                     --purge deletes only what the quarantine manifest
                                     names and that is unchanged since; the rest is kept.

Options and the subcommand may come in any order:
  `interrupted --project P tail ID` == `interrupted tail ID --project P`.

Options:
  --records N      tail: how many trailing conversational records to show (default %d).
  --chars N        tail: clip each record's text to N characters (default %d).
  --full           tail: do not clip — the lossless view.
  --record N|UUID  tail: print ONE full raw record and exit (#N = 1-based JSONL line).
  --no-audit       tail: skip the audit-loose-ends digest even when it is installed.
  --include-headless
                   list/recommended: also show headless (sdk-cli) transcripts. They are
                   skipped by default (user decision 2026-11-29) — headless runs are
                   probes, not work; the SessionStart notice always uses the default.
  --include-picked-up
                   list: also show sessions whose work was already picked up (marked /
                   resumed / continued / effective takeover), each labelled with its
                   pickup and its takeover outcome, bounded to the last 14 days. The
                   default list and the SessionStart notice keep hiding them; --json
                   always reports them. Fails a loud "unknown argument" on ≤0.10.3.
  --project PATH   read the project whose working directory is PATH, instead of
                   the current directory. The transcript-directory encoding is
                   done for you, so pass a real path such as "$HOME".
  --dir DIR        read an already-encoded transcript directory directly
                   (diagnostics; --project is the friendlier form).
  --limit N        at most N sessions per page. 0 means no item limit.
  --page N         which page to show, 1-based.
  --max-chars N    end a page before it exceeds N characters (default %d).
                   0 disables the character budget.
  --all            no item and no character limit. For an ordinary terminal or a
                   redirection; may exceed what Claude Code shows inline.
  --all-projects   scan every project folder under ~/.claude/projects (or
                   RESUME_INTERRUPTED_PROJECTS_ROOT), not just this one. Works with
                   list/recommended (each row is labelled with its project folder)
                   and tail (find SESSION in any folder).
                   Bounded to the last 14 days of writes (classify parses whole
                   transcripts; RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S seconds
                   overrides, 0 disables). Default when invoked outside any repo.
  --json           complete machine-readable output. Never paginated.
  -h, --help       this text.

Environment:
  RESUME_INTERRUPTED_MAX_CHARS         default for --max-chars.
  RESUME_INTERRUPTED_AUDIT_SCAN        explicit path to audit-scan.py for `tail`. Set but not a
                                       file is an error, never a silent fallback.
  RESUME_INTERRUPTED_PLUGINS_DIR       plugins directory searched for audit-loose-ends
                                       (default ~/.claude/plugins).
  RESUME_INTERRUPTED_SESSIONS_DIR      live-session registry (default ~/.claude/sessions).
  RESUME_INTERRUPTED_STATE_DIR         picked-up marks dir (default
                                       ${XDG_STATE_HOME:-~/.local/state}/resume-interrupted).
                                       Set but not a directory is an error for
                                       mark-picked-up, never a silent fallback.
  FA_TAKEOVER_DIR                      free-agents takeover root: its lineage/*.jsonl
                                       journals say which sessions a takeover successor
                                       already picked up (default
                                       ${XDG_STATE_HOME:-~/.local/state}/free-agents/takeovers/lineage;
                                       absent -> skipped, today's behaviour).
  RESUME_INTERRUPTED_PROJECTS_ROOT     projects root for --all-projects (default
                                       ~/.claude/projects). Set but not a directory is an
                                       error for --all-projects, never a silent fallback.
  RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S
                                       --all-projects recency window in seconds (default
                                       1209600 = 14 days; 0 disables). Invalid is an error.

Read-only except `mark-picked-up` and `prune-temp --apply/--purge`: no recovery state
is ever modified; the picked-up marks file and the throwaway temp project dirs are the
only things it writes.
""" % (PRUNE_DEFAULT_DAYS, PRUNE_FLOOR_DAYS, TAIL_RECORDS_DEFAULT, TAIL_CHARS_DEFAULT, CLI_MAX_CHARS_DEFAULT)


# Room set aside for the two pagination-footer lines, so adding them can never be
# what tips a page over its character budget.
FOOTER_RESERVE = 120

LIST_HEADER = "Interrupted sessions in this project (most recent first):\n"
LIST_HEADER_CROSS = "Interrupted sessions across ALL project folders (most recent first):\n"

LIST_TRAILER = (
    "\n  '>' = most likely the one to resume (most recent session with real work).\n"
    "  [work] had substantive work; [probe] only an unanswered prompt — usually a failed\n"
    "  availability check, but shown in case it was a real request typed on a dead connection.")


def _resolve_project_dir(opts):
    """--dir wins (it is already encoded), then --project (encoded here), then cwd."""
    if opts.get("dir"):
        return opts["dir"]
    if opts.get("project"):
        return os.path.join(_projects_root(), _encode_project_path(opts["project"]))
    return _project_dir_from_cwd()


def _collect_rows(proj, all_projects=False, mtime_floor=None, include_headless=False):
    """All interrupted sessions newest-first, plus the recommended one.

    The recommendation is derived from the COMPLETE set, never from a page, so
    paginating can never move or lose the '>' marker. all_projects=True scans every
    project directory under the projects root (depth-1 per directory: subagent
    transcripts live in a per-session subagents/ subdir and are never seen — and an
    explicit guard keeps out one symlinked to project level). mtime_floor bounds the
    cross-project scan to recent transcripts (classify parses whole files)."""
    reg_ok = _registry_ok()
    rows = []
    picked_rows = []         # suppressed picked-up sessions, kept for the --json contract
    continuing_labels = {}   # picker-upper transcript path -> label for the work it continues
    for pdir in (_all_project_dirs() if all_projects else [proj]):
        for f in _prior_files(pdir, current_sid=""):
            if all_projects and "subagents" in os.path.realpath(f).split(os.sep):
                continue  # defense in depth: a subagent transcript, including one whose
            # SYMLINK sits at project level (the link path itself names no subagents part)
            if mtime_floor and _safe_mtime(f) < mtime_floor:
                continue  # outside the recency window — not a recovery target
            info = classify(f)
            if not include_headless and _headless(info):
                continue  # headless (sdk-cli) skipped unless --include-headless (2026-11-29)
            if session_live(_sid_of(f)) and not _terminal_kill(info):
                continue  # a LIVE session is not an interrupted one — unless its transcript
                # ended in a terminal API error, which proves the session dead (kill wins)
            if info["interrupted"]:
                pu = picked_up_by(f, pdir)
                if pu:
                    # v0.9.0: the session's work was already picked up. It is never OFFERED
                    # (dropped from the text rows here); --json still reports it flagged
                    # picked_up_by — the complete, never-paginated contract. When its
                    # picker-upper (marked / continued routes) is a transcript in this
                    # project AND is itself interrupted, THAT one is offered, labelled with
                    # what it continues (the newest context wins).
                    by_sid, how = pu
                    pk: dict[str, object] = dict(info, picked_up_by={"by": by_sid, "how": how},
                                                 takeover_outcome=_outcome_safe(f, pdir)[0])
                    if all_projects:
                        pk["project"] = os.path.basename(pdir)
                        pk["title"] = _session_title(f)
                    picked_rows.append((f, pk))
                    if how in ("marked", "continued"):
                        exact = os.path.join(pdir, by_sid + ".jsonl")
                        hits = ([exact] if os.path.isfile(exact) else []) + sorted(
                            h for h in glob.glob(os.path.join(pdir, glob.escape(by_sid) + "*.jsonl"))
                            if h != exact)
                        if hits and classify(hits[0])["interrupted"]:
                            old = _session_title(f) or _norm(info["dangling"])[:60]
                            continuing_labels.setdefault(hits[0], "continuing \"%s\"" % old)
                    continue
                extra: dict[str, object] = {"may_be_running": _maybe_running(f, reg_ok),
                                            "takeover_outcome": _outcome_safe(f, pdir)[0]}
                if all_projects:
                    extra["project"] = os.path.basename(pdir)
                    extra["title"] = _session_title(f)
                info = dict(info, **extra)
                rows.append((f, info))
    rows.sort(key=lambda fi: os.path.getmtime(fi[0]), reverse=True)
    if continuing_labels:
        rows = [(f, dict(info, continuing=continuing_labels[f])
                 if f in continuing_labels else info) for f, info in rows]
    rec_path = None
    for f, info in rows:  # newest-first: first substantive interrupted is the pick
        if info["has_work"] and not info.get("may_be_running"):
            rec_path = f
            break
    return rows, rec_path, picked_rows


def _render_row(f, info, rec_path):
    """One session's lines, as a single string with no trailing newline."""
    mark = "> RECOMMENDED" if f == rec_path else "             "
    kind = "work " if info["has_work"] else "probe"
    note = " downtime-note" if info.get("is_downtime_note") else ""
    lines = ["  %s  %s  [%s]  %2dwt  %-10s%s  \"%s\"" % (
        mark, _session_time_str(f), kind, info.get("work_count", 0),
        info["reason"], note, _norm(info["dangling"])[:80])]
    # Every note queued during the down phase, so a multi-note queue isn't lost to
    # the single trailing quote above (each is a candidate follow-up).
    for q in queued_prompts(_records(f)):
        lines.append("                   · queued: \"%s\"" % (_norm(q)[:90]))
    if info.get("may_be_running"):
        lines.append("                   · may still be running (no live-session registry answered)")
    if info.get("continuing"):
        lines.append("                   · %s" % info["continuing"])
    if info.get("project"):
        title = info.get("title") or ""
        lines.append("                   · project %s%s" % (
            info["project"], (" — \"%s\"" % _norm(title)[:70]) if title else ""))
    if info.get("picked_up_by"):
        by = info["picked_up_by"]
        extra = " — takeover outcome: %s" % info["takeover_outcome"] \
            if info.get("takeover_outcome") and info["takeover_outcome"] != "none" else ""
        lines.append("                   · picked up by %s (%s)%s" % (
            str(by.get("by", ""))[:8], by.get("how", ""), extra))
        # v0.10.4 (G6): the /resume-invisible use case — show the FULL id (row short ids
        # are not resume-able) with the ready command
        lines.append("                   · session %s — resume with: claude --resume %s"
                     % (_sid_of(f), _sid_of(f)))
    return "\n".join(lines)


def _paginate(blocks, limit, max_chars, page):
    """Slice pre-rendered blocks into pages by BOTH an item count and a character
    budget, whichever binds first. Returns (page_blocks, start_index, has_more).

    Character-bounded pages are why this is not a simple list slice: title and
    queued-note lengths vary, so a fixed item count either wastes the budget or
    overshoots it. A block always lands whole -- one session is never split across
    a page boundary. A single oversized block is still emitted alone, so no session
    can be silently unreachable."""
    pages = []
    cur, cur_chars = [], 0
    for b in blocks:
        n = len(b) + 1
        over_items = limit and len(cur) >= limit
        over_chars = max_chars and cur and (cur_chars + n) > max_chars
        if over_items or over_chars:
            pages.append(cur)
            cur, cur_chars = [], 0
        cur.append(b)
        cur_chars += n
    if cur or not pages:
        pages.append(cur)
    idx = page - 1
    if idx >= len(pages):
        return [], sum(len(p) for p in pages), False
    start = sum(len(p) for p in pages[:idx])
    return pages[idx], start, idx + 1 < len(pages)


def _next_page_cmd(opts, page):
    """The exact command that shows the next page, echoing the options in force."""
    parts = ["interrupted", "list"]
    if opts.get("all_projects"):
        parts.append("--all-projects")
    if opts.get("project"):
        parts.append("--project %s" % opts["project"])
    if opts.get("dir"):
        parts.append("--dir %s" % opts["dir"])
    if opts.get("limit"):
        parts.append("--limit %d" % opts["limit"])
    if opts.get("max_chars") != CLI_MAX_CHARS_DEFAULT:
        parts.append("--max-chars %d" % opts["max_chars"])
    parts.append("--page %d" % page)
    return " ".join(parts)


def _row_json(f, info, rec_path):
    return {"path": f,
            "session_id": os.path.splitext(os.path.basename(f))[0],
            "time": _session_time_str(f),
            "kind": "work" if info["has_work"] else "probe",
            "work_count": info.get("work_count", 0),
            "reason": info["reason"],
            "is_downtime_note": bool(info.get("is_downtime_note")),
            "may_be_running": bool(info.get("may_be_running")),
            "project": info.get("project"),
            "title": info.get("title") or "",
            "dangling": _norm(info["dangling"]),
            "queued": [_norm(q) for q in queued_prompts(_records(f))],
            "continuing": info.get("continuing"),
            "picked_up_by": info.get("picked_up_by"),
            "takeover_outcome": info.get("takeover_outcome"),
            "recommended": f == rec_path}


# ----------------------------------------------------------------------------
# `interrupted tail` -- the transcript tail parser. Recovery step 3-4 of SKILL.md used to be
# done by hand-rolled inline python every time; this is that, once, read-only.
# ----------------------------------------------------------------------------

def _clip(s, n):
    s = _norm(s)
    return s if len(s) <= n else s[:max(1, n - 1)].rstrip() + "…"


def _tool_input_summary(inp):
    """One short `key=value` for a tool call's input: enough to recognise the call."""
    if not isinstance(inp, dict) or not inp:
        return ""
    for k in ("command", "file_path", "path", "pattern", "query", "url", "skill", "description",
              "prompt"):
        if k in inp:
            return "%s=%s" % (k, _norm(str(inp[k])))
    return ",".join(sorted(str(k) for k in inp))


def _result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content
                        if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _condense_record(idx, rec, n):
    """One conversational record -> {index, role, parts:[str]}; None if nothing to show.
    Thinking blocks are skipped: they carry no recoverable intent and a lot of noise."""
    m = rec.get("message") or {}
    role = m.get("role")
    c = m.get("content")
    parts = []
    if isinstance(c, str):
        if c.strip():
            parts.append(_clip(c, n))
    elif isinstance(c, list):
        for b in c:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "text" and (b.get("text") or "").strip():
                parts.append(_clip(b["text"], n))
            elif t == "tool_use":
                s = _tool_input_summary(b.get("input"))
                parts.append(_clip("tool_use %s%s [%s]" % (
                    b.get("name") or "?", " " + s if s else "", b.get("id") or "?"), n))
            elif t == "tool_result":
                flag = "ERROR" if b.get("is_error") else "ok"
                parts.append(_clip("tool_result [%s] %s: %s" % (
                    b.get("tool_use_id") or "?", flag, _result_text(b.get("content"))), n))
    if not parts:
        return None
    return {"index": idx + 1, "uuid": rec.get("uuid"),   # obs 0188: #N = 1-based JSONL line
            "role": role, "error_turn": bool(rec.get("isApiErrorMessage")),
            "parts": parts}


def _tail_records(recs, count, n):
    """The last `count` conversational records, condensed. Only type user/assistant count:
    the api-request-blob bookkeeping records also carry a role and would otherwise crowd out
    the real turns."""
    shown = []
    for i in range(len(recs) - 1, -1, -1):
        o = recs[i]
        if o.get("type") not in ("user", "assistant"):
            continue
        row = _condense_record(i, o, n)
        if row:
            shown.append(row)
            if len(shown) >= count:
                break
    shown.reverse()
    return shown


def _resolve_tail_target(opts):
    """A transcript path, or a session-id prefix: the cwd's project folder first, then every
    project folder. An explicit --project/--dir is strict (never widened)."""
    target = opts["target"]
    if not target:
        raise _CliError("tail needs a session: a transcript path or a session-id prefix "
                        "(try: interrupted tail --help)")
    if os.path.isfile(target):
        return target
    if os.sep in target or target.endswith(".jsonl"):
        raise _CliError("no such transcript: %s" % target)
    explicit = bool(opts.get("project") or opts.get("dir"))
    if not opts.get("all_projects"):
        proj = _resolve_project_dir(opts)
        if explicit and not os.path.isdir(proj):
            raise _CliError("no session %r: project transcript directory %s does not exist"
                            % (target, proj))
        hits = sorted(glob.glob(os.path.join(proj, target + "*.jsonl"))) if os.path.isdir(proj) else []
        if len(hits) > 1:
            raise _CliError("%r is ambiguous in %s: %s" % (
                target, proj, ", ".join(os.path.basename(h)[:12] for h in hits[:6])))
        if hits:
            return hits[0]
        if explicit:  # a pinned project is an instruction: never widen it silently
            raise _CliError("no transcript starting with %r in %s" % (target, proj))
    # A session id is unique across every project folder, so an unpinned lookup that misses
    # the cwd's folder searches them all (a targeted resume from another cwd, 2026-11-18).
    root = _projects_root()
    hits = sorted(h for d in _all_project_dirs()
                  for h in glob.glob(os.path.join(d, target + "*.jsonl")))
    if not hits:
        raise _CliError("no transcript starting with %r in any project folder under %s"
                        % (target, root))
    if len(hits) > 1:
        raise _CliError("%r is ambiguous across project folders: %s" % (
            target, ", ".join(os.path.relpath(h, root)[:60] for h in hits[:6])))
    return hits[0]


def _version_key(name):
    """Numeric sort key for a version directory name; non-numeric parts sort as 0 so a stray
    directory can never outrank a real release. Lexical order is wrong: 0.9.0 > 0.13.1."""
    return tuple(int(p) if p.isdigit() else 0 for p in re.split(r"[.\-+]", name))


def _find_audit_scan():
    """Path to audit-loose-ends' audit-scan.py, or None when the plugin is not installed.

    Order: RESUME_INTERRUPTED_AUDIT_SCAN (explicit; set but unusable is an ERROR, never a
    fall-through to the next layer) -> the installPath installed_plugins.json records -> the
    highest numeric version under cache/*/audit-loose-ends. A SOFT dependency: absence is a
    silent None, only a bad explicit override raises."""
    override = os.environ.get("RESUME_INTERRUPTED_AUDIT_SCAN")
    if override:
        if not os.path.isfile(override):
            raise _CliError("RESUME_INTERRUPTED_AUDIT_SCAN=%s is not a file" % override)
        return override
    base = os.environ.get("RESUME_INTERRUPTED_PLUGINS_DIR") or os.path.expanduser("~/.claude/plugins")
    try:
        with open(os.path.join(base, "installed_plugins.json"), encoding="utf-8") as fh:
            plugins = (json.load(fh) or {}).get("plugins") or {}
        for key, entries in plugins.items():
            if key.split("@")[0] != "audit-loose-ends" or not isinstance(entries, list):
                continue
            for e in reversed(entries):
                cand = os.path.join((e or {}).get("installPath") or "", "scripts", "audit-scan.py")
                if os.path.isfile(cand):
                    return cand
    except (OSError, ValueError, AttributeError):
        pass  # no registry / unreadable: fall through to the cache scan
    cands = glob.glob(os.path.join(base, "cache", "*", "audit-loose-ends", "*", "scripts",
                                   "audit-scan.py"))
    if not cands:
        return None
    return max(cands, key=lambda p: _version_key(os.path.basename(os.path.dirname(os.path.dirname(p)))))


def _run_audit_scan(scan, transcript):
    """Run the scanner on ONE explicit transcript path (never --last: it ranks by mtime).
    Returns {status, text}; never raises, so a broken scanner cannot take the tail down."""
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
    # The scanner's wrong-subject guard compares against this session's id and would call the
    # resumed session "NOT THIS SESSION" -- true, and exactly the point of resuming it.
    try:
        r = subprocess.run([sys.executable, scan, transcript], capture_output=True, text=True,
                           timeout=AUDIT_SCAN_TIMEOUT_S, env=env)
    except subprocess.TimeoutExpired:
        return {"status": "timeout after %ds" % AUDIT_SCAN_TIMEOUT_S, "text": "", "scanner": scan}
    except OSError as e:
        return {"status": "could not start: %s" % e, "text": "", "scanner": scan}
    if r.returncode != 0:
        first = (r.stderr.strip().splitlines() or ["no stderr"])[0]
        return {"status": "scanner exited %d: %s" % (r.returncode, first), "text": "",
                "scanner": scan}
    text = r.stdout.strip()
    if len(text) > AUDIT_DIGEST_MAX_CHARS:
        text = text[:AUDIT_DIGEST_MAX_CHARS].rstrip() + (
            "\n… (digest cut at %d chars; run: python3 %s %s)" % (
                AUDIT_DIGEST_MAX_CHARS, scan, transcript))
    return {"status": "ok", "text": text, "scanner": scan}


def _reset_check(path, recs, reason):
    """The reset-boundary arithmetic, offered for EVERY interrupted session. Only (E) knows it
    was a quota kill; a mid-tool or stalled death can be one too when the kill beat the API reply
    and left no error turn, so the verdict is labelled with when it applies."""
    fresh = limit_constraint_stale(path, recs)
    if fresh is None:
        return {"applies": reason == "limit-kill", "known": False, "text": "no readable kill time"}
    when = fresh["kill_utc"].strftime("%Y-%m-%d %H:%M UTC")
    src = "transcript timestamp" if fresh["source"] == "event" else "file mtime, not an event time"
    if fresh["stale"]:
        verdict = ("a reset boundary (%s) HAS passed since the kill at %s (%s) -- a quota limit "
                   "would no longer be in force" % (fresh["boundary"].strftime("%Y-%m-%d %H:%M UTC"),
                                                    when, src))
    else:
        verdict = ("no reset boundary has passed since the kill at %s (%s) -- a quota limit may "
                   "still apply; confirm against a live signal" % (when, src))
    return {"applies": reason == "limit-kill", "known": True, "stale": fresh["stale"], "text": verdict}


def _print_full_record(recs, key):
    """obs 0188: expand one tail row to its full raw record — by #N (1-based JSONL line)
    or by record uuid — so the condensed view never forces a hand-rolled search."""
    hit = None
    if key.isdigit():
        n = int(key)
        if 1 <= n <= len(recs):
            hit = recs[n - 1]
    else:
        for r in recs:
            if r.get("uuid") == key:
                hit = r
                break
    if hit is None:
        raise _CliError("no record %r (use #N = 1-based JSONL line, or a record uuid)" % key)
    print(json.dumps(hit, ensure_ascii=False))
    return 0


def _run_tail(opts):
    path = _resolve_tail_target(opts)
    recs = _records(path)
    if not recs:
        raise _CliError("%s has no readable records" % path)
    if opts.get("full"):
        opts["chars"] = 10 ** 9   # obs 0188: --full is lossless — no clipping anywhere
    if opts.get("record") is not None:
        return _print_full_record(recs, opts["record"])
    sid = _sid_of(path)
    info = classify(path)
    reg_live = session_live(sid)
    live = reg_live and not _terminal_kill(info)
    pu = picked_up_by(path, os.path.dirname(path))
    queue_texts = {_norm(o.get("content") or "")[:60] for o in recs
                   if o.get("type") == "queue-operation"}
    queued = [{"text": _norm(q), "source": "queue-operation" if _norm(q)[:60] in queue_texts
               else "user turn"} for q in queued_prompts(recs)]
    unanswered = [{"id": i, "tool": n} for i, n in _unanswered_tool_uses(recs)]
    reset = _reset_check(path, recs, info["reason"]) if info["interrupted"] else None
    rows = _tail_records(recs, opts["records"], opts["chars"])
    audit = None
    if not opts["no_audit"]:
        scan = _find_audit_scan()  # raises on a bad explicit override, even before any output
        if scan:
            audit = _run_audit_scan(scan, path)

    if opts["json"]:
        print(json.dumps({
            "path": path, "session_id": sid, "records_total": len(recs),
            "interrupted": info["interrupted"], "reason": info["reason"], "live": bool(live),
            "registry_live": bool(reg_live),
            "dangling": _norm(info["dangling"]), "queued": queued,
            "picked_up_by": {"by": pu[0], "how": pu[1]} if pu else None,
            "unanswered_tool_use": unanswered, "reset_check": reset, "records": rows,
            "audit": audit}))
        return 0

    out = ["transcript  %s" % path,
           "session     %s   (%d records; read-only)" % (sid, len(recs)),
           "resume      claude --resume %s   (full id — list row ids are not resume-able)" % sid,
           "verdict     %s%s%s" % (
               ("interrupted: " + info["reason"]) if info["interrupted"] else "not interrupted",
               "" if info["has_work"] else " (no substantive work)",
               "   LIVE session -- do not double-drive" if live else
               ("   registry process alive, but the transcript ended in a terminal API error"
                " — the session is dead" if reg_live else ""))]
    if pu:
        out.append("picked up  by %s (%s) — its work continues there; not a resume candidate"
                   % (pu[0], pu[1]))
    if info["dangling"]:
        out.append("dangling    \"%s\"" % _clip(info["dangling"], opts["chars"]))
    out.append("")
    out.append("Last %d conversational record(s):" % len(rows))
    out.append("  (#N = 1-based JSONL line number; --record N|UUID prints that full raw record; "
               "--full untruncates)")
    for r in rows:
        tag = "%s%s" % (r["role"], " [API ERROR]" if r["error_turn"] else "")
        for k, p in enumerate(r["parts"]):
            out.append("  #%-5d %-22s %s" % (r["index"], tag if k == 0 else "", p))
    out.append("")
    if queued:
        out.append("Unanswered prompts (%d):" % len(queued))
        for q in queued:
            note = (" -- recorded ONLY as a queue-operation, never became a user turn"
                    if q["source"] == "queue-operation" else "")
            out.append("  · \"%s\"%s" % (_clip(q["text"], opts["chars"]), note))
    else:
        out.append("Unanswered prompts: none found in the transcript "
                   "(sidecar files and ~/.claude/history.jsonl may still hold some).")
    if unanswered:
        out.append("Unanswered tool_use (killed before its result): " + ", ".join(
            "%s %s" % (u["id"], u["tool"]) for u in unanswered))
    if reset is not None:
        label = "reset-boundary check" if reset["applies"] else (
            "reset-boundary check (only relevant if this was a quota/limit kill)")
        out.append("%s: %s" % (label, reset["text"]))
    if audit is not None:
        out.append("")
        out.append("── audit-loose-ends digest (%s) ──" % audit["status"])
        if audit["text"]:
            out.append(audit["text"])
    print("\n".join(out))
    return 0


def _banner_flag_dir():
    return os.path.join(os.environ.get("TMPDIR") or os.environ.get("XDG_RUNTIME_DIR")
                         or "/tmp", "claude-sessionstart-banners")


BANNER_WAIT_S = float(os.environ.get("RESUME_INTERRUPTED_BANNER_WAIT_S") or 0.75)
BANNER_POLL_S = float(os.environ.get("RESUME_INTERRUPTED_BANNER_POLL_S") or 0.05)


def _settings_path():
    return os.environ.get("CLAUDE_SETTINGS_FILE") or os.path.expanduser(
        "~/.claude/settings.json")


def _plugin_enabled(slug_prefix):
    """True if any `enabledPlugins` key like '<slug_prefix>@<marketplace>' is truthy.
    Never raises — a missing/malformed settings file just means 'not detected'."""
    try:
        import re
        with open(_settings_path()) as f:
            settings = json.load(f)
        enabled = settings.get("enabledPlugins") or {}
        pat = re.compile(r"^%s@" % re.escape(slug_prefix))
        return any(pat.match(k) and v for k, v in enabled.items())
    except Exception:
        return False


def _wait_for_no_hidden_changes(sid):
    """Presence-only poll for no-hidden-changes' done flag, bounded by BANNER_WAIT_S.
    Content is never parsed — a malformed/stale flag can't cause a false wait, only its
    mere existence matters. No-op if sid is empty or no-hidden-changes isn't enabled."""
    if not sid or not _plugin_enabled("no-hidden-changes"):
        return
    flag = os.path.join(_banner_flag_dir(), "%s.no-hidden-changes.done" % sid)
    deadline = time.monotonic() + BANNER_WAIT_S
    while time.monotonic() < deadline:
        if os.path.exists(flag):
            return
        time.sleep(BANNER_POLL_S)


def _signal_done(sid, printed):
    """Best-effort, session-scoped 'I'm done deciding' flag for any OTHER plugin's
    SessionStart hook to optionally poll on. Never raises; never blocks; sid-less
    sessions (unparseable stdin) get no flag, since nothing could key on them anyway."""
    if not sid:
        return
    try:
        d = _banner_flag_dir()
        os.makedirs(d, mode=0o700, exist_ok=True)
        path = os.path.join(d, "%s.resume-interrupted.done" % sid)
        tmp = path + ".tmp.%d" % os.getpid()
        with open(tmp, "w") as f:
            f.write("producer=resume-interrupted printed=%d\n" % (1 if printed else 0))
        os.replace(tmp, path)
    except Exception:
        pass


def _run_auto():
    sid = ""
    printed = False
    try:
        try:
            data = json.load(sys.stdin)
        except Exception:
            return
        tp = data.get("transcript_path") or ""
        sid = data.get("session_id") or ""
        _wait_for_no_hidden_changes(sid)
        if not tp:
            return
        proj = os.path.dirname(tp)
        if not os.path.isdir(proj):
            return
        path, info = _recommended(proj, sid)
        idle = _resumed_idle_sessions(proj, sid)
        # v0.10.4 side notes (Tasks 5-7): stalled-driver + hold/delta notes on every notice
        # path; the bounded cross-project gap line only when the project pass found nothing.
        extra_lines = []
        try:
            stalled = _stalled_driver_note(proj)
        except ValueError as e:
            _warn_once(_grace_warned, "resume-interrupted: %s" % e)
            stalled = None
        if stalled:
            extra_lines.append(stalled)
        extra_lines.extend(_hold_delta_notes(proj))
        if not path:
            fg = _foreign_gap_scan(proj)
            if fg:
                extra_lines.append("· Cross-project: %s (%s) is interrupted and unowned — "
                                   "resume it with: claude --resume %s"
                                   % (os.path.basename(fg[1]), _session_time_str(fg[0]),
                                      _sid_of(fg[0])))
        if not path:
            # Full resume offer is suppressed (newest substantive session is clean, or every
            # interrupted one was already picked up). Priority: the takeover-lineage notice
            # (spec §5.2), then stranded queued notes, then the resumed-but-idle heads-up.
            lin = _taken_over_session(proj, sid)
            if lin:
                succ_work = 0
                sp = _transcript_for_sid(lin[2], proj)
                if sp:
                    succ_work = classify(sp)["work_count"]
                _emit_lineage_taken_over(lin[0], lin[2], idle_notes=idle,
                                         reason=lin[1]["reason"], succ_work=succ_work,
                                         route=lin[3], n_later=lin[5],
                                         extra_lines=extra_lines)
                printed = True
                return
            groups = _orphaned_queued_notes(proj, sid)
            if groups:
                _emit_orphaned_queued_notes(groups, idle_notes=idle, extra_lines=extra_lines)
                printed = True
                return
            if idle:
                _emit_idle_side_notes(idle, extra_lines=extra_lines)
                printed = True
            return
        others = sum(1 for f in _prior_files(proj, sid)
                     if f != path and (lambda i: i["interrupted"] and not _headless(i))(classify(f))
                     and not picked_up_by(f, proj))
        _emit_auto(path, info, others, idle_notes=idle,
                   lineage=_lineage_of_successor(_sid_of(path)),
                   continuing=_continuing_label(path, proj),
                   takeover=_outcome_safe(path, proj),
                   extra_lines=extra_lines)
        printed = True
    finally:
        _signal_done(sid, printed)


def main():
    # The SessionStart hook invokes this with NO arguments and hook JSON on stdin,
    # so anything carrying arguments is the public `interrupted` CLI. An empty argv
    # always stays hook mode -- that is what keeps the hook contract intact.
    if len(sys.argv) > 1:
        return _cli(sys.argv)
    _run_auto()
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        # CLI mode: a real command must report a real failure, so nothing is
        # swallowed here. The catch below is for the HOOK path only, where an
        # unhandled traceback would land in the user's session start.
        try:
            sys.exit(main() or 0)
        except BrokenPipeError:
            # `interrupted | head` closes the pipe early. That is ordinary use of a
            # paginated command, not a failure. os._exit skips the interpreter's
            # exit-time flush, which would otherwise raise on the same dead pipe.
            os._exit(0)
        except KeyboardInterrupt:
            os._exit(130)
    else:
        try:
            main()
        except Exception:
            pass
