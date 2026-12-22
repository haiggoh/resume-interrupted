#!/usr/bin/env python3
"""Framework-free tests for the resume-interrupted detector (v0.2.13).

Covers classify() on the real transcript shapes, plus the two script modes: the auto
SessionStart banner and the --list browse. No third-party deps.

Usage: python3 tests/test_detect.py
"""
import io
import os, sys, json, tempfile, subprocess, importlib.util, time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "hooks", "detect-interrupted.py")
spec = importlib.util.spec_from_file_location("detect", SCRIPT)
assert spec is not None and spec.loader is not None
detect = importlib.util.module_from_spec(spec)
spec.loader.exec_module(detect)

passed = 0
failed = 0

# Task 10 (v0.9.0) isolation: the detector now reads the free-agents lineage journals and
# the picked-up marks state. Tests never touch the LIVE roots (plan Do-not 3): ALWAYS
# override both (setdefault would silently inherit a live value from the environment),
# restoring the originals at the end of this file.
_T_SAVE_FA = os.environ.pop("FA_TAKEOVER_DIR", None)
_T_SAVE_STATE = os.environ.pop("RESUME_INTERRUPTED_STATE_DIR", None)
# v0.10.4: the hook path's bounded foreign gap scan walks the projects root — pin it to an
# empty temp dir for the whole suite (hook tests must never classify the LIVE corpus),
# restored at the end alongside the other two.
_T_SAVE_PROOT = os.environ.pop("RESUME_INTERRUPTED_PROJECTS_ROOT", None)
os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = tempfile.mkdtemp()
_PIN_ROOT = os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"]  # hook subprocesses never scan the live corpus
# v0.10.4: pin the live-session registry to an empty dir from the start too (the v0.6
# section re-points it at REG); restored at the end alongside the others.
_T_SAVE_SESS = os.environ.pop("RESUME_INTERRUPTED_SESSIONS_DIR", None)
os.environ["RESUME_INTERRUPTED_SESSIONS_DIR"] = tempfile.mkdtemp()
os.environ["FA_TAKEOVER_DIR"] = tempfile.mkdtemp()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()


def check(cond, label):
    global passed, failed
    if cond:
        passed += 1; print("  PASS:", label)
    else:
        failed += 1; print("  FAIL:", label)


def U(t):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": t}]}}


def A(t):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": t}]}}


def LP(t):
    return {"type": "last-prompt", "lastPrompt": t}


def AERR(t):
    """Assistant record flagged as a real API error turn (client sets isApiErrorMessage)."""
    return {"type": "assistant", "isApiErrorMessage": True,
            "message": {"role": "assistant", "content": [{"type": "text", "text": t}]}}


def session(recs, mtime=None):
    d = tempfile.mkdtemp()
    p = os.path.join(d, "s.jsonl")
    with open(p, "w") as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")
    return p


BUDGET = "API Error: Request rejected (429) · Budget has been exceeded!"

print("== classify() shapes ==")
c = detect.classify(session([U("do it"), A("ok"), A(BUDGET), LP("do it")]))
check(c["interrupted"] and c["has_work"] and c["reason"] == "limit-kill", "(E) limit kill")
c = detect.classify(session([U("first"), A("done"), U("one more thing"), LP("one more thing")]))
check(c["interrupted"] and c["has_work"] and c["reason"] == "stalled", "(S) stalled, with work")
c = detect.classify(session([U("are we back?"), LP("are we back?")]))
check(c["interrupted"] and not c["has_work"], "bare probe -> interrupted but no work")
c = detect.classify(session([U("hi"), A("hi"), U("thanks"), A("np"), LP("thanks")]))
check((not c["interrupted"]) and c["has_work"], "clean session")
c = detect.classify(session([U("go"), A("working"), A("done"),
      {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "<local-command-stdout>x</local-command-stdout>"}]}}, LP("go")]))
check(not c["interrupted"], "command-stdout tail is not a dangling human prompt")

# Regression (reproduces the f100ee4c false positive): a healthy final turn that DISCUSSES
# the budget-error phrase mid-text must NOT be read as a limit kill. Before the anchored
# fix, `"Budget has been exceeded" in text` matched this and flagged a completed session.
DISCUSS = ("Here's how to tell them apart: a real budget kill ends with a terminal "
           "`Budget has been exceeded` turn that stops the session, whereas a transient "
           "429 recovers. The retry countdown alone proves nothing.")
c = detect.classify(session([U("explain the budget error"), A("sure"), A(DISCUSS), LP("explain the budget error")]))
check((not c["interrupted"]) and c["has_work"], "final turn that DISCUSSES an error phrase is not a kill")
# ...and the discussing turn still counts as substantive work (work-undercount fix).
c = detect.classify(session([U("explain"), A(DISCUSS), LP("explain")]))
check(c["has_work"], "a lone turn quoting an error phrase counts as real work")
# Structural marker: isApiErrorMessage alone marks an error death even if the text isn't
# anchored. The REASON is "api-error", not "limit-kill": an overload is not a quota refusal,
# and calling it one made the resumed session warn about a budget that was never involved.
c = detect.classify(session([U("go"), A("working"), AERR("Overloaded — gave up after 10 retries"), LP("go")]))
check(c["interrupted"] and c["reason"] == "api-error", "isApiErrorMessage flag alone marks an error death")
# apiErrorStatus alone (no isApiErrorMessage, no matching wording) also marks a kill —
# wording-agnostic structural detection, so error-message changes can't cause a false negative.
AS = {"type": "assistant", "apiErrorStatus": 429,
      "message": {"role": "assistant", "content": [{"type": "text", "text": "gateway said no"}]}}
c = detect.classify(session([U("go"), A("working"), AS, LP("go")]))
check(c["interrupted"] and c["reason"] == "limit-kill", "apiErrorStatus alone marks a kill (wording-agnostic)")

# Regression (2026-07-15 false positive): a plain "wrap" prompt gets answered, but the
# reply invokes a skill, which is delivered as a role=user turn with a "Base directory
# for this skill: ..." preamble. Claude Code's last-prompt marker isn't refreshed by that
# skill turn, so it still echoes the ORIGINAL "wrap" text after the reply completes.
# Before the fix, comparing that stale last-prompt against the skill-preamble "last human
# text" (which differs) falsely reported a fresh, unanswered dangler.
SKILL_BODY = "Base directory for this skill: /plugins/cache/some-skill\n\n# Some skill\nBody text..."
c = detect.classify(session([
    U("wrap"), LP("wrap"), U(SKILL_BODY), LP("wrap"), A("Wrap-up complete: did the thing."), LP("wrap"),
]))
check(not c["interrupted"], "stale last-prompt echo after an answered skill turn is not a fresh dangler")
# But a GENUINE stall must still be caught: the user re-invokes a skill and the session
# dies before any reply — even though last-prompt still echoes an older, already-answered
# prompt from earlier in the session (same staleness quirk, opposite outcome).
c = detect.classify(session([
    U("wrap"), A("done with wrap"), LP("do something else"),
    U(SKILL_BODY), LP("do something else"),
]))
check(c["interrupted"] and c["reason"] == "stalled", "genuine stall after a skill re-invocation is still caught")
# A transient error written mid-session that the session RECOVERED from (a normal turn
# follows) must NOT be read as a kill — only the LAST assistant turn decides (E).
c = detect.classify(session([U("go"), AERR("Overloaded"), A("recovered — here's the answer"), LP("go")]))
check((not c["interrupted"]) and c["has_work"], "recovered mid-session error is not a kill")

print("== Pass A (v0.2.16): continuation-stub masking fix + additive fields ==")
# The real bug: an early real human turn with NO genuine reply, masked by a later
# "Continue from where you left off." stub whose filler reply makes it look answered.
c = detect.classify(session([U("real early note"),
                             U("Continue from where you left off."),
                             A("No response requested.")]))
check(c["interrupted"] and c["reason"] == "stalled", "masked early turn is surfaced, not swallowed")
check(c["dangling"] == "real early note", "surfaces the EARLIEST unanswered real turn, not the stub")
check(c["is_downtime_note"] is True, "flags it a downtime note (a stub follows the real turn)")
check(c["has_work"] is False, "a stub's filler reply does not count as genuine work")
# Clean answered session: not a downtime note, reports its genuine work-turn count.
c = detect.classify(session([U("hi"), A("one"), U("more"), A("two"), LP("more")]))
check(c["is_downtime_note"] is False and c["work_count"] == 2, "clean session: not downtime, work_count=2")
# A real trailing dangling turn (NO stub after it) is a primary stall, not a downtime note.
c = detect.classify(session([U("first"), A("done"), U("dangling"), LP("dangling")]))
check(c["interrupted"] and c["reason"] == "stalled" and c["is_downtime_note"] is False,
      "trailing real dangling turn is a primary stall, not a downtime note")
check(c["work_count"] == 1, "work_count returned alongside has_work")


def run(argv, stdin=""):
    env = dict(os.environ)
    # v0.10.4: the hook path's bounded foreign gap scan must never classify the LIVE
    # corpus in tests — force the empty pin root into every hook subprocess
    env["RESUME_INTERRUPTED_PROJECTS_ROOT"] = _PIN_ROOT
    r = subprocess.run([sys.executable, SCRIPT] + argv, input=stdin,
                       capture_output=True, text=True, env=env)
    return r.stdout


def proj_with(files):
    """files: list of (name, recs, mtime_touch). Returns dir."""
    d = tempfile.mkdtemp()
    for name, recs, mt in files:
        p = os.path.join(d, name)
        with open(p, "w") as fh:
            for r in recs:
                fh.write(json.dumps(r) + "\n")
        if mt:
            os.utime(p, (mt, mt))
    return d


WORK = [U("build the thing"), A("starting"), A(BUDGET), LP("build the thing")]
PROBE = [U("are we back yet?"), LP("are we back yet?")]
CLEAN = [U("hi"), A("hi"), U("bye"), A("cya"), LP("bye")]

print("\n== auto mode: banner (systemMessage) + additionalContext on interruption ==")
d = proj_with([("work.jsonl", WORK, 1000), ("probe.jsonl", PROBE, 2000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
try:
    o = json.loads(out); ok = bool(o.get("systemMessage")) and "additionalContext" in o.get("hookSpecificOutput", {})
except Exception:
    ok = False
check(ok, "emits systemMessage banner + additionalContext")

print("== auto mode: silent when a clean substantive session is newer (moved on) ==")
d = proj_with([("work.jsonl", WORK, 1000), ("clean.jsonl", CLEAN, 3000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
check(out.strip() == "", "silent after a clean substantive session")

print("== feature 2: killed bare-probe offer session -> re-asks the original ==")
d = proj_with([("work.jsonl", WORK, 1000), ("killed-probe.jsonl", PROBE, 2000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
check(bool(out.strip()) and "build the thing" in out, "re-asks the original work session")

print("\n== v0.2.3: banner wording is reason-aware (E limit-kill vs S stalled) ==")
# (E) limit-kill: the prompt WAS answered and the session died mid-work afterward, so the
# banner must NOT claim the request "was never completed" — it must name the usage/API limit.
d = proj_with([("k.jsonl", WORK, 1000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
banner = json.loads(out).get("systemMessage", "")
check("never completed" not in banner and ("limit" in banner.lower() or "api" in banner.lower()),
      "(E) banner names a usage/API limit, not 'never completed'")
# (S) stalled: the request genuinely received no reply -> 'unanswered' is the accurate framing.
STALL = [U("first"), A("done"), U("one more thing"), LP("one more thing")]
d = proj_with([("s.jsonl", STALL, 1000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
banner = json.loads(out).get("systemMessage", "")
check("unanswered" in banner.lower(), "(S) banner says the request was left unanswered")

print("== v0.2.3: a long quote truncates on a word boundary with an ellipsis (no mid-word cut) ==")
import re
LONG = ("alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima "
        "mike november oscar papa quebec romeo sierra tango")
d = proj_with([("k.jsonl", [U(LONG), A("ok"), A(BUDGET), LP(LONG)], 1000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
banner = json.loads(out).get("systemMessage", "")
quoted = (re.search(r'"([^"]*)"', banner) or re.search(r'(alpha[^"]*)', banner))
quoted = quoted.group(1) if quoted else ""
check(quoted.endswith("…"), "long quote ends with an ellipsis")
body = quoted.rstrip("… ").rstrip()
check(bool(body) and LONG.startswith(body) and (len(body) == len(LONG) or LONG[len(body)] == " "),
      "quote cut on a word boundary (prefix ends exactly at a space)")
check(70 < len(body) <= 100, "quote cap raised to ~100 chars (v0.2.4), still ~one line")

print("== --list: shows probes too, marks the recommended substantive one ==")
d = proj_with([("work.jsonl", WORK, 1000), ("probe.jsonl", PROBE, 2000)])
out = run(["--list", "--dir", d])
check("RECOMMENDED" in out, "marks a recommendation")
check("are we back yet?" in out, "probe prompt shown (transparency)")
check("[probe]" in out and "[work" in out, "labels work vs probe")
check("wt" in out, "--list shows a work-turn count (Pass A item 3)")

print("== headless (sdk-cli) transcripts skipped by default (user decision 2026-11-29) ==")
def with_ep(recs, ep):
    r0 = dict(recs[0])
    r0["entrypoint"] = ep
    return [r0] + list(recs[1:])

CLIWORK = [U("cli work"), A("starting"), A(BUDGET), LP("cli work")]
SDKWORK = [U("sdk work"), A("starting"), A(BUDGET), LP("sdk work")]
OLDWORK = [U("old work"), A("starting"), A(BUDGET), LP("old work")]  # no entrypoint field
d = proj_with([("cli.jsonl", with_ep(CLIWORK, "cli"), 1000),
               ("sdk.jsonl", with_ep(SDKWORK, "sdk-cli"), 2000),
               ("old.jsonl", OLDWORK, 3000)])
out = run(["--list", "--dir", d])
check("cli work" in out and "old work" in out, "default list shows the cli and the no-entrypoint transcript")
check("sdk work" not in out, "default list skips the sdk-cli transcript")
out = run(["--list", "--dir", d, "--include-headless"])
check("sdk work" in out and "cli work" in out and "old work" in out, "--include-headless shows all three")
doc = json.loads(run(["--list", "--dir", d, "--json"]))
check(doc["total"] == 2, "--json default total is 2 (sdk-cli excluded)")
doc = json.loads(run(["--list", "--dir", d, "--json", "--include-headless"]))
check(doc["total"] == 3, "--json --include-headless total is 3")
d2 = proj_with([("sdk.jsonl", with_ep(SDKWORK, "sdk-cli"), 1000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d2, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
check(out.strip() == "", "SessionStart notice uses the default: headless-only project stays silent")
d3 = proj_with([("cli.jsonl", with_ep(CLIWORK, "cli"), 1000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d3, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
check("cli work" in out, "SessionStart notice still fires for an interactive (cli) session")
check("--include-headless" in run(["--help"]), "--help documents --include-headless")

print("== never blocks: garbage stdin exits cleanly, no output ==")
out = run([], stdin="not json")
check(out.strip() == "", "garbage stdin -> no output")

print("\n== v0.2.7: banner is a boxed WARNING (rules + caps header), multi-line ==")
d = proj_with([("k.jsonl", WORK, 1000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
banner = json.loads(out).get("systemMessage", "")
check("\n" in banner, "banner is multi-line (boxed)")
check("━" in banner, "banner has a horizontal rule")
check("INTERRUPTED SESSION" in banner, "banner has a caps header")
check("⚡" in banner, "banner keeps the ⚡ identity mark")
# reason-awareness + quoting preserved under the new layout
check("never completed" not in banner and ("limit" in banner.lower() or "api" in banner.lower()),
      "(E) boxed banner still names a usage/API limit")
check(bool(re.search(r'"[^"]+"', banner)), "boxed banner still quotes the dangling prompt")

print("\n== v0.2.7: queued_prompts harvests ALL unanswered notes (skips probe noise) ==")
Q = [U("build the thing"), A("starting"),
     U("also add logging"), U("are we back yet?"), U("and write the docs"), U("still there?"),
     LP("still there?")]
check(detect.queued_prompts(Q) == ["also add logging", "and write the docs"],
      "harvests both real queued notes in order, drops probes")
check(detect.queued_prompts([U("are we back?"), LP("are we back?")]) == [],
      "pure probe session -> no queued notes")
check(detect.queued_prompts([U("hi"), A("hi"), U("bye"), A("cya")]) == [],
      "clean answered session -> no queued notes")
QK = [U("build"), A("starting"), AERR(BUDGET), U("note one"), AERR(BUDGET), U("note two"), LP("note two")]
check(detect.queued_prompts(QK) == ["note one", "note two"],
      "harvests notes interleaved with limit-kill error turns")

print("== v0.2.7: --list surfaces every queued note for promotion ==")
d = proj_with([("multi.jsonl", Q, 1000)])
out = run(["--list", "--dir", d])
check("also add logging" in out and "and write the docs" in out, "--list shows all queued notes")

print("== v0.2.7: auto additionalContext carries the queued notes ==")
d = proj_with([("multi.jsonl", Q, 1000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
ctx = json.loads(out).get("hookSpecificOutput", {}).get("additionalContext", "")
check("also add logging" in ctx and "and write the docs" in ctx, "additionalContext lists queued notes for promotion")

print("== resume-interrupted-surface fix: visible banner shows queued-note CONTENT, not just a count ==")
d = proj_with([("multi.jsonl", Q, 1000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
banner = json.loads(out).get("systemMessage", "")
check("also add logging" in banner and "and write the docs" in banner,
      "banner surfaces the actual queued note text, matching _emit_orphaned_queued_notes' style")
check("ask me to surface them" not in banner,
      "banner no longer defers content behind a bare count + ask-to-surface prompt")

print("\n== v0.2.8: cross-plugin banner-order flag (optional, one-way signal) ==")
flag_root = tempfile.mkdtemp()
os.environ["TMPDIR"] = flag_root


def flag_path(sid):
    return os.path.join(flag_root, "claude-sessionstart-banners", "%s.resume-interrupted.done" % sid)


d = proj_with([("clean.jsonl", CLEAN, 1000)])
run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "sid-clean"}))
check(os.path.exists(flag_path("sid-clean")), "flag written even when there's nothing to print")
check("printed=0" in open(flag_path("sid-clean")).read(), "flag records printed=0 when banner was skipped")

d = proj_with([("work.jsonl", WORK, 1000)])
run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "sid-work"}))
check(os.path.exists(flag_path("sid-work")), "flag written when a banner is printed")
check("printed=1" in open(flag_path("sid-work")).read(), "flag records printed=1 when banner was printed")

run([], stdin="not json")
check(not os.path.exists(flag_path("")), "unparseable stdin writes no flag (no session id to key on)")

print("\n== v0.2.9: upstream wait on no-hidden-changes' flag (symmetric, one-way, bounded) ==")
settings_dir = tempfile.mkdtemp()
os.environ["CLAUDE_SETTINGS_FILE"] = os.path.join(settings_dir, "settings.json")
os.environ["RESUME_INTERRUPTED_BANNER_WAIT_S"] = "0.3"
os.environ["RESUME_INTERRUPTED_BANNER_POLL_S"] = "0.02"


def nhc_flag_path(sid):
    return os.path.join(flag_root, "claude-sessionstart-banners", "%s.no-hidden-changes.done" % sid)


def write_settings(enabled):
    with open(os.environ["CLAUDE_SETTINGS_FILE"], "w") as fh:
        json.dump({"enabledPlugins": {"no-hidden-changes@haiggoh": True} if enabled else {}}, fh)


write_settings(enabled=False)
check(not detect._plugin_enabled("no-hidden-changes"), "_plugin_enabled: false when not in enabledPlugins")
write_settings(enabled=True)
check(detect._plugin_enabled("no-hidden-changes"), "_plugin_enabled: true when '<slug>@marketplace' is truthy")
os.environ["CLAUDE_SETTINGS_FILE"] = os.path.join(settings_dir, "missing.json")
check(not detect._plugin_enabled("no-hidden-changes"), "_plugin_enabled: missing settings file fails closed, never raises")
os.environ["CLAUDE_SETTINGS_FILE"] = os.path.join(settings_dir, "settings.json")

write_settings(enabled=True)
sid = "sid-upstream-present"
os.makedirs(os.path.dirname(nhc_flag_path(sid)), exist_ok=True)
open(nhc_flag_path(sid), "w").write("producer=no-hidden-changes\n")
t0 = __import__("time").monotonic()
detect._wait_for_no_hidden_changes(sid)
check(__import__("time").monotonic() - t0 < 0.25, "flag already present -> returns near-instantly, no full wait")

write_settings(enabled=True)
sid = "sid-upstream-absent"
t0 = __import__("time").monotonic()
detect._wait_for_no_hidden_changes(sid)
elapsed = __import__("time").monotonic() - t0
check(0.25 <= elapsed < 1.0, "flag never appears -> waits out BANNER_WAIT_S then falls through (no hang)")

write_settings(enabled=False)
sid = "sid-upstream-disabled"
t0 = __import__("time").monotonic()
detect._wait_for_no_hidden_changes(sid)
check(__import__("time").monotonic() - t0 < 0.1, "no-hidden-changes not enabled -> no wait at all")

detect._wait_for_no_hidden_changes("")
check(True, "empty session id -> no-op, never raises")

print("\n== v0.2.13: orphaned queued notes from dead-end probes AFTER a clean session ==")
# Real-world shape (confirmed against this project's own transcripts): a clean substantive
# session happens, THEN the connection dies leaving no trace, and the user's retries land in
# a string of new, newer, has_work=False probe sessions -- one of which carries a real note
# ("heads up: I manually fixed a bug you created, already pushed") that never got a reply.
# mtimes are anchored to real "now" since the fix's recency window is wall-clock-relative.
NOW = time.time()
HOUR = 60 * 60
PROBE_WITH_NOTE = [U("heads up: I manually fixed a bug you created, already pushed"),
                   LP("heads up: I manually fixed a bug you created, already pushed")]
BARE_PROBE = [U("are we back yet?"), LP("are we back yet?")]
d = proj_with([
    ("clean.jsonl", CLEAN, NOW - 3 * HOUR),          # newest substantive session: clean
    ("probe1.jsonl", BARE_PROBE, NOW - 2 * HOUR),    # dead-end retry, no content
    ("probe2.jsonl", PROBE_WITH_NOTE, NOW - 1 * HOUR),  # dead-end retry, has a real note
])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
check(bool(out.strip()), "orphaned-note case (probes AFTER the clean top) is no longer fully silent")
o = json.loads(out) if out.strip() else {}
banner = o.get("systemMessage", "")
ctx = o.get("hookSpecificOutput", {}).get("additionalContext", "")
check("manually fixed a bug" in banner, "banner surfaces the note queued in a later dead-end probe")
check("manually fixed a bug" in ctx, "additionalContext carries the orphaned queued note")
check("QUEUED NOTES" in banner and "INTERRUPTED SESSION" not in banner,
      "uses the distinct queued-notes notice, NOT the full resume banner")

print("== v0.2.13: suppression preserved when nothing interesting is queued in later probes ==")
# Bare probes only after the clean top -> still fully silent (no regression, no nagging).
d = proj_with([("clean.jsonl", CLEAN, NOW - 2 * HOUR),
               ("probe1.jsonl", BARE_PROBE, NOW - 1 * HOUR)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
check(out.strip() == "", "bare probes after the clean top -> stays silent (suppression preserved)")
# Also: purely clean history stays silent.
d = proj_with([("c1.jsonl", CLEAN, NOW - 2 * HOUR), ("c2.jsonl", CLEAN, NOW - 1 * HOUR)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
check(out.strip() == "", "all-clean history -> stays silent")
# No probes at all after a clean top (nothing newer) -> stays silent.
d = proj_with([("clean.jsonl", CLEAN, NOW - 1 * HOUR)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
check(out.strip() == "", "clean top with nothing newer -> stays silent")

print("== v0.2.13: bounded recency window -- an ancient dead-end probe note is NOT resurrected ==")
# Same note, but the probe is far outside the window (anchored to now, not to the clean top).
DAY = 24 * HOUR
d = proj_with([("clean.jsonl", CLEAN, NOW - 40 * DAY),
               ("probe.jsonl", PROBE_WITH_NOTE, NOW - 39 * DAY)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
check(out.strip() == "", "probe note older than the recency window is not resurrected")

print("== v0.2.13: walk stops at the first has_work=True session in the newer range ==")
# The NEWEST substantive session (whatever it is) is what _recommended() actually keys on --
# so to test "the orphaned-notes walk stops at a has_work=True session encountered along the
# way", that has_work=True session must itself be the newest substantive one (i.e. the
# suppressing clean top), with a note-bearing probe BETWEEN it and an even-older interrupted
# has_work=True session. The walk (files[:top_idx]) never reaches past top_idx at all, so the
# older interrupted session's notes are correctly out of scope for this secondary path --
# this exercises that top_idx itself is found correctly even with a probe carrying a note
# sitting behind an older has_work=True session that could otherwise confuse a naive scan.
d = proj_with([
    ("older_work.jsonl", WORK, NOW - 4 * HOUR),           # has_work=True, interrupted (older)
    ("probe_before_top.jsonl", PROBE_WITH_NOTE, NOW - 3 * HOUR),  # note, but OLDER than the clean top
    ("clean_top.jsonl", CLEAN, NOW - 2 * HOUR),           # newest substantive session: clean
])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
check(out.strip() == "", "note in a probe OLDER than the clean top is out of scope (walk direction is newer-only)")

print("== v0.2.13: full resume banner still wins when newest substantive session is interrupted ==")
# If the newest substantive session is itself interrupted, the FULL banner fires (unchanged)
# and the orphaned-notes path is not consulted.
d = proj_with([("older.jsonl", CLEAN, NOW - 2 * HOUR), ("work.jsonl", WORK, NOW - 1 * HOUR)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
banner = json.loads(out).get("systemMessage", "") if out.strip() else ""
check("INTERRUPTED SESSION" in banner, "newest interrupted session -> full resume banner (orphaned path not used)")

print("\n== v0.3.0 (D11): a limit reset since the kill makes the old constraint stale ==")
import datetime as _dt
UTC = _dt.timezone.utc


def _at(y, mo, d, h, mi):
    return _dt.datetime(y, mo, d, h, mi, tzinfo=UTC)


# --- _parse_iso_utc: the transcript's own format, and a refusal to guess a zone -----------
check(detect._parse_iso_utc("2026-08-13T15:22:26.936Z") == _at(2026, 8, 13, 15, 22).replace(second=26, microsecond=936000),
      "parses the real transcript timestamp format (trailing Z)")
check(detect._parse_iso_utc("2026-08-13T15:22:26") is None,
      "a NAIVE timestamp is refused, not assumed to be UTC (would shift the day boundary)")
check(detect._parse_iso_utc("") is None and detect._parse_iso_utc(None) is None
      and detect._parse_iso_utc("garbage") is None, "empty/None/garbage -> None")

# --- _reset_period_start: the propagation minute is part of the boundary ------------------
check(detect._reset_period_start(_at(2026, 8, 14, 0, 5)) == _at(2026, 8, 13, 0, 10),
      "00:05 UTC still belongs to the PREVIOUS reset period (before the 00:10 boundary)")
check(detect._reset_period_start(_at(2026, 8, 14, 0, 15)) == _at(2026, 8, 14, 0, 10),
      "00:15 UTC belongs to the new reset period")

# --- limit_constraint_stale: period comparison, not calendar-date comparison --------------
KILLED = session([U("build it"), A("working"), A(BUDGET), LP("build it")])
# NOTE: session() does not apply its mtime argument, so stamp the file explicitly — the
# whole point of this path is that the kill time comes from the FILE when records carry none.
os.utime(KILLED, (1000, 1000))            # epoch 1000 = 1970

r = detect.limit_constraint_stale(KILLED, now=_at(2026, 8, 14, 9, 6))
check(r is not None and r["stale"] is True, "a kill many days ago -> stale (mtime fallback path)")
check(r is not None and r["source"] == "mtime",
      "no record timestamps -> source is reported as 'mtime', not blurred")

fresh_file = session([U("build it"), A("working"), A(BUDGET)])
now_ = _dt.datetime.now(UTC)
r2 = detect.limit_constraint_stale(fresh_file, now=now_)
check(r2 is not None and r2["stale"] is False,
      "a file written just now -> not stale (mtime fallback agrees with the event path)")

# The case a naive date comparison gets WRONG: different calendar days, same reset period.
TS_KILL = [dict(U("build it"), timestamp="2026-08-13T23:50:00.000Z"),
           dict(A("working"), timestamp="2026-08-13T23:51:00.000Z"),
           dict(AERR(BUDGET), timestamp="2026-08-13T23:52:00.000Z")]
p = session(TS_KILL)
r = detect.limit_constraint_stale(p, now=_at(2026, 8, 14, 0, 5))
check(r["source"] == "event", "record timestamps present -> source is 'event' (real event time)")
check(r["stale"] is False,
      "kill 23:50 + resume 00:05 next CALENDAR day = same reset period -> NOT stale")
r = detect.limit_constraint_stale(p, now=_at(2026, 8, 14, 0, 15))
check(r["stale"] is True and r["boundary"] == _at(2026, 8, 14, 0, 10),
      "same kill + resume 00:15 -> stale, and names the boundary that passed")
r = detect.limit_constraint_stale(p, now=_at(2026, 8, 13, 23, 59))
check(r["stale"] is False, "resume 7 minutes after the kill -> nothing has reset")
r = detect.limit_constraint_stale(p, now=_at(2026, 8, 17, 4, 0))
check(r["stale"] is True, "resume 3 days later -> stale")
check(detect.limit_constraint_stale("/nonexistent/nope.jsonl") is None,
      "unreadable kill time -> None (question not answerable), never a guess")

# --- end to end: the banner and the model-facing context ---------------------------------
print("== v0.3.0 (D11): banner + additionalContext state the verdict ==")
d = proj_with([("k.jsonl", WORK, 1000)])   # epoch 1000 = 1970 -> unambiguously stale
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
o = json.loads(out)
banner, ctx = o.get("systemMessage", ""), o.get("hookSpecificOutput", {}).get("additionalContext", "")
check("no longer current" in banner, "stale kill -> banner says the limit is no longer current")
check("NOT in force" in ctx and "do not warn" in ctx,
      "additionalContext tells the model not to carry or warn from the expired limit")
check("UTC" in ctx, "context names the times in UTC explicitly")

# Killed a minute ago, clamped into the current reset period: a bare now-60s straddles the
# boundary when the suite runs in the minute after it (00:10-00:11 UTC) and fails there.
_fresh_kill = max(time.time() - 60,
                  detect._reset_period_start(_dt.datetime.now(UTC)).timestamp() + 1)
d = proj_with([("k.jsonl", WORK, _fresh_kill)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
o = json.loads(out)
banner, ctx = o.get("systemMessage", ""), o.get("hookSpecificOutput", {}).get("additionalContext", "")
check("no longer current" not in banner, "fresh kill -> banner does NOT claim a reset happened")
check("may still be in force" in ctx, "fresh kill -> context says the limit MAY still apply")

# The scoping test: a stall carries no constraint, so it must get no such inference at all.
d = proj_with([("s.jsonl", STALL, 1000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
o = json.loads(out)
banner, ctx = o.get("systemMessage", ""), o.get("hookSpecificOutput", {}).get("additionalContext", "")
check("no longer current" not in banner and "reset" not in banner.lower(),
      "(S) stalled -> NO reset line in the banner (a stall carries no constraint)")
check("in force" not in ctx and "reset boundary" not in ctx,
      "(S) stalled -> NO limit-constraint language in additionalContext")

# No cap value is ever invented or implied.
d = proj_with([("k.jsonl", WORK, 1000)])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"), "session_id": "NEW", "source": "startup"}))
whole = out
check("$" not in whole, "never prints a currency amount (no cap value is known or invented)")

# Configurability of the boundary (a provider on a different schedule).
os.environ["RESUME_INTERRUPTED_RESET_UTC_HOUR"] = "8"
os.environ["RESUME_INTERRUPTED_RESET_PROPAGATION_MIN"] = "0"
spec2 = importlib.util.spec_from_file_location("detect_cfg", SCRIPT)
assert spec2 is not None and spec2.loader is not None
detect_cfg = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(detect_cfg)
check(detect_cfg.RESET_UTC_HOUR == 8 and detect_cfg.RESET_PROPAGATION_MIN == 0,
      "reset boundary is configurable via env")
check(detect_cfg._reset_period_start(_at(2026, 8, 14, 7, 59)) == _at(2026, 8, 13, 8, 0),
      "with an 08:00 boundary, 07:59 belongs to the previous period")
r = detect_cfg.limit_constraint_stale(p, now=_at(2026, 8, 14, 7, 0))
check(r["stale"] is False,
      "08:00-boundary provider: a 23:52 kill is NOT stale at 07:00 the next calendar day")
del os.environ["RESUME_INTERRUPTED_RESET_UTC_HOUR"]
del os.environ["RESUME_INTERRUPTED_RESET_PROPAGATION_MIN"]

# ---------------------------------------------------------------------------
# v0.4.0 -- the public `interrupted` CLI (bin/interrupted + the argument surface)
#
# Two contracts are load-bearing here and each has its own test below:
#   * argv EMPTY stays SessionStart-hook mode (the hook passes no arguments);
#   * `--list` keeps working exactly as before.
# ---------------------------------------------------------------------------
print("\n== v0.4.0: bin/interrupted launcher ==")

LAUNCHER = os.path.join(HERE, "..", "bin", "interrupted")


def runx(argv, cmd=None, cwd=None, stdin=""):
    """Like run(), but keeps stderr and the exit code -- a CLI has both."""
    r = subprocess.run((cmd or [sys.executable, SCRIPT]) + argv, input=stdin,
                       capture_output=True, text=True, cwd=cwd)
    return r.stdout, r.stderr, r.returncode


def launch(argv, cwd=None, link=None):
    return runx(argv, cmd=[link or LAUNCHER], cwd=cwd)


check(os.path.exists(LAUNCHER), "bin/interrupted exists")
check(os.access(LAUNCHER, os.X_OK), "bin/interrupted is executable")
mode = subprocess.run(["git", "ls-files", "-s", "bin/interrupted"],
                      cwd=os.path.join(HERE, ".."), capture_output=True, text=True).stdout
check(mode.startswith("100755"), "bin/interrupted is mode 100755 in git, not just on disk")

d = proj_with([("work.jsonl", WORK, 1000), ("probe.jsonl", PROBE, 2000)])

# The launcher supplies --list when given no arguments, because the Python file
# defaults to hook mode and would otherwise sit waiting on stdin.
bare, _, rc_bare = launch(["--dir", d])
listed, _, rc_list = launch(["list", "--dir", d])
explicit, _, rc_expl = launch(["--list", "--dir", d])
check(rc_bare == 0 and "RECOMMENDED" in bare, "no-argument launcher lists (browse is the CLI default)")
check(bare == listed, "bare invocation == explicit `list` subcommand")
check(bare == explicit, "`--list` is a faithful compatibility alias for `list`")

# Symlink resolution: the launcher derives the plugin root from its own real path,
# so every indirection a user or an installer might introduce must still work.
tmp = tempfile.mkdtemp()
absl = os.path.join(tmp, "abs-interrupted")
os.symlink(os.path.abspath(LAUNCHER), absl)
chain = os.path.join(tmp, "chain-interrupted")
os.symlink(absl, chain)                                  # link -> link -> real file
spacedir = os.path.join(tmp, "dir with spaces")
os.mkdir(spacedir)
spaced = os.path.join(spacedir, "interrupted")
os.symlink(os.path.abspath(LAUNCHER), spaced)
reldir = os.path.join(tmp, "rel")
os.mkdir(reldir)
rel = os.path.join(reldir, "rel-interrupted")
os.symlink(os.path.join("..", "abs-interrupted"), rel)   # RELATIVE link into the chain

for label, link in (("absolute symlink", absl), ("two-deep link chain", chain),
                    ("relative symlink into that chain", rel),
                    ("path containing spaces", spaced)):
    out, err, rc = launch(["--dir", d], link=link)
    check(rc == 0 and out == bare, "resolves through a %s" % label)

# cwd must not matter once --dir/--project is explicit.
out_home, _, _ = launch(["--dir", d], cwd=os.path.expanduser("~"))
out_other, _, _ = launch(["--dir", d], cwd=tmp)
check(out_home == bare and out_other == bare,
      "same output from $HOME and from an unrelated directory (--dir wins over cwd)")

# A launcher whose Python file is missing must fail loudly, not silently print nothing.
broken_root = tempfile.mkdtemp()
os.mkdir(os.path.join(broken_root, "bin"))
broken = os.path.join(broken_root, "bin", "interrupted")
with open(LAUNCHER) as fh:
    open(broken, "w").write(fh.read())
os.chmod(broken, 0o755)
out, err, rc = launch(["--dir", d], link=broken)
check(rc != 0, "a launcher with no hooks/detect-interrupted.py exits non-zero")

print("== v0.4.0: hook mode is still what happens with NO arguments ==")
out, err, rc = runx([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"),
                                          "session_id": "NEW", "source": "startup"}))
check(rc == 0 and out.strip().startswith("{"),
      "empty argv + hook JSON on stdin still emits the SessionStart JSON, not CLI text")
check("systemMessage" in json.loads(out), "hook JSON still carries systemMessage")
out, _, rc = runx([], stdin="not json")
check(rc == 0 and out.strip() == "", "garbage stdin still exits 0 with no output (never blocks)")

print("== v0.4.0: --project encodes the path so the user never hand-builds one ==")
check(detect._encode_project_path("/Users/me/Work.dir") == "-Users-me-Work-dir",
      "path encoding replaces both separators and dots")
check(detect._encode_project_path("~") == detect._encode_project_path(os.path.expanduser("~")),
      "--project expands ~ before encoding")
check(detect._resolve_project_dir({"dir": "/enc/dir", "project": "/Users/me"}) == "/enc/dir",
      "--dir wins over --project (it is already encoded)")
check(detect._resolve_project_dir({"project": "/Users/me"}).endswith("-Users-me"),
      "--project is encoded and joined onto the projects root")
out, _, rc = launch(["list", "--project", "/definitely/no/such/place"])
check(rc == 0 and "No project transcript directory found" in out,
      "an unknown --project says so plainly and still exits 0")

print("== v0.4.0: recommended subcommand ==")
out, _, rc = launch(["recommended", "--dir", d])
check(rc == 0 and "RECOMMENDED" in out and out.count("\n") <= 2,
      "`recommended` prints just the one session")
check("are we back yet?" not in out, "`recommended` omits probes")
probes_only = proj_with([("p1.jsonl", PROBE, 1000), ("p2.jsonl", PROBE, 2000)])
out, _, rc = launch(["recommended", "--dir", probes_only])
check(rc == 0 and "No interrupted session with substantive work" in out,
      "`recommended` with only probes says so instead of guessing")

print("== v0.4.0: pagination is bounded by BOTH items and characters ==")
many = proj_with([("s%02d.jsonl" % i, WORK, 1000 + i) for i in range(12)])
full, _, _ = launch(["list", "--dir", many])
check(full.count("wt  ") == 12, "all 12 sessions on one page by default")
check("Showing" not in full, "no pagination footer when everything fits")
p1, _, _ = launch(["list", "--dir", many, "--limit", "5"])
check(p1.count("wt  ") == 5, "--limit 5 shows 5")
check("Showing 1-5 of 12." in p1, "footer states the window and the total")
check("--page 2" in p1, "footer gives the exact next-page command")
seen = 0
page = 1
while True:
    out, _, _ = launch(["list", "--dir", many, "--limit", "5", "--page", str(page)])
    if "past the end" in out:
        break
    seen += out.count("wt  ")
    if "Next: " not in out:
        break
    page += 1
check(seen == 12, "walking every page yields all 12 sessions -- none silently dropped")
out, _, _ = launch(["list", "--dir", many, "--limit", "5", "--page", "9"])
check("past the end" in out and "12 session" in out,
      "a page past the end says so and names the total")

# The character budget is the shell-mode ceiling, so it must bound the WHOLE output.
for mc in (400, 900, 2000):
    seen, page, over = 0, 1, False
    while True:
        out, _, _ = launch(["list", "--dir", many, "--max-chars", str(mc), "--page", str(page)])
        if "past the end" in out:
            break
        # Below the irreducible floor (header + trailer + one whole session) the
        # budget cannot be honoured; the CLI must then SAY so rather than overshoot
        # quietly, so an overshoot only counts as a failure if it went unannounced.
        if len(out) > mc and "is smaller than one session" not in out:
            over = True
        seen += out.count("wt  ")
        if "Next: " not in out:
            break
        page += 1
    check(not over, "--max-chars %d: no page overshoots the budget unannounced" % mc)
    check(seen == 12, "--max-chars %d: still reaches all 12 sessions" % mc)
out, _, _ = launch(["list", "--dir", many, "--max-chars", "1", "--page", "1"])
check(out.count("wt  ") == 1,
      "an absurdly small budget still emits one whole session, never zero (no unreachable item)")
check("is smaller than one session" in out,
      "and it says the budget could not be honoured instead of overshooting silently")
out, _, _ = launch(["list", "--dir", many, "--all"])
check(out == full, "--all removes both limits")

print("== v0.4.0: pagination cannot move the recommendation ==")
mixed = proj_with([("probe%02d.jsonl" % i, PROBE, 1000 + i) for i in range(6)]
                  + [("work.jsonl", WORK, 500)])
p1, _, _ = launch(["list", "--dir", mixed, "--limit", "2", "--page", "1"])
last, _, _ = launch(["list", "--dir", mixed, "--limit", "2", "--page", "4"])
check("RECOMMENDED" not in p1,
      "the recommendation is NOT forced onto page 1 (it is the oldest row here)")
check("RECOMMENDED" in last,
      "the recommendation stays on the page its session actually falls on")
allpages = "".join(launch(["list", "--dir", mixed, "--limit", "2", "--page", str(i)])[0]
                   for i in range(1, 5))
check(allpages.count("RECOMMENDED") == 1,
      "exactly one recommendation across all pages (computed on the full set)")

print("== v0.4.0: --json is the complete contract, never paginated ==")
out, _, rc = launch(["--dir", many, "--json"])
doc = json.loads(out)
check(rc == 0 and doc["total"] == 12 and len(doc["items"]) == 12, "--json returns every item")
out2, _, _ = launch(["list", "--dir", many, "--json", "--limit", "2"])
check(len(json.loads(out2)["items"]) == 12, "--json ignores --limit (pagination is not silent)")
row = doc["items"][0]
for k in ("path", "session_id", "time", "kind", "work_count", "reason",
          "is_downtime_note", "dangling", "queued", "recommended"):
    check(k in row, "--json row has %s" % k)
check(sum(1 for i in doc["items"] if i["recommended"]) == 1, "--json marks exactly one recommended")
out, _, _ = launch(["recommended", "--dir", probes_only, "--json"])
check(json.loads(out)["recommended"] is None,
      "`recommended --json` returns null rather than omitting the key")
out, _, _ = launch(["list", "--project", "/definitely/no/such/place", "--json"])
check(json.loads(out)["total"] == 0, "--json on a missing project is still valid JSON")

print("== v0.4.0: bad arguments fail loudly and safely ==")
for argv, why in ((["--bogus"], "unknown flag"),
                  (["list", "--page", "0"], "--page below 1"),
                  (["list", "--limit", "abc"], "non-numeric --limit"),
                  (["list", "--project"], "option with no value")):
    out, err, rc = launch(argv)
    check(rc == 2 and err.strip() != "" and out == "",
          "%s -> exit 2, message on stderr, nothing on stdout" % why)
out, err, rc = launch(["--help"])
check(rc == 0 and "Usage:" in out and "--project" in out, "--help documents the surface")
check("Read-only" in out, "--help states the read-only guarantee")

print("== v0.4.0: read-only, and pipe-safe ==")
before = sorted((f, os.path.getmtime(os.path.join(many, f))) for f in os.listdir(many))
launch(["list", "--dir", many])
launch(["--dir", many, "--json"])
after = sorted((f, os.path.getmtime(os.path.join(many, f))) for f in os.listdir(many))
check(before == after, "listing mutates no transcript (names and mtimes unchanged)")
r = subprocess.run("%s --dir %s --json | head -c 40" % (LAUNCHER, many),
                   shell=True, capture_output=True, text=True)
check(r.returncode == 0 and "BrokenPipeError" not in r.stderr and "Traceback" not in r.stderr,
      "`interrupted --json | head` closes the pipe without a traceback")




print("\n== v0.4.1: reason distinguishes a quota kill from a connection drop ==")
# Regression: classify() used to return "limit-kill" for EVERY api-error death, so a wifi/DNS
# drop told the next session a usage limit had been hit — feeding the exact budget misread the
# resume notice is supposed to prevent. Wordings below are the literal strings measured in this
# project's own transcripts (118 quota kills, all apiErrorStatus=429; every transport death
# carrying no status at all), so these are ground truth rather than invented signatures.
def AS_(t, status=None):
    """Assistant error record with an optional apiErrorStatus, as the client writes it."""
    r = {"type": "assistant", "isApiErrorMessage": True,
         "message": {"role": "assistant", "content": [{"type": "text", "text": t}]}}
    if status is not None:
        r["apiErrorStatus"] = status
    return r

DROP = "API Error: Unable to connect to API (ENOTFOUND)"
DNS = "API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)"
REFUSED = "API Error: Connection refused — a firewall or proxy may be blocking it"
RESET = "API Error: Unable to connect to API (ECONNRESET)"
STALL = "API Error: Response stalled mid-stream. The response above may be incomplete."
BUSY = "API Error: 503 Server is busy (max concurrent requests reached). Retrying…"
KILL429 = "API Error: Request rejected (429) · Budget has been exceeded! Key=Joyia"

for label, rec in (("ENOTFOUND", AS_(DROP)), ("DNS wording", AS_(DNS)),
                   ("connection refused", AS_(REFUSED)), ("ECONNRESET", AS_(RESET)),
                   ("stalled stream", AS_(STALL))):
    c = detect.classify(session([U("go"), A("working"), rec, LP("go")]))
    check(c["interrupted"] and c["reason"] == "connection-drop",
          "%s is a connection-drop, NOT a limit-kill" % label)

c = detect.classify(session([U("go"), A("working"), AS_(KILL429, 429), LP("go")]))
check(c["interrupted"] and c["reason"] == "limit-kill", "a real 429 budget refusal is a limit-kill")
c = detect.classify(session([U("go"), A("working"), AS_(BUSY, 503), LP("go")]))
check(c["interrupted"] and c["reason"] == "api-error", "a 503 busy-server refusal is an api-error")
# Status wins over wording: a 429 is a quota refusal even if the text mentions the network.
c = detect.classify(session([U("go"), A("working"), AS_("rate limited on the network edge", 429), LP("go")]))
check(c["reason"] == "limit-kill", "apiErrorStatus=429 outranks transport wording")
# Legacy transcripts predate the status field; a budget kill there must still be a limit-kill.
c = detect.classify(session([U("go"), A("working"), A(BUDGET), LP("go")]))
check(c["reason"] == "limit-kill", "legacy budget kill with NO status is still a limit-kill")

print("\n== v0.4.1: the reset inference stays scoped to a real quota kill ==")
# limit_constraint_stale answers "has a reset boundary passed" and is meaningful ONLY for a
# quota kill. A connection drop used no quota, so the banner must not claim a limit reset.
old = time.time() - 3 * 86400
def _aged(recs):
    p = session(recs); os.utime(p, (old, old)); return p

def _banner(recs):
    """Everything _emit_auto emits, as one string. It PRINTS the hook JSON rather than
    returning it, so a returned value is None and every `not in` assertion against it would
    pass vacuously — capture stdout instead."""
    p = _aged(recs)
    buf = io.StringIO()
    real = sys.stdout
    sys.stdout = buf
    try:
        detect._emit_auto(p, detect.classify(p), 0)
    finally:
        sys.stdout = real
    return buf.getvalue()

blob = _banner([U("do the thing"), A("started"), AS_(DROP), LP("do the thing")])
check(blob.strip() != "" and "null" not in blob[:6], "the banner capture actually captured output")
check("lost its connection" in blob, "connection-drop banner names the connection, not a limit")
check("limit reset has passed" not in blob, "connection-drop banner claims NO limit reset")
check("usage/limit error" not in blob, "connection-drop context does not assert a usage limit")
check("a lost connection to the API" in blob, "connection-drop context names the real cause")

blob429 = _banner([U("do the thing"), A("started"), AS_(KILL429, 429), LP("do the thing")])
check("usage/API limit" in blob429, "limit-kill banner still names the limit")
check("limit reset has passed" in blob429, "limit-kill 3 days old still reports the passed reset")


print("\n== v0.6.0 (batch F): liveness — a LIVE session is never a resume candidate ==")
# The registry records live sessions as <pid>.json with sessionId + startedAt (epoch ms).
# A session is LIVE only on positive evidence: a registry entry whose pid is alive AND whose
# start time matches (a recycled pid is a different process wearing the same number).
REG = tempfile.mkdtemp()
os.environ["RESUME_INTERRUPTED_SESSIONS_DIR"] = REG
MY_PID = os.getpid()


def _ps_visible_start_ms(pid):
    """This process's start as `ps -o etime=` shows it (epoch ms). The hook accepts a live
    registry entry only when startedAt is within START_MATCH_TOLERANCE_MS (120 s) of that,
    so a fixture registered with a wall-clock 'now' drifts out of tolerance on a slow run
    (measured 2026-12-17: 449 passed / 5 failed in 305 s at load 24-43)."""
    try:
        out = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        days, rest = 0, out
        if "-" in out:
            d_, rest = out.split("-", 1)
            days = int(d_)
        parts = [int(x) for x in rest.split(":")]
        while len(parts) < 3:
            parts.insert(0, 0)
        return (time.time() - (days * 86400 + parts[-3] * 3600 + parts[-2] * 60 + parts[-1])) * 1000
    except Exception:
        return time.time() * 1000


NOW_MS = _ps_visible_start_ms(MY_PID)   # every MY_PID live fixture below uses this


def reg_entry(name, rec):
    with open(os.path.join(REG, name), "w") as fh:
        json.dump(rec, fh)


def clear_reg():
    for f in os.listdir(REG):
        os.unlink(os.path.join(REG, f))


reg_entry("me.json", {"pid": MY_PID, "sessionId": "sid-live", "startedAt": NOW_MS})
check(detect.session_live("sid-live", REG) is True, "live: registry entry, pid alive, start matches")

# Without the registry_dir argument the env override is honoured.
check(detect.session_live("sid-live") is True, "env RESUME_INTERRUPTED_SESSIONS_DIR is honoured")
check(detect.session_live("sid-unknown") is False, "no matching entry -> not live (never by default)")
check(detect.session_live("") is False, "empty session id -> not live, never raises")

reg_entry("dead.json", {"pid": 999999, "sessionId": "sid-dead", "startedAt": NOW_MS})
check(detect.session_live("sid-dead", REG) is False, "dead pid -> not live (no os.kill match)")

reg_entry("recycled.json", {"pid": MY_PID, "sessionId": "sid-recycled", "startedAt": NOW_MS - 3 * 3600 * 1000})
check(detect.session_live("sid-recycled", REG) is False,
      "pid-reuse guard: alive pid whose start time does NOT match the record -> not live")

reg_entry("nostart.json", {"pid": MY_PID, "sessionId": "sid-nostart"})
check(detect.session_live("sid-nostart", REG) is True,
      "no startedAt recorded -> fails open (alive pid is enough; never read a live session as dead)")

reg_entry("corrupt.json", None)  # unparseable
with open(os.path.join(REG, "corrupt.json"), "w") as fh:
    fh.write("{not json")
check(detect.session_live("sid-live", REG) is True, "corrupt registry entry is skipped, others still consulted")
clear_reg()
check(detect.session_live("sid-live", REG) is False, "empty registry -> not live")

print("== v0.6.0: the env override fails loudly when set but unusable ==")
code = ("import importlib.util,os,sys;spec=importlib.util.spec_from_file_location("
        "'d',%r);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);" % SCRIPT) + \
       "os.environ['RESUME_INTERRUPTED_SESSIONS_DIR']='/definitely/no/such/dir';print(m.session_live('x'))"
r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
check("RESUME_INTERRUPTED_SESSIONS_DIR" in r.stderr and "no such" in r.stderr.lower() or "not a directory" in r.stderr,
      "an override that is set but invalid names itself on stderr (never a silent fallthrough)")
check(r.stdout.strip() == "False", "and liveness answers False on no positive evidence, not by reading the default")
os.environ["RESUME_INTERRUPTED_SESSIONS_DIR"] = REG

print("== v0.6.0: live sessions are excluded from the listing and the recommendation ==")
# An AMBIGUOUS tail (stall, no terminal error turn) + a live registry pid -> excluded.
# (A terminal API-error kill + live pid is NOT excluded — that precedence is the v0.8.4
# change and is pinned in the v0.8.4 section below; WORK ends in an error turn, so it is
# a kill fixture and no longer belongs here.)
LIVE_WORK = [U("build the thing"), A("starting"), U("one more step?"), LP("one more step?")]
d = proj_with([("work.jsonl", LIVE_WORK, NOW - 3 * HOUR)])
reg_entry("other.json", {"pid": MY_PID, "sessionId": "work", "startedAt": NOW_MS})
out, err, rc = launch(["list", "--dir", d])
check("stalled" not in out, "a LIVE work session (ambiguous tail) is not listed as interrupted")
out, _, _ = launch(["recommended", "--dir", d])
check("No interrupted session" in out, "a LIVE session is not recommended for resume")
# Same transcript, dead pid -> listed again (the registry decides, nothing else changed).
clear_reg()
reg_entry("dead.json", {"pid": 999999, "sessionId": "work", "startedAt": NOW_MS})
out, _, _ = launch(["list", "--dir", d])
check("RECOMMENDED" in out, "the same session with a dead pid is listed again")

print("== v0.6.0: registry absent -> a freshly written session says 'may still be running' ==")
# The registry "cannot answer" is simulated with an override to a nonexistent dir (the same
# code branch as an absent default registry) — the real default exists on this machine.
os.environ["RESUME_INTERRUPTED_SESSIONS_DIR"] = "/definitely/no/such/dir"
d = proj_with([("fresh.jsonl", WORK, time.time() - 30)])
out, err, rc = launch(["list", "--dir", d])
check("may still be running" in out, "fresh write + no registry -> 'may still be running', never a confident stalled verdict")
out, _, _ = launch(["recommended", "--dir", d])
check("No interrupted session" in out, "a may-still-be-running session is not recommended either")
d = proj_with([("old.jsonl", WORK, time.time() - 2 * HOUR)])
out, _, _ = launch(["list", "--dir", d])
check("may still be running" not in out, "an old write with no registry gets no such hedge")

print("== v0.6.0 (batch F): the mid-tool kill shape — (M) ==")
TOOL = {"type": "assistant", "message": {"role": "assistant", "content": [
    {"type": "text", "text": "running it"},
    {"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": "ls"}}]}}
TOOL_RESULT = {"type": "user", "message": {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "tu1", "content": "out"}]}}
c = detect.classify(session([U("go"), A("working"), TOOL]))
check(c["interrupted"] and c["reason"] == "mid-tool",
      "(M) a persisted tool_use with no tool_result after it = killed mid-tool (neither E nor S)")
c = detect.classify(session([U("go"), A("working"), TOOL, TOOL_RESULT]))
check(not c["interrupted"], "the result arriving completes the turn -> not mid-tool")
c = detect.classify(session([U("go"), A("working"), TOOL, TOOL_RESULT,
                             {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "next"}]}}]))
check(c["interrupted"] and c["reason"] == "stalled", "a real prompt after a completed tool call is a stall, not mid-tool")
# (E) outranks (M): an error turn is the stronger, constraint-carrying verdict.
c = detect.classify(session([U("go"), A("working"), TOOL, AERR(BUDGET)]))
check(c["reason"] == "limit-kill", "(E) an error turn after the tool_use still wins over mid-tool")
# A text-only session is unaffected.
c = detect.classify(session([U("go"), A("done"), LP("go")]))
check(not c["interrupted"], "text-only clean session is not mid-tool")
# The banner names the shape and carries no limit constraint.
p = _aged([U("do the thing"), A("started"), TOOL])
blob = _banner([U("do the thing"), A("started"), TOOL])
check("tool call" in blob and "never returned its result" in blob,
      "mid-tool banner names the shape (killed between the call and its result)")
check("limit" not in blob.lower(), "mid-tool carries no limit constraint (no reset language)")

print("== v0.8.0: the between-turns death shape — (T) ==")
# Measured 2026-10-29 (cc-setup-54): the final human turn was fully answered, the session
# issued the NEXT api-request, and died before any reply arrived — tail is
# tool_result -> attachment -> api-request-blob -> api-request. Every existing shape checks a
# record against its completion (error turn / tool_use / unanswered prompt); this death lands
# in the gap BETWEEN turns, so 0.7.0 read the transcript as "not interrupted" and a
# half-finished request sat unnoticed for ~22 hours.
APIREQ = {"type": "api-request", "timestamp": "2026-10-29T17:12:13.396Z"}
APIREQ_BLOB = {"type": "api-request-blob"}
ATTACH = {"type": "attachment"}
BT = [U("make a waypoint and a report"), A("Two things to build: the waypoint and the report."),
      TOOL, TOOL_RESULT, ATTACH, APIREQ_BLOB, APIREQ]
c = detect.classify(session(BT))
check(c["interrupted"] and c["reason"] == "between-turns",
      "(T) trailing api-request after an answered turn = killed between turns")
c = detect.classify(session(BT + [A("done — both halves")]))
check(not c["interrupted"], "(T) a reply after the in-flight request means it completed — healthy")
# (E) outranks (T), same as it outranks (M): an error turn is the stronger, constraint-carrying verdict.
c = detect.classify(session([U("go"), A("working"), APIREQ, AERR(BUDGET)]))
check(c["reason"] == "limit-kill", "(E) an error turn after the api-request still wins over between-turns")
# An UNANSWERED prompt followed by its own in-flight request is a stall — the request is just
# the mechanism of the stall, and the dangling-prompt verdict is the useful one.
c = detect.classify(session([U("go"), A("working"), TOOL, TOOL_RESULT, U("next"), APIREQ]))
check(c["reason"] == "stalled", "an unanswered prompt followed by its in-flight request is a stall, not between-turns")
# The tail walk skips attachment records, and must not fire on one alone.
c = detect.classify(session([U("go"), A("done"), LP("go"), ATTACH]))
check(not c["interrupted"], "a trailing attachment record alone is not a death")

print("== v0.6.0: the harvest also reads queue-operation records (prompts that never became turns) ==")
# Real shape (session 52a9a5bf, 2026-10-25 15:11 UTC): a user message typed mid-turn was
# absorbed into the running context and recorded ONLY as a queue-operation record — never a
# user turn — so a harvest that reads user roles alone loses it entirely.
QOP = {"type": "queue-operation", "operation": "remove", "reason": "absorbed_mid_turn",
       "content": "Heads-up: the plan changed under you. Re-read the C0 amendment block before batch C."}
Q = [U("build the thing"), A("starting"), QOP, LP("build the thing")]
harvested = detect.queued_prompts(Q)
check(any("C0 amendment" in h for h in harvested),
      "a queue-operation record's content is harvested (it never became a user turn)")
# Dedup: a queued message that ALSO arrived as a user turn must not be surfaced twice.
QD = [U("build the thing"), A("starting"), QOP,
      {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "Heads-up: the plan changed under you. Re-read the C0 amendment block before batch C."}]}},
      LP("build the thing")]
check(detect.queued_prompts(QD).count("Heads-up: the plan changed under you. Re-read the C0 amendment block before batch C.") == 1,
      "a queue record whose text also exists as a user turn is not duplicated")
check(detect.queued_prompts([U("hi"), A("hi"), U("bye"), A("cya")]) == [],
      "clean session: queue-record harvest adds nothing")

print("== v0.6.0: mutation — each new mechanism is what fires ==")
reg_entry("other.json", {"pid": MY_PID, "sessionId": "work", "startedAt": NOW_MS})
d = proj_with([("work.jsonl", WORK, NOW - 3 * HOUR)])
real_live = detect.session_live
try:
    # __dict__ assignment: pyright rejects direct attribute assignment on a ModuleType
    # and ruff B010 rejects setattr with a constant name — __dict__ satisfies both.
    detect.__dict__["session_live"] = lambda sid, rd=None: False
    out, _, _ = launch(["list", "--dir", d])
finally:
    detect.__dict__["session_live"] = real_live
check("RECOMMENDED" in out, "mutation: without the liveness check the live session IS listed (mechanism proven)")
real_um = detect._unmatched_tool_use
try:
    detect.__dict__["_unmatched_tool_use"] = lambda recs: False
    c = detect.classify(session([U("go"), A("working"), TOOL]))
finally:
    detect.__dict__["_unmatched_tool_use"] = real_um
check(not c["interrupted"] and c["reason"] != "mid-tool",
      "mutation: without the mid-tool check the shape reads as clean (mechanism proven)")
os.environ["RESUME_INTERRUPTED_SESSIONS_DIR"] = REG

print("== v0.7.0: `interrupted tail` -- the read-only transcript tail parser ==")
TOOL_BAD = {"type": "user", "message": {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "tu1", "is_error": True, "content": "boom: exit 2"}]}}
TAIL_RECS = [U("build the thing"), A("starting on it"), TOOL, TOOL_RESULT, A("step one done"),
             QOP, U("and also check the docs"), LP("and also check the docs")]
tp = session(TAIL_RECS)
before = open(tp, "rb").read()
out, err, code = launch(["tail", tp])
check(code == 0, "tail exits 0 on a readable transcript (stderr: %s)" % err.strip()[:80])
check("starting on it" in out and "step one done" in out, "tail shows the assistant text turns")
check("tool_use Bash" in out and "tool_result" in out, "tail condenses tool calls and their results")
check("and also check the docs" in out, "tail shows the unanswered user turn")
check("queue-operation" in out and "C0 amendment" in out,
      "tail harvests the queue-operation record and says it never became a user turn")
check(open(tp, "rb").read() == before, "tail is read-only: the transcript is byte-identical")

out, _, _ = launch(["tail", tp, "--records", "2"])
check("starting on it" not in out and "and also check the docs" in out,
      "--records N limits the condensed tail to the last N conversational records")

out, _, _ = launch(["tail", session([U("go"), A("working"), TOOL_BAD]), "--no-audit"])
check("ERROR" in out and "boom: exit 2" in out, "an errored tool_result is flagged as an error, with its text")

mt = session([U("go"), A("working"), TOOL])
out, _, _ = launch(["tail", mt, "--no-audit"])
check("tu1" in out and "unanswered tool_use" in out.lower(),
      "a tool_use with no result is listed as unanswered by id and name")
check("mid-tool" in out, "tail states the detector's classification for the session")
check("reset" in out.lower() and "quota" in out.lower(),
      "even a non-(E) death gets the reset-boundary check, labelled as relevant only for a quota kill")

out, _, _ = launch(["tail", mt, "--json", "--no-audit"])
try:
    tj = json.loads(out)
except Exception:
    tj = {}
check(tj.get("reason") == "mid-tool" and tj.get("unanswered_tool_use") and "records" in tj,
      "--json is one parseable object with reason, unanswered_tool_use and records")

_, err, code = launch(["tail"])
check(code == 2 and "tail" in err, "tail with no target is a loud usage error, exit 2")
_, err, code = launch(["tail", tp, "--bogus"])
check(code == 2 and "--bogus" in err, "an unknown tail flag is a loud error, exit 2")
_, err, code = launch(["tail", os.path.join(tempfile.mkdtemp(), "nope.jsonl")])
check(code != 0 and "nope.jsonl" in err, "a missing transcript fails loudly and names it")
out, _, _ = launch(["--help"])
check("tail" in out and "--records" in out, "--help documents the tail subcommand and its flags")

# A session id resolves inside the project dir without a full path.
pd = proj_with([("abc12345-aaaa.jsonl", TAIL_RECS, None)])
out, _, code = launch(["tail", "abc12345", "--dir", pd, "--no-audit"])
check(code == 0 and "step one done" in out, "tail resolves a session-id prefix inside --dir")

print("== obs 0188: tail #N = 1-based JSONL line, uuid in rows, --full/--record lossless ==")
LONG = "x" * 500
long_rec = U(LONG)
long_rec["uuid"] = "uuid-long-1"
tp3 = session([U("short one"), {"type": "system", "note": "bookkeeping noise"}, long_rec])
out, _, code = launch(["tail", tp3, "--no-audit"])
check(code == 0, "tail exits 0 on the mixed transcript")
line3 = [ln for ln in out.splitlines() if "xxxx" in ln and ln.lstrip().startswith("#")]
check(len(line3) == 1 and line3[0].lstrip().startswith("#3"),
      "#N is the 1-based JSONL line number (long user turn is line 3), got %r" % line3[:1])
check("1-based JSONL line" in out, "the header states what #N means")
check(LONG not in out, "default tail clips the long text")
out, _, _ = launch(["tail", tp3, "--full", "--no-audit"])
check(LONG in out, "--full prints the full text, lossless")
out, _, _ = launch(["tail", tp3, "--json", "--no-audit"])
tj = json.loads(out)
check(any(r.get("uuid") == "uuid-long-1" and r.get("index") == 3 for r in tj["records"]),
      "--json rows carry uuid and the 1-based line index")
out, _, code = launch(["tail", tp3, "--record", "3", "--no-audit"])
check(code == 0 and LONG in out, "--record N expands line N to the full raw record")
if code == 0:
    check(json.loads(out).get("uuid") == "uuid-long-1", "--record N returns the raw record with its uuid")
out, _, code = launch(["tail", tp3, "--record", "uuid-long-1", "--no-audit"])
check(code == 0 and LONG in out, "--record <uuid> expands by uuid")
_, err, code = launch(["tail", tp3, "--record", "99", "--no-audit"])
check(code == 2 and "99" in err, "--record with an unknown N fails loudly")
out, _, code = launch(["tail", tp3, "--record", "2", "--no-audit"])
check(code == 0 and "bookkeeping noise" in out,
      "--record N expands ANY JSONL line, including non-conversational records")

print("== v0.7.0: precedence -- an error turn outranks an unmatched tool_use ==")
c = detect.classify(session([U("go"), A("working"), TOOL, AERR(BUDGET)]))
check(c["reason"] == "limit-kill",
      "(E) outranks (M) when the error turn IS persisted (pins the documented precedence)")
c = detect.classify(session([U("go"), A("working"), TOOL, AERR("API Error: Connection error."),
                             LP("go")]))
check(c["reason"] != "mid-tool", "a connection-drop error after the tool_use is never relabelled mid-tool")

print("== v0.7.0: soft dependency on audit-loose-ends ==")
FAKE_AUDIT = ("#!/usr/bin/env python3\nimport sys\n"
              "print('FAKE-AUDIT-DIGEST args=' + ' '.join(sys.argv[1:]))\n")


def fake_plugin(root, version):
    """A cache dir for audit-loose-ends at `version` under root, with a fake scanner."""
    sd = os.path.join(root, "cache", "mkt", "audit-loose-ends", version, "scripts")
    os.makedirs(sd)
    with open(os.path.join(sd, "audit-scan.py"), "w") as fh:
        fh.write(FAKE_AUDIT.replace("FAKE-AUDIT-DIGEST", "FAKE-AUDIT-DIGEST v%s" % version))
    return os.path.dirname(sd)


def tail_env(extra):
    e = {k: v for k, v in os.environ.items() if not k.startswith("RESUME_INTERRUPTED_AUDIT")}
    e.update(extra)
    return e


def tail_with_env(args, extra):
    r = subprocess.run([LAUNCHER] + args, capture_output=True, text=True, env=tail_env(extra))
    return r.stdout, r.stderr, r.returncode


# Absent: nothing installed -> a SILENT skip, never an error, never a section.
empty_root = tempfile.mkdtemp()
out, err, code = tail_with_env(["tail", tp], {"RESUME_INTERRUPTED_PLUGINS_DIR": empty_root})
check(code == 0 and "FAKE-AUDIT" not in out and "audit" not in err.lower(),
      "audit-loose-ends absent: tail skips the audit silently (exit 0, no error)")

# Present via the cache: the HIGHEST numeric version wins (0.13.1 beats 0.9.0 -- lexically it would not).
root = tempfile.mkdtemp()
for _v in ("0.9.0", "0.13.1", "0.10.0"):
    fake_plugin(root, _v)
out, _, code = tail_with_env(["tail", tp], {"RESUME_INTERRUPTED_PLUGINS_DIR": root})
check(code == 0 and "FAKE-AUDIT-DIGEST v0.13.1" in out,
      "audit-loose-ends present: its scanner runs, the highest NUMERIC cache version wins")
check(("args=%s" % tp) in out,
      "the scanner is given the explicit transcript PATH, never --last (the mtime trap)")

# Present via the registry: installPath is preferred over the cache sort.
root2 = tempfile.mkdtemp()
fake_plugin(root2, "0.13.1")
pinned = fake_plugin(root2, "0.5.0")
with open(os.path.join(root2, "installed_plugins.json"), "w") as fh:
    json.dump({"version": 2, "plugins": {"audit-loose-ends@mkt": [{"installPath": pinned}]}}, fh)
out, _, _ = tail_with_env(["tail", tp], {"RESUME_INTERRUPTED_PLUGINS_DIR": root2})
check("FAKE-AUDIT-DIGEST v0.5.0" in out,
      "the registry's installPath outranks the highest cache dir")

out, _, _ = tail_with_env(["tail", tp, "--no-audit"], {"RESUME_INTERRUPTED_PLUGINS_DIR": root})
check("FAKE-AUDIT" not in out, "--no-audit suppresses the audit section")

# An explicit override that is SET but unusable must fail loudly, not fall through.
_, err, code = tail_with_env(["tail", tp], {"RESUME_INTERRUPTED_AUDIT_SCAN": "/no/such/audit-scan.py",
                                            "RESUME_INTERRUPTED_PLUGINS_DIR": root})
check(code != 0 and "RESUME_INTERRUPTED_AUDIT_SCAN" in err,
      "RESUME_INTERRUPTED_AUDIT_SCAN set but missing aborts and names the variable")
override = os.path.join(tempfile.mkdtemp(), "audit-scan.py")
with open(override, "w") as fh:
    fh.write(FAKE_AUDIT.replace("FAKE-AUDIT-DIGEST", "FAKE-AUDIT-DIGEST override"))
out, _, code = tail_with_env(["tail", tp], {"RESUME_INTERRUPTED_AUDIT_SCAN": override,
                                             "RESUME_INTERRUPTED_PLUGINS_DIR": root})
check(code == 0 and "FAKE-AUDIT-DIGEST override" in out, "a valid override wins over discovery")

# A scanner that crashes must not take the tail down with it.
bad = os.path.join(tempfile.mkdtemp(), "audit-scan.py")
with open(bad, "w") as fh:
    fh.write("#!/usr/bin/env python3\nimport sys\nsys.stderr.write('kaboom\\n')\nsys.exit(3)\n")
out, _, code = tail_with_env(["tail", tp], {"RESUME_INTERRUPTED_AUDIT_SCAN": bad})
check(code == 0 and "step one done" in out and "audit" in out.lower() and "3" in out,
      "a failing scanner is reported in the audit section; the tail itself still succeeds")

print("== v0.8.0: --all-projects — sessions from every project folder ==")
ROOT_SAVE = os.environ.get("RESUME_INTERRUPTED_PROJECTS_ROOT")
ROOT = tempfile.mkdtemp()
os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = ROOT
try:
    pA = os.path.join(ROOT, "-Users-me-projA")
    os.makedirs(pA)
    pB = os.path.join(ROOT, "-Users-me-projB")
    os.makedirs(pB)
    old = time.time() - 2 * HOUR
    fA = os.path.join(pA, "a.jsonl")
    with open(fA, "w") as fh:
        for r in WORK:
            fh.write(json.dumps(r) + "\n")
    os.utime(fA, (old, old))
    fB = os.path.join(pB, "b.jsonl")
    with open(fB, "w") as fh:
        for r in PROBE:
            fh.write(json.dumps(r) + "\n")
    os.utime(fB, (old, old))
    out, _, rc = launch(["list", "--all-projects"])
    check(rc == 0 and "-Users-me-projA" in out and "-Users-me-projB" in out,
          "--all-projects lists sessions from BOTH project dirs, each labelled with its project")
    check("RECOMMENDED" in out, "the recommendation still marks the substantive session across projects")
    out2, _, _ = launch(["list", "--dir", pA])
    check("-Users-me-projB" not in out2, "without the flag, other projects stay invisible")
    # Subagent transcripts never enter the listing (depth-1 scan; explicit guard as defense).
    sub = os.path.join(pB, "sidX", "subagents")
    os.makedirs(sub)
    with open(os.path.join(sub, "sub.jsonl"), "w") as fh:
        for r in WORK:
            fh.write(json.dumps(r) + "\n")
    out3, _, _ = launch(["list", "--all-projects"])
    check("sub.jsonl" not in out3, "a subagent transcript is not listed as a session")
    # A LIVE session is excluded, whatever its tail ("sid-live" is registered live by the v0.6 block).
    fLive = os.path.join(pB, "sid-live.jsonl")
    with open(fLive, "w") as fh:
        for r in WORK:
            fh.write(json.dumps(r) + "\n")
    os.utime(fLive, (old, old))
    out4, _, _ = launch(["list", "--all-projects"])
    check("sid-live" not in out4, "a live session (registry + alive pid) is not listed cross-project")
    # A corrupt sidecar title must not break the listing.
    os.makedirs(os.path.join(pA, "a"))
    with open(os.path.join(pA, "a", "custom-title.json"), "w") as fh:
        fh.write("{not json")
    out5, _, rc5 = launch(["list", "--all-projects"])
    check(rc5 == 0 and "-Users-me-projA" in out5, "a corrupt custom-title.json never breaks the listing")
    # An invalid override fails loudly, naming the variable (never a silent fallback).
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = os.path.join(ROOT, "nope")
    outE, errE, rcE = launch(["list", "--all-projects"])
    check(rcE != 0 and "RESUME_INTERRUPTED_PROJECTS_ROOT" in (outE + errE),
          "an invalid projects-root override aborts loudly, naming the variable")
finally:
    if ROOT_SAVE is None:
        os.environ.pop("RESUME_INTERRUPTED_PROJECTS_ROOT", None)
    else:
        os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = ROOT_SAVE

print("== v0.8.0: session titles from the custom-title sidecar ==")
p = session([U("hi"), A("ho")])
check(detect._session_title(p) == "", "no sidecar -> empty title, never an error")
os.makedirs(os.path.join(os.path.dirname(p), "s"))
tj = os.path.join(os.path.dirname(p), "s", "custom-title.json")
with open(tj, "w") as fh:
    json.dump({"customTitle": "📡 something"}, fh)
check(detect._session_title(p) == "📡 something", "the custom title is read from the sidecar")
with open(tj, "w") as fh:
    fh.write("{corrupt")
check(detect._session_title(p) == "", "a corrupt sidecar degrades to an empty title")
check(detect._session_title("/nonexistent/x.jsonl") == "", "a nonexistent transcript degrades to an empty title")

print("== v0.8.0 review fixes: guards, bounds, scopes ==")
os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = ROOT
try:
    # A subagent transcript SYMLINKED to project level must be excluded — the depth-1 glob
    # alone does not see through a symlink placed at the project level (review finding).
    os.symlink(os.path.join(pB, "sidX", "subagents", "sub.jsonl"), os.path.join(pA, "flat-sub.jsonl"))
    out6j, _, _ = launch(["list", "--all-projects", "--json"])
    paths6 = [it["path"] for it in json.loads(out6j)["items"]]
    check(not any(en.endswith("flat-sub.jsonl") for en in paths6),
          "a subagent transcript symlinked to project level is excluded")
    # The cross-project scan is bounded by a recency window: classify() parses whole
    # transcripts, so an ancient store must not make --all-projects hang (review finding).
    ancient = os.path.join(pB, "old.jsonl")
    with open(ancient, "w") as fh:
        for r in WORK:
            fh.write(json.dumps(r) + "\n")
    old40 = time.time() - 40 * 24 * HOUR
    os.utime(ancient, (old40, old40))
    out7j, _, rc7 = launch(["list", "--all-projects", "--json"])
    paths7 = [it["path"] for it in json.loads(out7j)["items"]]
    check(rc7 == 0 and not any(en.endswith("old.jsonl") for en in paths7),
          "a transcript older than the recency window is skipped cross-project")
    check(any(en.endswith("/a.jsonl") for en in paths7), "recent sessions are still listed")
    WSAVE = os.environ.get("RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S")
    try:
        os.environ["RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S"] = "0"
        out8j, _, _ = launch(["list", "--all-projects", "--json"])
        paths8 = [it["path"] for it in json.loads(out8j)["items"]]
        check(any(en.endswith("old.jsonl") for en in paths8),
              "window 0 disables the bound (the ancient transcript returns)")
        os.environ["RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S"] = "bogus"
        outB, errB, rcB = launch(["list", "--all-projects"])
        check(rcB != 0 and "RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S" in (outB + errB),
              "an invalid window override aborts loudly, naming the variable")
    finally:
        if WSAVE is None:
            os.environ.pop("RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S", None)
        else:
            os.environ["RESUME_INTERRUPTED_ALL_PROJECTS_WINDOW_S"] = WSAVE
    # recommended's no-pick message names its scope under --all-projects (review finding).
    ROOT2 = tempfile.mkdtemp()
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = ROOT2
    pC = os.path.join(ROOT2, "-Users-me-projC")
    os.makedirs(pC)
    fC = os.path.join(pC, "c.jsonl")
    with open(fC, "w") as fh:
        for r in CLEAN:
            fh.write(json.dumps(r) + "\n")
    os.utime(fC, (time.time() - HOUR, time.time() - HOUR))
    out9, _, rc9 = launch(["recommended", "--all-projects"])
    check(rc9 == 0 and "all project folders" in out9,
          "recommended --all-projects with no pick names its scope")
finally:
    if ROOT_SAVE is None:
        os.environ.pop("RESUME_INTERRUPTED_PROJECTS_ROOT", None)
    else:
        os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = ROOT_SAVE

# A title holding bytes invalid in the platform default encoding still surfaces — utf-8 with
# errors=replace, not a silent loss (review finding: LANG=C lost emoji titles to ValueError).
p = session([U("hi"), A("ho")])
os.makedirs(os.path.join(os.path.dirname(p), "s"), exist_ok=True)
tj = os.path.join(os.path.dirname(p), "s", "custom-title.json")
with open(tj, "wb") as fh:
    fh.write(b'{"customTitle": "bad \xff\xfe bytes"}')
t = detect._session_title(p)
check(t != "" and "bad" in t, "a title with invalid-utf8 bytes still surfaces (replacement, not loss)")

print("== branding: the recovery-offer context leads with the ⚡️ mark (plan W3 Task 11) ==")
# The offer is a credit moment (the plugin just recovered a lost session); the all-clean note
# is an idle surface and must stay unbranded. The user-visible box already carried the ⚡️
# header upstream (line ~890, with the VS16 note); this pins the model-facing context string.
_hooksrc = open(detect.__file__ or SCRIPT).read()
check("⚡️ resume-interrupted: your most recent substantive session" in _hooksrc,
      "the offer context leads with '⚡️ resume-interrupted:'")
check('ctx = ("resume-interrupted: your most recent substantive session' not in _hooksrc,
      "the unbranded offer prefix is gone")  # lowercase 'substantive' = the offer; the all-clean
# note uses uppercase SUBSTANTIVE and must keep matching its own unbranded line.
check('ctx = ("resume-interrupted: your most recent SUBSTANTIVE session was clean' in _hooksrc,
      "the all-clean note stays unbranded (idle surface)")

print("\n== v0.8.4: a terminal API-error kill outranks a live registry pid ==")
os.environ["RESUME_INTERRUPTED_SESSIONS_DIR"] = REG
KILL = [U("do it"), A("working"), AS_(KILL429, 429), LP("do it")]
STALL = [U("do it"), A("working"), U("ping?"), LP("ping?")]
# A TRUE lingering corpse (the measured 0.8.4 case, pids 9233/6594): a registry pid that
# is alive, whose start REALLY matches (a live helper process — no monkeypatch, the checks
# run in subprocesses), and that started BEFORE the kill. A start AFTER the kill is a
# manual RESUME under v0.9.0 — covered by the Task 10 section at the end of this file.
_helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
time.sleep(0.3)                                   # let it exec so ps reports a real start
_corpse_start_ms = int((time.time() - 0.3) * 1000)
_corpse_kill = _corpse_start_ms / 1000 + 2.0      # killed just after that process started
_corpse_iso = _dt.datetime.fromtimestamp(_corpse_kill, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
KILL_CORPSE = [dict(r, timestamp=_corpse_iso) for r in KILL]
d = proj_with([("killed.jsonl", KILL_CORPSE, int(_corpse_kill))])
reg_entry("k.json", {"pid": _helper.pid, "sessionId": "killed", "startedAt": _corpse_start_ms})
if True:  # helper-process corpse block (helper terminates after the stalled check below)
    out, _, _ = launch(["list", "--dir", d])
    check("limit-kill" in out and "RECOMMENDED" in out,
          "terminal limit-kill with a LIVE registry pid is still listed and recommended")
    out, _, _ = launch(["recommended", "--dir", d])
    check("limit-kill" in out and "do it" in out,
          "`recommended` returns the killed session despite the live pid")
    out, _, _ = launch(["tail", "killed", "--dir", d, "--no-audit"])
    check("do not double-drive" not in out and "terminal API error" in out,
          "tail does not call a killed session LIVE; it notes registry-alive + terminal error")
    out, _, _ = launch(["tail", "killed", "--dir", d, "--no-audit", "--json"])
    j = json.loads(out)
    check(j["live"] is False and j["registry_live"] is True,
          "tail --json: live=false but registry_live=true on a killed session")
# The helper stays alive through the stalled check below — its REAL ps start is the
# startedAt, so the check cannot flake on the 120 s wall-clock tolerance.
# Guard: an ambiguous tail + live pid is STILL excluded — the registry yields only to an (E) death.
d2 = proj_with([("stalled.jsonl", STALL, NOW - HOUR)])
reg_entry("s.json", {"pid": _helper.pid, "sessionId": "stalled", "startedAt": _corpse_start_ms})
out, _, _ = launch(["list", "--dir", d2])
check("stalled" not in out, "stalled tail + live pid is still NOT a candidate (registry wins on ambiguous tails)")
clear_reg()
_helper.terminate()

print("\n== v0.8.4: recency wins among actually-interrupted sessions ==")
d3 = proj_with([("old-kill.jsonl", KILL, NOW - 5 * HOUR),
               ("new-stall.jsonl", STALL, NOW - HOUR)])
out, _, _ = launch(["recommended", "--dir", d3])
check("stalled" in out and "ping?" in out,
      "recommended = the NEWEST interrupted session (the stall), not the older kill")
out, _, _ = launch(["list", "--dir", d3])
check(out.index("ping?") < out.index("do it"), "list is newest-first")

print("\n== v0.8.4: suggestion mode follows the invoking directory ==")
ROOT3 = tempfile.mkdtemp()
os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = ROOT3
repo = os.path.realpath(tempfile.mkdtemp())
subprocess.run(["git", "init", "-q", repo], check=True)
enc_repo = os.path.join(ROOT3, detect._encode_project_path(repo))
os.makedirs(enc_repo)
with open(os.path.join(enc_repo, "repo-kill.jsonl"), "w") as fh:
    for r in KILL:
        fh.write(json.dumps(r) + "\n")
os.utime(os.path.join(enc_repo, "repo-kill.jsonl"), (NOW - HOUR, NOW - HOUR))
enc_other = os.path.join(ROOT3, "-someone-else")
os.makedirs(enc_other)
with open(os.path.join(enc_other, "other-stall.jsonl"), "w") as fh:
    for r in STALL:
        fh.write(json.dumps(r) + "\n")
os.utime(os.path.join(enc_other, "other-stall.jsonl"), (NOW - 30 * 60, NOW - 30 * 60))
out, _, _ = launch(["recommended"], cwd=repo)
check(out.startswith("mode:"), "the mode line is the first output line")
check("project-scoped" in out and "limit-kill" in out and "someone-else" not in out,
      "invoked from a repo: project-scoped mode, same-repo session suggested, mode printed")
nonrepo = tempfile.mkdtemp()
out, _, _ = launch(["recommended"], cwd=nonrepo)
check("all projects" in out and "ping?" in out and "someone-else" in out,
      "invoked from a non-repo folder: all-projects mode, newest across projects wins")
out, _, _ = launch(["recommended", "--json"], cwd=nonrepo)
check(json.loads(out).get("mode", "").startswith("auto"), "--json carries the mode field")
if ROOT_SAVE is None:
    os.environ.pop("RESUME_INTERRUPTED_PROJECTS_ROOT", None)
else:
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = ROOT_SAVE

print("\n== v0.8.4: SKILL.md routine offers candidates via AskUserQuestion and names both modes ==")
skill_md = open(os.path.join(HERE, "..", "skills", "resume-interrupted", "SKILL.md")).read()
check("AskUserQuestion" in skill_md, "SKILL.md makes the candidate picker a routine step")
check("project-scoped" in skill_md and "all projects" in skill_md,
      "SKILL.md documents both suggestion modes and that the mode is surfaced")

print("\n== v0.8.6: subcommand anywhere + tail finds a session id in ANY project ==")
# Real failure 2026-11-18: `interrupted --project P tail <id>` -> "unknown argument tail".
ROOT4 = tempfile.mkdtemp()
pd_a = os.path.join(ROOT4, "-proj-a")
pd_b = os.path.join(ROOT4, "-proj-b")
for p in (pd_a, pd_b):
    os.makedirs(p)
with open(os.path.join(pd_b, "de1e6828-bbbb.jsonl"), "w") as fh:
    for r in TAIL_RECS:
        fh.write(json.dumps(r) + "\n")
with open(os.path.join(pd_a, "feed0001-aaaa.jsonl"), "w") as fh:
    for r in TAIL_RECS:
        fh.write(json.dumps(r) + "\n")
os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = ROOT4
try:
    out, err, code = launch(["--dir", pd_b, "tail", "de1e6828", "--no-audit"])
    check(code == 0 and "step one done" in out,
          "options BEFORE the subcommand work: --dir D tail ID (stderr: %s)" % err.strip()[:80])
    out, err, code = launch(["--no-audit", "recommended", "--dir", pd_b])
    check(code == 0 and "unknown argument" not in err, "a flag before `recommended` is accepted")
    _, err, code = launch(["--dir", pd_b, "tail"])
    check(code == 2 and "tail needs a session" in err,
          "a late `tail` with no target is still the tail usage error, not 'unknown argument'")
    _, err, code = launch(["list", "tail"])
    check(code == 2 and "unknown argument tail" in err,
          "a second subcommand word is still a loud error")
    # A full id from another project resolves with no --project (cwd's folder has no match).
    elsewhere = tempfile.mkdtemp()
    out, err, code = launch(["tail", "de1e6828-bbbb", "--no-audit"], cwd=elsewhere)
    check(code == 0 and "step one done" in out and "-proj-b" in out,
          "tail <id> falls back to every project folder when cwd's has no match (stderr: %s)"
          % err.strip()[:80])
    _, err, code = launch(["tail", "de1e6828", "--dir", pd_a, "--no-audit"])
    check(code == 2 and "de1e6828" in err,
          "an EXPLICIT --dir stays strict: no silent fallback to other projects")
    with open(os.path.join(pd_a, "de1e6828-cccc.jsonl"), "w") as fh:
        fh.write(json.dumps(U("x")) + "\n")
    _, err, code = launch(["tail", "de1e6828", "--no-audit"], cwd=elsewhere)
    check(code == 2 and "ambiguous" in err,
          "a prefix matching in two projects is ambiguous, never a guess")
    out, err, code = launch(["tail", "feed0001", "--all-projects", "--no-audit"], cwd=elsewhere)
    check(code == 0 and "step one done" in out, "tail accepts --all-projects to search every folder")
finally:
    if ROOT_SAVE is None:
        os.environ.pop("RESUME_INTERRUPTED_PROJECTS_ROOT", None)
    else:
        os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = ROOT_SAVE

print("\n== v0.8.6: SKILL.md handles a targeted invocation (an argument) FIRST ==")
skill_md = open(os.path.join(HERE, "..", "skills", "resume-interrupted", "SKILL.md")).read()
check("argument-hint:" in skill_md.split("---", 2)[1], "SKILL.md frontmatter declares argument-hint")
tgt = skill_md.find("## Targeted invocation")
check(0 < tgt < skill_md.find("## How to recognize"),
      "the targeted-invocation section comes before the detection/listing material")
check("$ARGUMENTS" in skill_md, "SKILL.md reads the invocation arguments")

print("\n== v0.8.8: a named window title resolves via custom-title records, then its FORKS (obs 171) ==")
skill_md = open(os.path.join(HERE, "..", "skills", "resume-interrupted", "SKILL.md")).read()


def _sec(md, heading):
    i = md.find(heading)
    if i < 0:
        return ""
    j = md.find("\n## ", i + len(heading))
    return md[i:] if j < 0 else md[i:j]


# Both places the window-title lookup is taught: the targeted-invocation rule and the
# "found by content" section that implements it.
lookup = _sec(skill_md, "## Targeted invocation") + \
         _sec(skill_md, "## Before starting a task that has recorded history")
low = lookup.lower()
check("custom-title" in low,
      "the lookup names the record that carries the title: custom-title")
check("u00b7" in low,
      "the title is JSON-escaped (· for ·) — a text grep for the literal character misses it")
check("decod" in low or "json" in low,
      "the record is decoded (or parsed as JSON), never text-grepped")
check("exact match" in low and "prefix match" in low
      and low.find("exact match") < low.find("prefix match"),
      "an exact title match comes BEFORE a prefix match")
check("uuid" in low and "shar" in low,
      "resumed FORKS are mapped by transcripts sharing message uuids")
check("subagents" in low,
      "forks sharing uuids are distinguished from the session's own subagents/ directory")
check("unique tail" in low,
      "only the named copy's UNIQUE TAIL is acted on, not the fork's whole history")
check("live" in low or "liveness" in low,
      "fork liveness is checked before acting on either copy")

# ==============================================================================
# Task 10 (v0.9.0) — never offer a session already picked up; resumed-idle side note
# All state is tmp-isolated: RESUME_INTERRUPTED_STATE_DIR, FA_TAKEOVER_DIR,
# XDG_STATE_HOME; the registry dir REG is already the env override.
# ==============================================================================
print("\n== Task 10: picked-up detection (resumed / marked / continued / takeover) ==")

_T10_XDG = os.environ.get("XDG_STATE_HOME")
_T10_STATE = os.environ.get("RESUME_INTERRUPTED_STATE_DIR")
_T10_FA = os.environ.get("FA_TAKEOVER_DIR")
_T10_RESET_H = os.environ.get("RESUME_INTERRUPTED_RESET_UTC_HOUR")
_T10_RESET_P = os.environ.get("RESUME_INTERRUPTED_RESET_PROPAGATION_MIN")
os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp()
os.environ["RESUME_INTERRUPTED_SESSIONS_DIR"] = REG
clear_reg()

_T10_KILL_TS = time.time() - 3600            # killed 1h ago (NOW-anchored: ps-match safe)
_T10_KILL_DT = _dt.datetime.fromtimestamp(_T10_KILL_TS, UTC)
_T10_KILL_MS = int(_T10_KILL_TS * 1000)
_T10_NOW_MS = int(time.time() * 1000)


def _isots(t):
    return _dt.datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


KILL_TS = [dict(U("do it"), timestamp=_isots(_T10_KILL_TS - 120), uuid="u-old-1"),
           dict(A("working"), timestamp=_isots(_T10_KILL_TS - 60), uuid="u-old-2"),
           dict(AS_(KILL429, 429), timestamp=_isots(_T10_KILL_TS), uuid="u-old-3"),
           dict(LP("do it"), timestamp=_isots(_T10_KILL_TS))]


def _t10_reg(sid, started_ms):
    reg_entry("t10-%s.json" % sid, {"pid": MY_PID, "sessionId": sid, "startedAt": started_ms})


def _boot_started_ms(pid=1):
    """A stable LIVE registry entry: the pid's ps etime gives its start, so ps-start
    matching holds for the whole suite however long the run lasts (pid 1 always exists)."""
    try:
        out = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        days = 0
        rest = out
        if "-" in out:
            days, rest = out.split("-", 1)
            days = int(days)
        parts = [int(x) for x in rest.split(":")]
        while len(parts) < 3:
            parts.insert(0, 0)
        elapsed = days * 86400 + parts[-3] * 3600 + parts[-2] * 60 + parts[-1]
        return (time.time() - elapsed) * 1000
    except Exception:
        return time.time() * 1000


_T10_LIVE_MS = _boot_started_ms(MY_PID)   # the suite's own ps-visible start: matches MY_PID
                                          # entries however long the run lasts (a wall-clock
                                          # 'now' drifts past START_MATCH_TOLERANCE_MS on a
                                          # slow run — measured 427/11 on 2026-12-16)


def _reg_live_pid1(sid):
    """A registry entry for a genuinely live process with a stable, matchable start."""
    reg_entry("live1-%s.json" % sid, {"pid": 1, "sessionId": sid,
                                      "startedAt": _boot_started_ms()})


def _t10_journal(root_sid, events):
    jd = tempfile.mkdtemp()
    os.environ["FA_TAKEOVER_DIR"] = jd
    with open(os.path.join(jd, root_sid + ".jsonl"), "w") as fh:
        for ev in events:
            fh.write(json.dumps(ev) + "\n")
    return jd


# --- test_resumed_after_kill_not_a_candidate -------------------------------------------
d = proj_with([("sidresumed-1111.jsonl", KILL_TS, int(_T10_KILL_TS))])
_t10_reg("sidresumed-1111", _T10_LIVE_MS)    # live process, started AFTER the kill
check(detect.resumed_after_kill("sidresumed-1111", _T10_KILL_DT, REG) is True,
      "test_resumed_after_kill_not_a_candidate: live entry with startedAt after the kill -> resumed")
_real_ps = detect._ps_start_matches
try:
    detect.__dict__["_ps_start_matches"] = lambda pid, ms: True
    _t10_reg("sidresumed-1111", _T10_KILL_MS + 5 * 60 * 1000)
    check(detect.resumed_after_kill("sidresumed-1111", _T10_KILL_DT, REG) is True,
          "test_resumed_after_kill_not_a_candidate: ordering holds with a start-matched pid")
    check(detect.resumed_after_kill("sidresumed-2222", _T10_KILL_DT, REG) is False,
          "test_resumed_after_kill_not_a_candidate: no matching entry -> not resumed")
finally:
    detect.__dict__["_ps_start_matches"] = _real_ps
    _t10_reg("sidresumed-1111", _T10_LIVE_MS)  # restore the resumed shape for the surface check
doc = json.loads(launch(["list", "--dir", d, "--json"])[0])
flagged = [i for i in doc["items"] if i["session_id"] == "sidresumed-1111"]
check(len(flagged) == 1 and flagged[0]["picked_up_by"] == {"by": "sidresumed-1111", "how": "resumed"},
      "test_resumed_after_kill_not_a_candidate: --json reports it flagged picked_up_by (complete contract)")
out_text = launch(["list", "--dir", d])[0]
rec_text = launch(["recommended", "--dir", d])[0]
check("do it" not in out_text and "No interrupted session" in rec_text,
      "test_resumed_after_kill_not_a_candidate: suppressed from the text surfaces (list + recommended)")

# --- test_resumed_idle_side_note_text_verbatim -----------------------------------------
clear_reg()
d = proj_with([("sididle-3333.jsonl", KILL_TS, int(_T10_KILL_TS))])
_t10_reg("sididle-3333", _T10_LIVE_MS)       # resumed at suite start, transcript ends at the kill -> idle
os.makedirs(os.path.join(d, "sididle-3333"))
with open(os.path.join(d, "sididle-3333", "custom-title.json"), "w") as fh:
    json.dump({"customTitle": "Fix the parser"}, fh)
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"),
                                "session_id": "NEW", "source": "startup"}))
o = json.loads(out)
banner = o.get("systemMessage", "")
expected = ("Fix the parser (sididle-) was resumed at %s but has done nothing since. "
            "You may want to look at it." % _dt.datetime.fromtimestamp(_T10_LIVE_MS / 1000).strftime("%H:%M"))
check(expected in banner, "test_resumed_idle_side_note_text_verbatim: verbatim side note in the banner")
check(o.get("hookSpecificOutput", {}).get("additionalContext", "").find("has done nothing since") >= 0,
      "test_resumed_idle_side_note_text_verbatim: side note also reaches additionalContext")
check("INTERRUPTED SESSION" not in banner,
      "test_resumed_idle_side_note_text_verbatim: a resumed-idle session is NOT offered as a resume")

# --- test_side_note_not_in_picker_rows ---------------------------------------------------
clear_reg()
d = proj_with([("sididle-4444.jsonl", KILL_TS, int(_T10_KILL_TS)),
               ("stalled-5555.jsonl", STALL, int(_T10_KILL_TS - 60))])
_t10_reg("sididle-4444", _T10_LIVE_MS)
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"),
                                "session_id": "NEW", "source": "startup"}))
banner = json.loads(out).get("systemMessage", "")
check("has done nothing since" in banner and "ping?" in banner,
      "test_side_note_not_in_picker_rows: side note appears alongside the real candidate")
doc = json.loads(launch(["list", "--dir", d, "--json"])[0])
by_sid = {i["session_id"]: i for i in doc["items"]}
check("stalled-5555" in by_sid and "sididle-4444" in by_sid,
      "test_side_note_not_in_picker_rows: --json carries both (complete contract)")
check(by_sid.get("sididle-4444", {}).get("picked_up_by") == {"by": "sididle-4444", "how": "resumed"},
      "test_side_note_not_in_picker_rows: the resumed-idle session is flagged picked_up_by in --json")
check("sididle-4444" not in launch(["list", "--dir", d])[0],
      "test_side_note_not_in_picker_rows: still suppressed from the text list rows")
check(bool(doc.get("resumed_idle")) and doc["resumed_idle"][0]["session_id"] == "sididle-4444",
      "test_side_note_not_in_picker_rows: --json carries resumed_idle")
check("has done nothing since" not in launch(["list", "--dir", d])[0],
      "test_side_note_not_in_picker_rows: the side note is never a list row")

# --- test_marked_session_suppressed ------------------------------------------------------
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
d = proj_with([("marked-6666.jsonl", KILL_TS, int(_T10_KILL_TS))])
out, err, rc = launch(["mark-picked-up", "marked-6666", "--by", "picker-7777"])
check(rc == 0 and "marked-6666" in out, "test_marked_session_suppressed: mark-picked-up writes the mark")
doc = json.loads(launch(["list", "--dir", d, "--json"])[0])
flagged = [i for i in doc["items"] if i["session_id"] == "marked-6666"]
check(len(flagged) == 1 and flagged[0]["picked_up_by"] == {"by": "picker-7777", "how": "marked"},
      "test_marked_session_suppressed: --json reports it flagged picked_up_by (complete contract)")
out, _, rc = launch(["recommended", "--dir", d])
check(rc == 0 and "No interrupted session" in out, "test_marked_session_suppressed: not recommended either")
outj = json.loads(launch(["tail", "marked-6666", "--dir", d, "--no-audit", "--json"])[0])
check(outj.get("picked_up_by") == {"by": "picker-7777", "how": "marked"},
      "test_marked_session_suppressed: tail --json reports picked_up_by (never a resume offer)")
bad_state = os.path.join(tempfile.mkdtemp(), "nope")
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = bad_state
out, err, rc = launch(["mark-picked-up", "x", "--by", "y"])
check(rc == 2 and "RESUME_INTERRUPTED_STATE_DIR" in err,
      "test_marked_session_suppressed: an invalid state-dir override aborts loudly, naming the variable")

# --- test_marked_but_picker_interrupted_offers_picker_continuing --------------------------
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
d = proj_with([("marked-8888.jsonl", KILL_TS, int(_T10_KILL_TS)),
               ("cont-9999.jsonl", STALL, int(_T10_KILL_TS - 30))])
os.makedirs(os.path.join(d, "marked-8888"))
with open(os.path.join(d, "marked-8888", "custom-title.json"), "w") as fh:
    json.dump({"customTitle": "Old work item"}, fh)
out, _, rc = launch(["mark-picked-up", "marked-8888", "--by", "cont-9999"])
check(rc == 0, "test_marked_but_picker_interrupted_offers_picker_continuing: mark written")
doc = json.loads(launch(["list", "--dir", d, "--json"])[0])
by_sid5 = {i["session_id"]: i for i in doc["items"]}
check(by_sid5.get("marked-8888", {}).get("picked_up_by") == {"by": "cont-9999", "how": "marked"}
      and "cont-9999" in by_sid5,
      "test_marked_but_picker_interrupted_offers_picker_continuing: old flagged in --json, picker kept")
check("continuing" in launch(["list", "--dir", d])[0] and "Old work item" in launch(["list", "--dir", d])[0],
      "test_marked_but_picker_interrupted_offers_picker_continuing: picker row labelled 'continuing <old title>'")
out, _, _ = launch(["recommended", "--dir", d])
check("ping?" in out and "continuing" in out,
      "test_marked_but_picker_interrupted_offers_picker_continuing: `recommended` picks the picker-upper")
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"),
                                "session_id": "NEW", "source": "startup"}))
banner = json.loads(out).get("systemMessage", "")
check('continuing "Old work item"' in banner,
      "test_marked_but_picker_interrupted_offers_picker_continuing: the HOOK notice labels the picker-upper too")

# --- test_forked_continuation_detected_by_uuid -------------------------------------------
clear_reg()
d = proj_with([("oldfork-1010.jsonl", KILL_TS, int(_T10_KILL_TS - 1800))])
FORK_TS = [dict(U("continuing the work"), uuid="u-old-3", timestamp=_isots(_T10_KILL_TS - 60)),
           dict(A("picked it up"), uuid="u-new-1", timestamp=_isots(_T10_KILL_TS - 30))]
d2path = os.path.join(d, "forksid-1111.jsonl")
with open(d2path, "w") as fh:
    for r in FORK_TS:
        fh.write(json.dumps(r) + "\n")
os.utime(d2path, (time.time() - 60, time.time() - 60))   # newer than the old transcript
check(detect.picked_up_by(os.path.join(d, "oldfork-1010.jsonl"), d, REG) == ("forksid-1111", "continued"),
      "test_forked_continuation_detected_by_uuid: a newer transcript sharing the last uuid -> continued")
doc = json.loads(launch(["list", "--dir", d, "--json"])[0])
flagged6 = [i for i in doc["items"] if i["session_id"] == "oldfork-1010"]
check(len(flagged6) == 1 and flagged6[0]["picked_up_by"] == {"by": "forksid-1111", "how": "continued"}
      and "oldfork-1010" not in launch(["list", "--dir", d])[0],
      "test_forked_continuation_detected_by_uuid: flagged in --json, suppressed from the text rows")

# --- test_takeover_journal_counts_as_picked_up --------------------------------------------
clear_reg()
_t10_journal("rootR-1212", [{"kind": "wall", "sid": "takesrc-1313", "ts": _isots(_T10_KILL_TS),
                             "key_hint": "HzPw", "line": "Budget has been exceeded"},
                            {"kind": "launch", "tk": "tk1", "successor": "succ-1414",
                             "route": "terminal"}])
d = proj_with([("takesrc-1313.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "takesrc-1313.jsonl"), d, REG) == ("succ-1414", "takeover"),
      "test_takeover_journal_counts_as_picked_up: journal wall+launch -> taken over by the successor")
doc = json.loads(launch(["list", "--dir", d, "--json"])[0])
flagged = [i for i in doc["items"] if i["session_id"] == "takesrc-1313"]
check(len(flagged) == 1 and flagged[0]["picked_up_by"] == {"by": "succ-1414", "how": "takeover"},
      "test_takeover_journal_counts_as_picked_up: --json reports it flagged picked_up_by")

# --- test_journal_absent_falls_back --------------------------------------------------------
os.environ.pop("FA_TAKEOVER_DIR", None)
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()   # no marks
d = proj_with([("bare-1515.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "bare-1515.jsonl"), d, REG) is None,
      "test_journal_absent_falls_back: no journal, no marks, no fork -> None (today's behaviour)")
out, _, _ = launch(["list", "--dir", d])
check("RECOMMENDED" in out, "test_journal_absent_falls_back: still offered without any pickup evidence")
os.environ["FA_TAKEOVER_DIR"] = os.path.join(tempfile.mkdtemp(), "does-not-exist")
check(detect.picked_up_by(os.path.join(d, "bare-1515.jsonl"), d, REG) is None,
      "test_journal_absent_falls_back: an absent FA_TAKEOVER_DIR is skipped, never an error")

# --- test_lingering_corpse_still_offered ----------------------------------------------------
clear_reg()
d = proj_with([("corpse-1616.jsonl", KILL_TS, int(_T10_KILL_TS))])
_real_ps = detect._ps_start_matches
try:
    detect.__dict__["_ps_start_matches"] = lambda pid, ms: True   # pid alive AND start matches
    _t10_reg("corpse-1616", int((time.time() - 3 * 3600) * 1000))  # started 3h ago, BEFORE the kill
    check(detect.resumed_after_kill("corpse-1616", _T10_KILL_DT, REG) is False,
          "test_lingering_corpse_still_offered: startedAt BEFORE the kill is not a resume")
    check(detect.picked_up_by(os.path.join(d, "corpse-1616.jsonl"), d, REG) is None,
          "test_lingering_corpse_still_offered: not picked up on the resumed route")
    out, _, _ = launch(["list", "--dir", d])
    check("RECOMMENDED" in out,
          "test_lingering_corpse_still_offered: the 0.8.4 kill-outranks-registry behaviour stays")
finally:
    detect.__dict__["_ps_start_matches"] = _real_ps

# --- test_limit_kill_same_key_pre_reset_never_suggests_resume -------------------------------
# Deterministic pre-reset (M5 finding): a kill 1h ago is only pre-reset while no 00:10 UTC
# boundary has crossed since — a run between 00:10 and 01:10 UTC would flip `stale` and the
# takeback assertions would flake. Push the boundary ~5h into the future instead.
os.environ["RESUME_INTERRUPTED_RESET_UTC_HOUR"] = str((time.gmtime().tm_hour + 5) % 24)
os.environ["RESUME_INTERRUPTED_RESET_PROPAGATION_MIN"] = "59"
clear_reg()
_t10_journal("rootL-1717", [{"kind": "wall", "sid": "lin-1818", "ts": _isots(_T10_KILL_TS),
                             "key_hint": "HzPw", "line": "Budget has been exceeded"},
                            {"kind": "launch", "tk": "tk2", "successor": "drv-1919",
                             "route": "terminal"}])
d = proj_with([("lin-1818.jsonl", KILL_TS, int(_T10_KILL_TS))])   # killed 1h ago: pre-reset
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"),
                                "session_id": "NEW", "source": "startup"}))
o = json.loads(out)
banner = o.get("systemMessage", "")
ctx = o.get("hookSpecificOutput", {}).get("additionalContext", "")
check("drv-1919"[:8] in banner and "taken over by" in banner.lower(),
      "test_limit_kill_same_key_pre_reset_never_suggests_resume: the notice names the driver")
check('Say "continue" to resume' not in banner,
      "test_limit_kill_same_key_pre_reset_never_suggests_resume: pre-reset, resuming is NEVER suggested")
check("takeback" not in banner and "takeback" not in ctx,
      "test_limit_kill_same_key_pre_reset_never_suggests_resume: no take-back offer before the reset")
check("drv-1919"[:8] in ctx, "test_limit_kill_same_key_pre_reset_never_suggests_resume: context offers checking the driver instead")
KILL_OLD = [dict(r, timestamp=_isots(_T10_KILL_TS - 72 * 3600)) for r in KILL_TS]
d_old = proj_with([("lin-1818.jsonl", KILL_OLD, int(_T10_KILL_TS - 72 * 3600))])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d_old, "NEW.jsonl"),
                                "session_id": "NEW", "source": "startup"}))
o = json.loads(out)
check("takeback" in o.get("hookSpecificOutput", {}).get("additionalContext", ""),
      "test_limit_kill_same_key_pre_reset_never_suggests_resume: after the reset, take-back is offered as an option")

# --- test_successor_notice_names_lineage ----------------------------------------------------
clear_reg()
_t10_journal("rootR-2020", [{"kind": "wall", "sid": "src-2121", "ts": _isots(_T10_KILL_TS),
                             "key_hint": "HzPw", "line": "Budget has been exceeded"},
                            {"kind": "launch", "tk": "tk3", "successor": "succdead-2222",
                             "route": "terminal"}])
d = proj_with([("succdead-2222.jsonl", KILL_TS, int(_T10_KILL_TS))])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"),
                                "session_id": "NEW", "source": "startup"}))
o = json.loads(out)
banner = o.get("systemMessage", "")
ctx = o.get("hookSpecificOutput", {}).get("additionalContext", "")
check("lineage" in banner.lower() and "src-2121"[:8] in banner,
      "test_successor_notice_names_lineage: a dead successor's notice names its lineage")
check("src-2121"[:8] in ctx, "test_successor_notice_names_lineage: the lineage reaches additionalContext too")

# --- M5 review hardening (findings triaged 2026-12-07; each binds via its mutation) ---------
print("\n== Task 10 M5: hardening from the QC dispatch ==")

# (M5-1a) idle_since must DISCRIMINATE — the RED proof for the reviewer's mutation
# (idle_since -> `return True`): a resumed session whose transcript carries assistant
# work timestamped AFTER its new process started is NOT idle. Bound at the FUNCTION
# level, which is the only level where idle_since decides (see M5-1b).
# (M5-1b) surface pin, honestly labelled: with a double kill the detector's kill time is
# the LATEST kill (kill+3600), which postdates the resume — so the resumed_after_kill
# gate (not idle_since) excludes a resumed session that produced a reply and was walled
# again from resumed_idle. That is the required behaviour ("shown until the session
# produces a reply"), pinned here under its true mechanism.
clear_reg()
d = proj_with([("sidworked-2424.jsonl",
                KILL_TS + [dict(A("back to work"), uuid="u-new-9",
                                timestamp=_isots(_T10_KILL_TS + 1800)),
                           dict(AS_(KILL429, 429), uuid="u-new-10",
                                timestamp=_isots(_T10_KILL_TS + 3600))],
                int(_T10_KILL_TS))])
_real_ps = detect._ps_start_matches
try:
    detect.__dict__["_ps_start_matches"] = lambda pid, ms: True   # in-process acceleration only
    _t10_reg("sidworked-2424", int((_T10_KILL_TS + 60) * 1000))   # resumed 59 min ago
    wpath = os.path.join(d, "sidworked-2424.jsonl")
    check(detect.idle_since(wpath, (_T10_KILL_TS + 60) * 1000) is False,
          "M5: a resumed session with assistant work after the resume is NOT idle")
    check(detect._resumed_idle_sessions(d) == [],
          "M5: a resumed session that replied and was walled again is not side-noted "
          "(excluded by the latest-kill gate, as required)")
finally:
    detect.__dict__["_ps_start_matches"] = _real_ps

# (M5-2) the marked route is suppressed in the HOOK notice too, not only in the CLI list.
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
d = proj_with([("markedonly-2525.jsonl", KILL_TS, int(_T10_KILL_TS))])
out, _, rc = launch(["mark-picked-up", "markedonly-2525", "--by", "someone-else"])
check(rc == 0, "M5: mark written for the hook-suppression check")
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"),
                                "session_id": "NEW", "source": "startup"}))
check(out.strip() == "",
      "M5: a marked session is suppressed in the HOOK notice too (no resume banner fires)")

# (M5-3) picked_up_by checks its four sources in the DECLARED order:
# resumed > marked > continued > takeover. Fixtures with TWO simultaneous signals.
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
_t10_journal("rootP-2626", [{"kind": "wall", "sid": "both-2727", "ts": _isots(_T10_KILL_TS)},
                            {"kind": "launch", "tk": "tk9", "successor": "succ-2828",
                             "route": "terminal"}])
d = proj_with([("both-2727.jsonl", KILL_TS, int(_T10_KILL_TS))])
out, _, rc = launch(["mark-picked-up", "both-2727", "--by", "picker-2929"])
check(rc == 0 and detect.picked_up_by(os.path.join(d, "both-2727.jsonl"), d, REG)
      == ("picker-2929", "marked"),
      "M5: the marks file outranks the journal (marks before takeover in the declared order)")
clear_reg()
os.environ["FA_TAKEOVER_DIR"] = os.environ["FA_TAKEOVER_DIR"]  # journal still present
d = proj_with([("both-3030.jsonl", KILL_TS, int(_T10_KILL_TS))])
_t10_reg("both-3030", _T10_LIVE_MS)
out, _, rc = launch(["mark-picked-up", "both-3030", "--by", "picker-3131"])
_t10_journal("rootP-2626", [{"kind": "wall", "sid": "both-3030", "ts": _isots(_T10_KILL_TS)},
                            {"kind": "launch", "tk": "tk9", "successor": "succ-2828",
                             "route": "terminal"}])
check(detect.picked_up_by(os.path.join(d, "both-3030.jsonl"), d, REG) == ("both-3030", "resumed"),
      "M5: a live resume outranks the marks file (resumed first in the declared order)")

# (M5-4) fail-open on corrupt state: a corrupt marks file and a garbage journal line
# must never crash a surface — fail open per the hook contract.
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
with open(os.path.join(os.environ["RESUME_INTERRUPTED_STATE_DIR"], "picked-up.json"), "w") as fh:
    fh.write("{corrupt json")
d = proj_with([("bare2-3232.jsonl", KILL_TS, int(_T10_KILL_TS))])
out, err, rc = launch(["list", "--dir", d])
check(rc == 0 and "RECOMMENDED" in out,
      "M5: a corrupt marks file fails open (the session is still offered, no crash)")
jd = _t10_journal("rootG-3333", [])
with open(os.path.join(jd, "rootG-3333.jsonl"), "a") as fh:
    fh.write("{garbage line\n")
    fh.write(json.dumps({"kind": "wall", "sid": "gj-3434", "ts": _isots(_T10_KILL_TS)}) + "\n")
    fh.write(json.dumps({"kind": "launch", "tk": "t", "successor": "gs-3535", "route": "t"}) + "\n")
d = proj_with([("gj-3434.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "gj-3434.jsonl"), d, REG) == ("gs-3535", "takeover"),
      "M5: a garbage journal line is skipped; valid events still bind (never blocks)")

# (M5-5) a dead pid is never a resume, whatever its startedAt says.
clear_reg()
reg_entry("t10-deadpid.json", {"pid": 999999, "sessionId": "sidresumed-1111",
                               "startedAt": _T10_NOW_MS})
check(detect.resumed_after_kill("sidresumed-1111", _T10_KILL_DT, REG) is False,
      "M5: a dead pid with startedAt after the kill is still not a resume")

# (M5-6) usage errors: mark-picked-up without --by is a loud usage error, exit 2.
out, err, rc = launch(["mark-picked-up", "some-sid"])
check(rc == 2 and "--by" in err,
      "M5: mark-picked-up without --by is a loud usage error, exit 2")

# --- Final-review fix pass (2026-12-07): each check RED before its fix ----------------------
print("\n== Task 10 FR: final-review findings ==")

# (FR-1) FA_TAKEOVER_DIR means the TAKEOVER ROOT (producer semantics — free-agents
# fa_lineage.journal_path writes <root>/lineage/<sid>.jsonl). The reader appends
# lineage/ under the override; a bare lineage dir still works as a fallback.
clear_reg()
jd_root = tempfile.mkdtemp()
os.makedirs(os.path.join(jd_root, "lineage"))
os.environ["FA_TAKEOVER_DIR"] = jd_root
with open(os.path.join(jd_root, "lineage", "rootQ-3636.jsonl"), "w") as fh:
    fh.write(json.dumps({"kind": "wall", "sid": "prod-3737", "ts": _isots(_T10_KILL_TS)}) + "\n")
    fh.write(json.dumps({"kind": "launch", "tk": "tkQ", "successor": "psucc-3838",
                         "route": "terminal"}) + "\n")
d = proj_with([("prod-3737.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "prod-3737.jsonl"), d, REG) == ("psucc-3838", "takeover"),
      "FR: FA_TAKEOVER_DIR is the takeover ROOT — <root>/lineage/*.jsonl is read (producer shape)")

# (FR-3-setup asserted in test_marked_but_picker_interrupted...: the HOOK label check above)

# (FR-4) the side note appears even when the orphaned-queued-notes notice wins
# (Review Focus 5: MUST appear ONCE — never zero surfacings).
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
os.environ["FA_TAKEOVER_DIR"] = os.path.join(tempfile.mkdtemp(), "absent")
d = proj_with([("clean-3939.jsonl", CLEAN, int(_T10_KILL_TS - 3600)),
               ("probe-4040.jsonl", PROBE_WITH_NOTE, int(_T10_KILL_TS - 1800)),
               ("sididle-4142.jsonl", KILL_TS, int(_T10_KILL_TS - 7200))])
_t10_reg("sididle-4142", _T10_LIVE_MS)
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"),
                                "session_id": "NEW", "source": "startup"}))
banner = json.loads(out).get("systemMessage", "")
check("QUEUED NOTES" in banner and "manually fixed a bug" in banner,
      "FR: the orphaned-queued-notes notice still fires")
check("has done nothing since" in banner,
      "FR: the side note is folded into the orphaned-notice turn (never zero surfacings)")

# (FR-5) the lineage notice names the REAL cause (reason-aware, not an assumed limit).
clear_reg()
_t10_journal("rootC-4646", [{"kind": "wall", "sid": "cdsrc-4747", "ts": _isots(_T10_KILL_TS)},
                            {"kind": "launch", "tk": "tkC", "successor": "cdsucc-4848",
                             "route": "terminal"}])
DROP_TS = [dict(U("do it"), timestamp=_isots(_T10_KILL_TS - 60)),
           dict(A("working"), timestamp=_isots(_T10_KILL_TS)),
           dict(AS_(DROP), timestamp=_isots(_T10_KILL_TS)),
           dict(LP("do it"), timestamp=_isots(_T10_KILL_TS))]
d = proj_with([("cdsrc-4747.jsonl", DROP_TS, int(_T10_KILL_TS))])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"),
                                "session_id": "NEW", "source": "startup"}))
banner = json.loads(out).get("systemMessage", "")
check("lost its connection" in banner and "usage/API limit" not in banner,
      "FR: the lineage notice names the real cause (connection-drop, not assumed limit)")

# (FR-8) the continued route sits BELOW marked in the declared order.
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
d = proj_with([("cm-4343.jsonl", KILL_TS, int(_T10_KILL_TS - 1800))])
fork = os.path.join(d, "cmfork-4444.jsonl")
with open(fork, "w") as fh:
    fh.write(json.dumps(dict(U("x"), uuid="u-old-3")) + "\n")
os.utime(fork, (time.time() - 30, time.time() - 30))
out, _, rc = launch(["mark-picked-up", "cm-4343", "--by", "cmmark-4545"])
check(rc == 0 and detect.picked_up_by(os.path.join(d, "cm-4343.jsonl"), d, REG)
      == ("cmmark-4545", "marked"),
      "FR: the marks file outranks the uuid-continuation (marked before continued)")

# --- --help pins the new surface ------------------------------------------------------------
check("mark-picked-up" in launch(["--help"])[0], "--help documents mark-picked-up")

# --- Task 10 env cleanup ----------------------------------------------------------------------
clear_reg()
for k, v in (("XDG_STATE_HOME", _T10_XDG), ("RESUME_INTERRUPTED_STATE_DIR", _T10_STATE),
             ("FA_TAKEOVER_DIR", _T10_FA),
             ("RESUME_INTERRUPTED_RESET_UTC_HOUR", _T10_RESET_H),
             ("RESUME_INTERRUPTED_RESET_PROPAGATION_MIN", _T10_RESET_P)):
    if v is None:
        os.environ.pop(k, None)
    else:
        os.environ[k] = v
for k, v in (("FA_TAKEOVER_DIR", _T_SAVE_FA), ("RESUME_INTERRUPTED_STATE_DIR", _T_SAVE_STATE),
             ("RESUME_INTERRUPTED_PROJECTS_ROOT", _T_SAVE_PROOT),
             ("RESUME_INTERRUPTED_SESSIONS_DIR", _T_SAVE_SESS)):
    if v is None:
        os.environ.pop(k, None)
    else:
        os.environ[k] = v

# ==============================================================================
# 0.9.1 hardening — the /code-review max candidate claims, verified inline by the
# integrator after every paid verify-agent stalled on the exhausted budget.
# Each check is RED before its fix.
# ==============================================================================
print("\n== 0.9.1 hardening: crash-proofing and contract fixes ==")

# (a) a marks file whose VALUES are not dicts must not crash the CLI
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
with open(os.path.join(os.environ["RESUME_INTERRUPTED_STATE_DIR"], "picked-up.json"), "w") as fh:
    json.dump({"badval": "just-a-string", "badlist": [1, 2]}, fh)
d = proj_with([("crashy-5050.jsonl", KILL_TS, int(_T10_KILL_TS))])
out, err, rc = launch(["list", "--dir", d])
check(rc == 0 and "RECOMMENDED" in out,
      "hardening: marks values that are not dicts fail open, never crash the CLI")

# (b) a journal line that is valid JSON but not an object must not crash the readers
jd = _t10_journal("rootJ-5151", [])
with open(os.path.join(jd, "rootJ-5151.jsonl"), "a") as fh:
    fh.write(json.dumps([1, 2]) + "\n")
    fh.write(json.dumps("string-line") + "\n")
    fh.write(json.dumps({"kind": "wall", "sid": "jobj-5252", "ts": _isots(_T10_KILL_TS)}) + "\n")
    fh.write(json.dumps({"kind": "launch", "tk": "t", "successor": "jsucc-5353",
                         "route": "terminal"}) + "\n")
d = proj_with([("jobj-5252.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "jobj-5252.jsonl"), d, REG) == ("jsucc-5353", "takeover"),
      "hardening: valid-JSON non-object journal lines are skipped; dict events still bind")

# (c) idle_since must tolerate a record whose message is null
p = session([dict(U("go")), {"type": "assistant", "message": None},
             dict(AS_(KILL429, 429))])
try:
    r = detect.idle_since(p, _T10_NOW_MS)
    check(r is True, "hardening: idle_since tolerates a null message record (no raise)")
except AttributeError:
    check(False, "hardening: idle_since raised on a null message record")

# (d) a by_sid containing glob metacharacters must match literally
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
d = proj_with([("globold-5454.jsonl", KILL_TS, int(_T10_KILL_TS - 1800))])
with open(os.path.join(d, "weird[1].jsonl"), "w") as fh:
    for r in STALL:
        fh.write(json.dumps(r) + "\n")
os.utime(os.path.join(d, "weird[1].jsonl"), (time.time() - 30, time.time() - 30))
out, err, rc = launch(["mark-picked-up", "globold-5454", "--by", "weird[1]"])
check(rc == 0, "hardening: mark-picked-up accepts a by_sid with glob metacharacters")
out, _, _ = launch(["list", "--dir", d])
check("continuing" in out,
      "hardening: the picker-upper row still gets its continuing label (glob-escaped lookup)")

# (e) the "N other unanswered prompts" count must exclude picked-up sessions
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
d = proj_with([("cand-5656.jsonl", STALL, int(_T10_KILL_TS - 30)),
               ("markedold-5757.jsonl", KILL_TS, int(_T10_KILL_TS))])
out, _, rc = launch(["mark-picked-up", "markedold-5757", "--by", "cand-5656"])
out = run([], stdin=json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"),
                                "session_id": "NEW", "source": "startup"}))
o = json.loads(out)
banner = o.get("systemMessage", "")
ctx = o.get("hookSpecificOutput", {}).get("additionalContext", "")
check("other unanswered" not in banner and "other unanswered" not in ctx,
      "hardening: picked-up sessions are excluded from the 'N other' count (banner AND context)")

# (f) an invalid FA_TAKEOVER_DIR must warn on stderr, never silently skip
os.environ["FA_TAKEOVER_DIR"] = os.path.join(tempfile.mkdtemp(), "nope")
d = proj_with([("warn-5858.jsonl", KILL_TS, int(_T10_KILL_TS))])
out, err, rc = launch(["list", "--dir", d])
check("FA_TAKEOVER_DIR" in err,
      "hardening: an invalid FA_TAKEOVER_DIR override warns on stderr (never silent)")

# (g) the module docstring no longer claims unqualified read-only
_src = open(SCRIPT).read()
check("Read-only throughout" not in _src.split('"""')[1],
      "hardening: the module docstring no longer claims unqualified read-only")
check("Read-only except `mark-picked-up`" in _src,
      "hardening: CLI_USAGE states the one writable exception")

# --- stale-takeover suppression (waypoint resume-interrupted-stale, 2026-12-13) ---------
# Real case: d2736f10 was taken over three times; the detector returned the FIRST
# wall->launch pair (dead successor 42b0315d) instead of the newest (live 07358ddf),
# and never checked whether the source kept working after the takeover.
print("\n== stale takeover suppression (resume-interrupted-stale) ==")


def _tk_root_with_journal(root_sid, events):
    root = tempfile.mkdtemp()
    os.makedirs(os.path.join(root, "lineage"))
    os.environ["FA_TAKEOVER_DIR"] = root
    with open(os.path.join(root, "lineage", root_sid + ".jsonl"), "w") as fh:
        for ev in events:
            fh.write(json.dumps(ev) + "\n")
    return root


def _tk_pkg(root, tk_id, src_sid, created_at, succ=None, superseded_by=None):
    d = os.path.join(root, tk_id)
    os.makedirs(d, exist_ok=True)
    man = {"source": {"session_id": src_sid}}
    if created_at:
        man["created_at"] = created_at
    with open(os.path.join(d, "manifest.json"), "w") as fh:
        fh.write(json.dumps(man))
    if succ:
        with open(os.path.join(d, "launch.json"), "w") as fh:
            fh.write(json.dumps({"successor_session_id": succ, "launched_at": created_at}))
    if superseded_by:
        with open(os.path.join(d, "SUPERSEDED"), "w") as fh:
            fh.write(superseded_by + "\n")
    return d


# (1) the NEWEST wall->launch pair wins, not the first
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
T0 = _T10_KILL_TS - 7200
_tk_root_with_journal("rootN-6001", [
    {"kind": "wall", "sid": "multi-6002", "ts": _isots(T0), "tk": "tk-old", "line": 100},
    {"kind": "launch", "tk": "tk-old", "successor": "succ-old-6003", "ts": _isots(T0 + 60)},
    {"kind": "wall", "sid": "multi-6002", "ts": _isots(_T10_KILL_TS - 60), "tk": "tk-new", "line": 200},
    {"kind": "launch", "tk": "tk-new", "successor": "succ-new-6004", "ts": _isots(_T10_KILL_TS)},
])
d = proj_with([("multi-6002.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "multi-6002.jsonl"), d, REG) == ("succ-new-6004", "takeover"),
      "stale: NEWEST wall->launch pair wins, not the first")

# (2) source activity AFTER the newest wall unsuppresses (offered as a candidate)
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
W = _T10_KILL_TS - 600
_tk_root_with_journal("rootS-6101", [
    {"kind": "wall", "sid": "rev-6102", "ts": _isots(W), "tk": "tk-r", "line": 50},
    {"kind": "launch", "tk": "tk-r", "successor": "succ-r-6103", "ts": _isots(W + 60)},
])
revive = [dict(U("do it"), timestamp=_isots(W - 120), uuid="r-1"),
          dict(A("working"), timestamp=_isots(W - 60), uuid="r-2"),
          dict(AS_(KILL429, 429), timestamp=_isots(W), uuid="r-3"),
          dict(U("back again"), timestamp=_isots(W + 120), uuid="r-4"),
          dict(A("still here"), timestamp=_isots(W + 180), uuid="r-5"),
          dict(AS_(KILL429, 429), timestamp=_isots(W + 240), uuid="r-6"),
          dict(LP("back again"), timestamp=_isots(W + 240))]
d = proj_with([("rev-6102.jsonl", revive, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "rev-6102.jsonl"), d, REG) is None,
      "stale: source activity after the newest wall unsuppresses")
doc = json.loads(launch(["list", "--dir", d, "--json"])[0])
row = [i for i in doc["items"] if i["session_id"] == "rev-6102"]
check(len(row) == 1 and not row[0].get("picked_up_by"),
      "stale: unsuppressed session appears in --json with no picked_up_by")

# (3) trailing kill/tool_result records after the wall do NOT unsuppress (2146->2151 shape)
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
W3 = _T10_KILL_TS - 600
_tk_root_with_journal("rootD-6201", [
    {"kind": "wall", "sid": "death-6202", "ts": _isots(W3), "tk": "tk-d", "line": 100},
    {"kind": "launch", "tk": "tk-d", "successor": "succ-d-6203", "ts": _isots(W3 + 60)},
])
death = [dict(U("do it"), timestamp=_isots(W3 - 120), uuid="d-1"),
         dict(A("working"), timestamp=_isots(W3 - 60), uuid="d-2"),
         dict(AS_(KILL429, 429), timestamp=_isots(W3), uuid="d-3"),
         {"type": "user", "timestamp": _isots(W3 + 5), "uuid": "d-4",
          "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": "ok"}]}},
         dict(AS_(KILL429, 429), timestamp=_isots(W3 + 10), uuid="d-5"),
         dict(LP("do it"), timestamp=_isots(W3 + 10))]
d = proj_with([("death-6202.jsonl", death, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "death-6202.jsonl"), d, REG) == ("succ-d-6203", "takeover"),
      "stale: trailing kill/tool_result records after the wall do NOT unsuppress")

# (4) a SUPERSEDED takeover dir yields to the chain tip's launched successor
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
W4 = _T10_KILL_TS - 600
root = _tk_root_with_journal("rootC-6301", [
    {"kind": "wall", "sid": "chain-6302", "ts": _isots(W4), "tk": "tk-A", "line": 10},
    {"kind": "launch", "tk": "tk-A", "successor": "succ-A-6303", "ts": _isots(W4 + 60)},
])
_tk_pkg(root, "tk-A", "chain-6302", _isots(W4), succ="succ-A-6303", superseded_by="tk-B")
_tk_pkg(root, "tk-B", "chain-6302", _isots(_T10_KILL_TS - 30), succ="succ-B-6304")
d = proj_with([("chain-6302.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "chain-6302.jsonl"), d, REG) == ("succ-B-6304", "takeover"),
      "stale: SUPERSEDED chain tip's launched successor wins")

# (5) a launched takeover PACKAGE binds even when the journal has no launch event
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootP-6401", [])
_tk_pkg(root, "tk-Z", "pkgonly-6402", _isots(_T10_KILL_TS - 30), succ="succ-Z-6403")
d = proj_with([("pkgonly-6402.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "pkgonly-6402.jsonl"), d, REG) == ("succ-Z-6403", "takeover"),
      "stale: launched takeover package binds without a journal launch event")

# (6) interleaved multi-session journal: a launch pairs with ITS OWN wall (by tk)
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
_tk_root_with_journal("rootI-6501", [
    {"kind": "wall", "sid": "sessA-6502", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-A", "line": 10},
    {"kind": "wall", "sid": "sessB-6503", "ts": _isots(_T10_KILL_TS - 10), "tk": "tk-B", "line": 20},
    {"kind": "launch", "tk": "tk-A", "successor": "succA-6504", "ts": _isots(_T10_KILL_TS)},
    {"kind": "launch", "tk": "tk-B", "successor": "succB-6505", "ts": _isots(_T10_KILL_TS + 30)},
])
d = proj_with([("sessA-6502.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "sessA-6502.jsonl"), d, REG) == ("succA-6504", "takeover"),
      "stale: a launch pairs with its own wall (tk), not the last wall seen")

# (7) revival by a USER PROMPT alone (no assistant reply) still unsuppresses
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
W7 = _T10_KILL_TS - 600
_tk_root_with_journal("rootU-6601", [
    {"kind": "wall", "sid": "urev-6602", "ts": _isots(W7), "tk": "tk-u", "line": 50},
    {"kind": "launch", "tk": "tk-u", "successor": "succ-u-6603", "ts": _isots(W7 + 60)},
])
urev = [dict(U("do it"), timestamp=_isots(W7 - 120), uuid="u-1"),
        dict(A("working"), timestamp=_isots(W7 - 60), uuid="u-2"),
        dict(AS_(KILL429, 429), timestamp=_isots(W7), uuid="u-3"),
        dict(U("am I revived?"), timestamp=_isots(W7 + 120), uuid="u-4"),
        dict(LP("am I revived?"), timestamp=_isots(W7 + 120))]
d = proj_with([("urev-6602.jsonl", urev, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "urev-6602.jsonl"), d, REG) is None,
      "stale: a post-wall user prompt alone unsuppresses")

# (8) a user record MIXING text + tool_result still counts as activity
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
W8 = _T10_KILL_TS - 600
_tk_root_with_journal("rootM-6701", [
    {"kind": "wall", "sid": "mix-6702", "ts": _isots(W8), "tk": "tk-m", "line": 50},
    {"kind": "launch", "tk": "tk-m", "successor": "succ-m-6703", "ts": _isots(W8 + 60)},
])
mix = [dict(U("do it"), timestamp=_isots(W8 - 120), uuid="m-1"),
       dict(A("working"), timestamp=_isots(W8 - 60), uuid="m-2"),
       dict(AS_(KILL429, 429), timestamp=_isots(W8), uuid="m-3"),
       {"type": "user", "timestamp": _isots(W8 + 120), "uuid": "m-4",
        "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "x", "content": "ok"},
            {"type": "text", "text": "still here"}]}},
       dict(LP("do it"), timestamp=_isots(W8 + 120))]
d = proj_with([("mix-6702.jsonl", mix, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "mix-6702.jsonl"), d, REG) is None,
      "stale: a user record mixing text + tool_result still counts as activity")

# (9) cross-session SUPERSEDED chain: the tip's successor wins even when its manifest names another source
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
W9 = _T10_KILL_TS - 600
root = _tk_root_with_journal("rootX-6801", [
    {"kind": "wall", "sid": "xs-6802", "ts": _isots(W9), "tk": "tk-A", "line": 10},
    {"kind": "launch", "tk": "tk-A", "successor": "succ-A-6803", "ts": _isots(W9 + 60)},
])
_tk_pkg(root, "tk-A", "xs-6802", _isots(W9), succ="succ-A-6803", superseded_by="tk-X")
_tk_pkg(root, "tk-X", "OTHER-6899", _isots(_T10_KILL_TS - 30), succ="succ-X-6804")
d = proj_with([("xs-6802.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "xs-6802.jsonl"), d, REG) == ("succ-X-6804", "takeover"),
      "stale: cross-session SUPERSEDED chain tip's launched successor wins")

# (10) package-only with no created_at: the package dir mtime is the staleness floor
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
W10 = _T10_KILL_TS - 600
root = _tk_root_with_journal("rootT-6901", [])
pd = _tk_pkg(root, "tk-M", "mt-6902", None, succ="succ-M-6903")
os.utime(pd, (W10, W10))
mrev = [dict(U("do it"), timestamp=_isots(W10 - 120), uuid="t-1"),
        dict(A("working"), timestamp=_isots(W10 - 60), uuid="t-2"),
        dict(AS_(KILL429, 429), timestamp=_isots(W10), uuid="t-3"),
        dict(U("revived"), timestamp=_isots(W10 + 120), uuid="t-4"),
        dict(LP("revived"), timestamp=_isots(W10 + 120))]
d = proj_with([("mt-6902.jsonl", mrev, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "mt-6902.jsonl"), d, REG) is None,
      "stale: package dir mtime floors staleness when manifest created_at is missing")

# (6b) same interleave, launches reversed: still succA (pins against FIFO mutants)
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
_tk_root_with_journal("rootI2-6506", [
    {"kind": "wall", "sid": "sessA-6502", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-A", "line": 10},
    {"kind": "wall", "sid": "sessB-6503", "ts": _isots(_T10_KILL_TS - 10), "tk": "tk-B", "line": 20},
    {"kind": "launch", "tk": "tk-B", "successor": "succB-6505", "ts": _isots(_T10_KILL_TS)},
    {"kind": "launch", "tk": "tk-A", "successor": "succA-6504", "ts": _isots(_T10_KILL_TS + 30)},
])
d = proj_with([("sessA-6502.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "sessA-6502.jsonl"), d, REG) == ("succA-6504", "takeover"),
      "stale: reversed launch order still pairs by tk (succA)")

# (6c) legacy tk-less wall + foreign tk launch: no hijack
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
_tk_root_with_journal("rootI3-6507", [
    {"kind": "wall", "sid": "legA-6508", "ts": _isots(_T10_KILL_TS - 30), "line": 10},
    {"kind": "wall", "sid": "sessB-6503", "ts": _isots(_T10_KILL_TS - 10), "tk": "tk-B", "line": 20},
    {"kind": "launch", "tk": "tk-B", "successor": "succB-6505", "ts": _isots(_T10_KILL_TS)},
    {"kind": "launch", "tk": "tk1", "successor": "succ-legA-6509", "ts": _isots(_T10_KILL_TS + 30)},
])
d = proj_with([("legA-6508.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "legA-6508.jsonl"), d, REG) == ("succ-legA-6509", "takeover"),
      "stale: a foreign tk launch does not hijack a legacy tk-less wall")

# (7b) string-content user record post-wall still counts as activity
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
W7b = _T10_KILL_TS - 600
_tk_root_with_journal("rootS2-6611", [
    {"kind": "wall", "sid": "str-6612", "ts": _isots(W7b), "tk": "tk-s", "line": 50},
    {"kind": "launch", "tk": "tk-s", "successor": "succ-s-6613", "ts": _isots(W7b + 60)},
])
srev = [dict(U("do it"), timestamp=_isots(W7b - 120), uuid="s-1"),
        dict(A("working"), timestamp=_isots(W7b - 60), uuid="s-2"),
        dict(AS_(KILL429, 429), timestamp=_isots(W7b), uuid="s-3"),
        {"type": "user", "timestamp": _isots(W7b + 120), "uuid": "s-4",
         "message": {"role": "user", "content": "revived as a plain string"}},
        dict(LP("revived"), timestamp=_isots(W7b + 120))]
d = proj_with([("str-6612.jsonl", srev, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "str-6612.jsonl"), d, REG) is None,
      "stale: a string-content user prompt post-wall unsuppresses")

# (9b) missing chain-tip dir falls back to the newest package for the sid
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
W9b = _T10_KILL_TS - 600
root = _tk_root_with_journal("rootX2-6901", [
    {"kind": "wall", "sid": "xs2-6902", "ts": _isots(W9b), "tk": "tk-GONE", "line": 10},
    {"kind": "launch", "tk": "tk-GONE", "successor": "succ-gone-6903", "ts": _isots(W9b + 60)},
])
_tk_pkg(root, "tk-C", "xs2-6902", _isots(_T10_KILL_TS - 30), succ="succ-C-6904")
d = proj_with([("xs2-6902.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "xs2-6902.jsonl"), d, REG) == ("succ-C-6904", "takeover"),
      "stale: a vanished chain-tip dir falls back to the newest package for the source")

# (11) trailing-slash FA_TAKEOVER_DIR at the lineage dir still resolves packages
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootT2-7001", [])
_tk_pkg(root, "tk-P", "tsl-7002", _isots(_T10_KILL_TS - 30), succ="succ-P-7003")
os.environ["FA_TAKEOVER_DIR"] = os.path.join(root, "lineage") + "/"
d = proj_with([("tsl-7002.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "tsl-7002.jsonl"), d, REG) == ("succ-P-7003", "takeover"),
      "stale: trailing-slash override still resolves the takeover root for packages")

# (6d) a consumed legacy wall does not pair with a second launch
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
_tk_root_with_journal("rootI4-6510", [
    {"kind": "wall", "sid": "legB-6511", "ts": _isots(_T10_KILL_TS - 30), "line": 10},
    {"kind": "launch", "tk": "tk1", "successor": "succ-legB-6512", "ts": _isots(_T10_KILL_TS)},
    {"kind": "launch", "tk": "tk2", "successor": "succ-WRONG-6513", "ts": _isots(_T10_KILL_TS + 30)},
])
d = proj_with([("legB-6511.jsonl", KILL_TS, int(_T10_KILL_TS))])
check(detect.picked_up_by(os.path.join(d, "legB-6511.jsonl"), d, REG) == ("succ-legB-6512", "takeover"),
      "stale: one legacy wall pairs with one launch (then is consumed)")

# ==============================================================================
# Task 1 (v0.10.4, plan docs/superpowers/plans/2026-12-13-handover-gap-specialization.md)
# takeover_outcome: none / stale / unlaunched / effective / failed (+ G15 grace)
# ==============================================================================

def _repin():
    """The appended v0.10.4 sections run after the file's global env-restore, so re-pin
    the isolation roots here (hook subprocesses inherit os.environ at run() time)."""
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = _PIN_ROOT
    os.environ["RESUME_INTERRUPTED_SESSIONS_DIR"] = REG


print("\n== Task 1 (v0.10.4): takeover_outcome classification ==")
_repin()
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
os.environ["RESUME_INTERRUPTED_SUCCESSOR_GRACE_S"] = "600"
os.environ.pop("RESUME_INTERRUPTED_WALL_GRACE_S", None)
STUB = [{"type": "system", "message": {"role": "system",
          "content": 'FREE_AGENTS_SESSION_IDENTITY_V1|{"session_kind":"free_api","session_id":"x"}'},
          "timestamp": _isots(_T10_KILL_TS)}]
OLD_MT = int(_T10_KILL_TS)            # ~1 h old: outside the 600 s successor grace
FRESH_MT = int(time.time() - 120)     # inside the grace


def _out(path, proj):
    """takeover_outcome when present; a MISSING tuple when absent so the RED run
    prints FAIL lines instead of crashing the whole battery."""
    fn = getattr(detect, "takeover_outcome", None)
    return fn(path, proj, REG) if fn is not None else ("MISSING", None, None)

# (1) failed handover — the real 4e8e3313 shape: launch journaled, successor is a
#     1-record identity stub, mtime old, registry knows it is not alive
root = _tk_root_with_journal("rootF-8001", [
    {"kind": "wall", "sid": "src-fail-8002", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-fail", "line": 50},
    {"kind": "launch", "tk": "tk-fail", "successor": "succ-stub-8003",
     "ts": _isots(_T10_KILL_TS - 29), "route": "nvidia-mistral-large4"},
])
_tk_pkg(root, "tk-fail", "src-fail-8002", _isots(_T10_KILL_TS - 30), succ="succ-stub-8003")
d = proj_with([("src-fail-8002.jsonl", KILL_TS, OLD_MT),
              ("succ-stub-8003.jsonl", STUB, OLD_MT)])
out = _out(os.path.join(d, "src-fail-8002.jsonl"), d)
check(out[0] == "failed" and out[1] == "succ-stub-8003" and out[2] == "tk-fail",
      "T1: launched successor with no work and old mtime -> failed (succ, tip returned)")
check(detect.picked_up_by(os.path.join(d, "src-fail-8002.jsonl"), d, REG) is None,
      "T1: a FAILED handover does not suppress the source (picked_up_by None)")

# (2) effective handover — successor transcript has real assistant work
root = _tk_root_with_journal("rootE-8101", [
    {"kind": "wall", "sid": "src-eff-8102", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-eff", "line": 50},
    {"kind": "launch", "tk": "tk-eff", "successor": "succ-work-8103",
     "ts": _isots(_T10_KILL_TS - 29), "route": "terminal"},
])
_tk_pkg(root, "tk-eff", "src-eff-8102", _isots(_T10_KILL_TS - 30), succ="succ-work-8103")
WORK_SUCC = [dict(U("continue"), timestamp=_isots(_T10_KILL_TS - 20), uuid="w-1"),
             dict(A("working on it"), timestamp=_isots(_T10_KILL_TS - 10), uuid="w-2"),
             dict(LP("continue"), timestamp=_isots(_T10_KILL_TS))]
d = proj_with([("src-eff-8102.jsonl", KILL_TS, OLD_MT),
              ("succ-work-8103.jsonl", WORK_SUCC, OLD_MT)])
out = _out(os.path.join(d, "src-eff-8102.jsonl"), d)
check(out[0] == "effective" and out[1] == "succ-work-8103",
      "T1: successor with real work -> effective")
check(detect.picked_up_by(os.path.join(d, "src-eff-8102.jsonl"), d, REG) == ("succ-work-8103", "takeover"),
      "T1: an EFFECTIVE takeover still suppresses the source (regression guard RF1)")

# (3) fresh stub is PROVISIONAL — inside the grace it is not yet "failed"
root = _tk_root_with_journal("rootG-8201", [
    {"kind": "wall", "sid": "src-grace-8202", "ts": _isots(time.time() - 60), "tk": "tk-g", "line": 50},
    {"kind": "launch", "tk": "tk-g", "successor": "succ-fresh-8203",
     "ts": _isots(time.time() - 59), "route": "terminal"},
])
_tk_pkg(root, "tk-g", "src-grace-8202", _isots(time.time() - 60), succ="succ-fresh-8203")
NOWKILL = [dict(U("go"), timestamp=_isots(time.time() - 300), uuid="g-1"),
           dict(A("working"), timestamp=_isots(time.time() - 240), uuid="g-2"),
           dict(AS_(KILL429, 429), timestamp=_isots(time.time() - 60), uuid="g-3"),
           dict(LP("go"), timestamp=_isots(time.time() - 60))]
d = proj_with([("src-grace-8202.jsonl", NOWKILL, FRESH_MT),
              ("succ-fresh-8203.jsonl", STUB, FRESH_MT)])
out = _out(os.path.join(d, "src-grace-8202.jsonl"), d)
check(out[0] == "effective",
      "T1: successor stub inside RESUME_INTERRUPTED_SUCCESSOR_GRACE_S is provisionally effective, not failed")

# (4) aborted launch (chain-tip launch.json window "none") -> unlaunched, never failed/effective
root = _tk_root_with_journal("rootA-8301", [
    {"kind": "wall", "sid": "src-abort-8302", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-a", "line": 50},
])
tkdir = _tk_pkg(root, "tk-a", "src-abort-8302", _isots(_T10_KILL_TS - 30))
with open(os.path.join(tkdir, "launch.json"), "w") as fh:
    fh.write(json.dumps({"window": "none", "launched_at": _isots(_T10_KILL_TS - 29)}))
d = proj_with([("src-abort-8302.jsonl", KILL_TS, OLD_MT)])
out = _out(os.path.join(d, "src-abort-8302.jsonl"), d)
check(out[0] == "unlaunched" and out[1] is None,
      "T1: chain-tip launch.json window none -> unlaunched (succ None), source unsuppressed")
check(detect.picked_up_by(os.path.join(d, "src-abort-8302.jsonl"), d, REG) is None,
      "T1: unlaunched does not suppress the source")

# (5) set-but-invalid grace env aborts LOUDLY (never a silent default)
root = _tk_root_with_journal("rootV-8401", [
    {"kind": "wall", "sid": "src-v-8402", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-v", "line": 50},
    {"kind": "launch", "tk": "tk-v", "successor": "succ-v-8403", "ts": _isots(_T10_KILL_TS - 29)},
])
d = proj_with([("src-v-8402.jsonl", KILL_TS, OLD_MT)])
os.environ["RESUME_INTERRUPTED_SUCCESSOR_GRACE_S"] = "abc"
_fn = getattr(detect, "takeover_outcome", None)
try:
    if _fn is None:
        check(False, "T1: invalid RESUME_INTERRUPTED_SUCCESSOR_GRACE_S raises (loud, not silent)")
    else:
        _fn(os.path.join(d, "src-v-8402.jsonl"), d, REG)
        check(False, "T1: invalid RESUME_INTERRUPTED_SUCCESSOR_GRACE_S raises (loud, not silent)")
except ValueError as e:
    check("RESUME_INTERRUPTED_SUCCESSOR_GRACE_S" in str(e),
          "T1: invalid RESUME_INTERRUPTED_SUCCESSOR_GRACE_S raises naming the var")
finally:
    os.environ["RESUME_INTERRUPTED_SUCCESSOR_GRACE_S"] = "600"

# (6) no wall evidence at all -> none
root = _tk_root_with_journal("rootN-8501", [])
d = proj_with([("src-none-8502.jsonl", KILL_TS, OLD_MT)])
check(_out(os.path.join(d, "src-none-8502.jsonl"), d)[0] == "none",
      "T1: no journal evidence -> none")

print("\n== Task 1 (v0.10.4): three-state notice on the HOOK path ==")
def HOOKIN(d):
    return json.dumps({"transcript_path": os.path.join(d, "NEW.jsonl"),
                       "session_id": "NEW", "source": "startup"})

# (7) failed handover -> never-started wording + FULL-sid resume line via _emit_auto
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootH-8601", [
    {"kind": "wall", "sid": "src-hfail-8602", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-hf", "line": 50},
    {"kind": "launch", "tk": "tk-hf", "successor": "succ-hstub-8603",
     "ts": _isots(_T10_KILL_TS - 29), "route": "nvidia-mistral-large4"},
])
_tk_pkg(root, "tk-hf", "src-hfail-8602", _isots(_T10_KILL_TS - 30), succ="succ-hstub-8603")
d = proj_with([("src-hfail-8602.jsonl", KILL_TS, OLD_MT),
              ("succ-hstub-8603.jsonl", STUB, OLD_MT)])
out = run([], stdin=HOOKIN(d))
o = json.loads(out) if out.strip() else {}
banner = o.get("systemMessage", "")
ctx = o.get("hookSpecificOutput", {}).get("additionalContext", "")
check("never did anything" in banner or "never started" in banner,
      "T1 hook: failed handover renders the never-started wording")
check("claude --resume src-hfail-8602" in banner,
      "T1 hook: the resume command carries the FULL session id")
check("likely the better move" not in banner and "likely the better move" not in ctx,
      "T1 hook: 'likely the better move' is gone from the failed branch")

# (8) alive driver -> ALIVE-and-driving, no resume offer
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootH-8701", [
    {"kind": "wall", "sid": "src-halive-8702", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-ha", "line": 50},
    {"kind": "launch", "tk": "tk-ha", "successor": "succ-alive-8703",
     "ts": _isots(_T10_KILL_TS - 29), "route": "terminal"},
])
_tk_pkg(root, "tk-ha", "src-halive-8702", _isots(_T10_KILL_TS - 30), succ="succ-alive-8703")
_reg_live_pid1("succ-alive-8703")   # live process (stable start across a long suite run)
d = proj_with([("src-halive-8702.jsonl", KILL_TS, OLD_MT),
              ("succ-alive-8703.jsonl", WORK_SUCC, int(time.time()))])
out = run([], stdin=HOOKIN(d))
o = json.loads(out) if out.strip() else {}
banner = o.get("systemMessage", "")
check("ALIVE and driving" in banner and "succ-alive-8703"[:8] in banner,
            "T1 hook: live driver -> ALIVE-and-driving notice naming the driver")
check('Say "continue" to resume' not in banner and "claude --resume" not in banner
      and "Cross-project" not in banner,
      "T1 hook: live driver -> the killed session is NOT offered for resume (and no foreign-gap line leaks)")

# (9) ended after work -> lead with the successor + full-sid resume command
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootH-8801", [
    {"kind": "wall", "sid": "src-hend-8802", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-he", "line": 50},
    {"kind": "launch", "tk": "tk-he", "successor": "succ-hend-8803",
     "ts": _isots(_T10_KILL_TS - 29), "route": "terminal"},
])
_tk_pkg(root, "tk-he", "src-hend-8802", _isots(_T10_KILL_TS - 30), succ="succ-hend-8803")
d = proj_with([("src-hend-8802.jsonl", KILL_TS, OLD_MT),
              ("succ-hend-8803.jsonl", with_ep(KILL_TS, "sdk-cli"), int(time.time()))])
out = run([], stdin=HOOKIN(d))
o = json.loads(out) if out.strip() else {}
banner = o.get("systemMessage", "")
check("ended after" in banner and "succ-hend-8803"[:8] in banner,
      "T1 hook: ended driver -> ended-after-work state names the successor")
check("claude --resume succ-hend-8803" in banner,
      "T1 hook: ended-after-work prints the successor's FULL sid in the resume command")

# (10) gate crack: a STALLED (non-terminal-kill) source with an effective takeover
#      still reaches the notice, with the transcript's own cause wording
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
STALL_SRC = [dict(U("first"), timestamp=_isots(_T10_KILL_TS - 120), uuid="s-1"),
             dict(A("done"), timestamp=_isots(_T10_KILL_TS - 60), uuid="s-2"),
             dict(U("one more thing"), timestamp=_isots(_T10_KILL_TS - 30), uuid="s-3"),
             dict(LP("one more thing"), timestamp=_isots(_T10_KILL_TS - 30))]
root = _tk_root_with_journal("rootH-8901", [
    {"kind": "wall", "sid": "src-stall-8902", "ts": _isots(_T10_KILL_TS - 20), "tk": "tk-hs", "line": 50},
    {"kind": "launch", "tk": "tk-hs", "successor": "succ-stall-8903",
     "ts": _isots(_T10_KILL_TS - 19), "route": "terminal"},
])
_tk_pkg(root, "tk-hs", "src-stall-8902", _isots(_T10_KILL_TS - 20), succ="succ-stall-8903")
d = proj_with([("src-stall-8902.jsonl", STALL_SRC, int(time.time())),
              ("succ-stall-8903.jsonl", WORK_SUCC, OLD_MT)])
out = run([], stdin=HOOKIN(d))
o = json.loads(out) if out.strip() else {}
banner = o.get("systemMessage", "")
ctx = o.get("hookSpecificOutput", {}).get("additionalContext", "")
check(bool(banner.strip()) and "unanswered prompt" in (banner + ctx),
      "T1 hook: stalled source with effective takeover still gets the notice, cause from its own reason")
check("usage/limit" not in ctx.lower() and "usage/limit" not in banner.lower(),
      "T1 hook: a stalled source is never called a usage/limit kill")

# (11) G12: multi-takeover journal -> context line names the count + current driver
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootH-9001", [
    {"kind": "wall", "sid": "src-multi-9002", "ts": _isots(_T10_KILL_TS - 7200), "tk": "tk-m-old", "line": 10},
    {"kind": "launch", "tk": "tk-m-old", "successor": "succ-m-old-9003", "ts": _isots(_T10_KILL_TS - 7100)},
    {"kind": "wall", "sid": "src-multi-9002", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-m-new", "line": 50},
    {"kind": "launch", "tk": "tk-m-new", "successor": "succ-m-new-9004", "ts": _isots(_T10_KILL_TS - 29)},
])
_tk_pkg(root, "tk-m-old", "src-multi-9002", _isots(_T10_KILL_TS - 7200), succ="succ-m-old-9003")
_tk_pkg(root, "tk-m-new", "src-multi-9002", _isots(_T10_KILL_TS - 30), succ="succ-m-new-9004")
_t10_reg("succ-m-new-9004", _T10_LIVE_MS)
d = proj_with([("src-multi-9002.jsonl", KILL_TS, OLD_MT),
              ("succ-m-new-9004.jsonl", WORK_SUCC, int(time.time()))])
out = run([], stdin=HOOKIN(d))
o = json.loads(out) if out.strip() else {}
banner = o.get("systemMessage", "")
ctx = o.get("hookSpecificOutput", {}).get("additionalContext", "")
check("other takeover" in (banner + ctx) and "succ-m-new-9004"[:8] in banner,
      "T1 hook: G12 multi-takeover journal -> count line + current driver named")

# (11b) a NEWER unlaunched wall that is still inside the wall grace must NOT flag
#       "unlaunched" (capture in progress) even when an older pair exists
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootH-9101b", [
    {"kind": "wall", "sid": "src-nw-9102b", "ts": _isots(_T10_KILL_TS - 7200), "tk": "tk-old-b", "line": 10},
    {"kind": "launch", "tk": "tk-old-b", "successor": "succ-old-b-9103b", "ts": _isots(_T10_KILL_TS - 7100)},
    {"kind": "wall", "sid": "src-nw-9102b", "ts": _isots(time.time() - 60), "tk": "tk-new-b", "line": 50},
])
_tk_pkg(root, "tk-old-b", "src-nw-9102b", _isots(_T10_KILL_TS - 7200), succ="succ-old-b-9103b")
d = proj_with([("src-nw-9102b.jsonl", KILL_TS, OLD_MT),
              ("succ-old-b-9103b.jsonl", WORK_SUCC, OLD_MT)])
out = _out(os.path.join(d, "src-nw-9102b.jsonl"), d)
check(out[0] != "unlaunched" and out[1] == "succ-old-b-9103b",
      "T1: newer unlaunched wall inside the wall grace -> NOT unlaunched (the source worked "
      "after the old floor, so its outcome is stale; the old pair/its successor are intact)")

# (12) a route:"resume" relaunch is worded as driver, never "successor"
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootH-9101", [
    {"kind": "wall", "sid": "src-rr-9102", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-rr", "line": 50},
    {"kind": "launch", "tk": "tk-rr", "successor": "succ-rr-9103",
     "ts": _isots(_T10_KILL_TS - 29), "route": "resume"},
])
_tk_pkg(root, "tk-rr", "src-rr-9102", _isots(_T10_KILL_TS - 30), succ="succ-rr-9103")
_t10_reg("succ-rr-9103", _T10_LIVE_MS)
d = proj_with([("src-rr-9102.jsonl", KILL_TS, OLD_MT),
              ("succ-rr-9103.jsonl", WORK_SUCC, int(time.time()))])
out = run([], stdin=HOOKIN(d))
o = json.loads(out) if out.strip() else {}
banner = o.get("systemMessage", "")
check("driver" in banner.lower() and "successor" not in banner.lower(),
      "T1 hook: route resume relaunch is worded as driver, never 'successor'")

# (12b) route:"resume" relaunch that ENDED: driver wording + work count + resume command
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootH-9201", [
    {"kind": "wall", "sid": "src-rr2-9202", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-rr2", "line": 50},
    {"kind": "launch", "tk": "tk-rr2", "successor": "succ-rr2-9203",
     "ts": _isots(_T10_KILL_TS - 29), "route": "resume"},
])
_tk_pkg(root, "tk-rr2", "src-rr2-9202", _isots(_T10_KILL_TS - 30), succ="succ-rr2-9203")
d = proj_with([("src-rr2-9202.jsonl", KILL_TS, OLD_MT),
              ("succ-rr2-9203.jsonl", with_ep(KILL_TS, "sdk-cli"), int(time.time()))])
out = run([], stdin=HOOKIN(d))
o = json.loads(out) if out.strip() else {}
banner = o.get("systemMessage", "")
check("driver" in banner.lower() and "successor" not in banner.lower()
      and "ended after" in banner and "claude --resume succ-rr2-9203" in banner,
      "T1 hook: ended route-resume driver -> driver wording + work count + full-sid resume command")

# ==============================================================================
# Task 2 (v0.10.4, plan): G6 /resume-invisible sessions — --include-picked-up +
# the FULL-sid `claude --resume <sid>` line in tail
# ==============================================================================
print("\n== Task 2 (v0.10.4): --include-picked-up + full-sid resume line ==")
_repin()
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
os.environ["RESUME_INTERRUPTED_SUCCESSOR_GRACE_S"] = "600"

# (1) a MARKED session: hidden by default, shown with --include-picked-up + pickup block
d = proj_with([("marked-list-9301.jsonl", KILL_TS, int(_T10_KILL_TS))])
launch(["mark-picked-up", "marked-list-9301", "--by", "picker-9302", "--dir", d])
out_def, _, rc_def = launch(["list", "--dir", d])
check("marked-list-9301" not in out_def,
      "T2: a marked session is hidden from the default text list")
out_inc, _, rc_inc = launch(["list", "--include-picked-up", "--dir", d])
check("marked-list-9301" in out_inc and "picker-9302"[:8] in out_inc
      and "claude --resume marked-list-9301" in out_inc,
      "T2: --include-picked-up shows it with its pickup block + full-sid resume command")
check("--include-picked-up" in launch(["help"])[0],
      "T2: --help documents --include-picked-up")

# (2) an EFFECTIVE takeover row is the second population: suppressed by default
root = _tk_root_with_journal("rootT2-9401", [
    {"kind": "wall", "sid": "src-tk-9402", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-t2", "line": 50},
    {"kind": "launch", "tk": "tk-t2", "successor": "succ-tk-9403", "ts": _isots(_T10_KILL_TS - 29)},
])
_tk_pkg(root, "tk-t2", "src-tk-9402", _isots(_T10_KILL_TS - 30), succ="succ-tk-9403")
d = proj_with([("src-tk-9402.jsonl", KILL_TS, OLD_MT),
              ("succ-tk-9403.jsonl", WORK_SUCC, OLD_MT)])
out_def, _, _ = launch(["list", "--dir", d])
check("src-tk-9402" not in out_def,
      "T2: an effectively taken-over session stays hidden from the default list")
out_inc, _, _ = launch(["list", "--include-picked-up", "--dir", d])
check("src-tk-9402" in out_inc and "takeover" in out_inc
      and "claude --resume src-tk-9402" in out_inc,
      "T2: --include-picked-up shows the effective-takeover row with its pickup block")
_doc_out = launch(["list", "--include-picked-up", "--dir", d, "--json"])[0]
doc = json.loads(_doc_out) if _doc_out.strip() else {"items": []}
rows = [i for i in doc["items"] if i["session_id"] == "src-tk-9402"]
check(len(rows) == 1 and rows[0]["picked_up_by"]["how"] == "takeover"
      and rows[0].get("takeover_outcome") == "effective",
      "T2: --json reports the takeover row with picked_up_by + takeover_outcome")

# (3) recency bound applies to the flag: a marked session older than the 14-day window
#     stays hidden even with --include-picked-up
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
OLDEST_MT = int(time.time() - 20 * 24 * 3600)
d_old = proj_with([("marked-old-9501.jsonl", KILL_TS, OLDEST_MT)])
launch(["mark-picked-up", "marked-old-9501", "--by", "picker-9502", "--dir", d_old])
out_old, _, _ = launch(["list", "--include-picked-up", "--dir", d_old])
check("marked-old-9501" not in out_old,
      "T2: recency bound — a marked session older than the 14-day window stays hidden")

# (4) tail prints the FULL-sid resume command (8-char row ids are not resume-able)
d = proj_with([("tail-sid-9601.jsonl", KILL_TS, int(_T10_KILL_TS))])
out_tail, _, rc_tail = launch(["tail", "tail-sid-9601", "--dir", d, "--no-audit"])
check("claude --resume tail-sid-9601" in out_tail,
      "T2: tail prints the full-sid claude --resume command")
out_tail_json = json.loads(launch(["tail", "tail-sid-9601", "--dir", d, "--json"])[0])
check(out_tail_json.get("session_id") == "tail-sid-9601",
      "T2: tail --json still carries the full session id")

# ==============================================================================
# Task 3 (v0.10.4, plan): G9 unlaunched — hook golden + chain-tip negatives
# Task 4 (v0.10.4, plan): G3 lineage-tip candidate + fork-behaviour documentation
# ==============================================================================
print("\n== Task 3/4 (v0.10.4): G9 unlaunched golden, chain-tip negatives, G3 candidate ==")
_repin()

# (T3-1) old wall with NO launch and NO package -> unlaunched -> _emit_auto line + resume
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootU-9701", [
    {"kind": "wall", "sid": "src-ul-9702", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-ul", "line": 50},
])
d = proj_with([("src-ul-9702.jsonl", KILL_TS, OLD_MT)])
out = run([], stdin=HOOKIN(d))
o = json.loads(out) if out.strip() else {}
banner = o.get("systemMessage", "")
check("no successor was ever launched" in banner and "claude --resume src-ul-9702" in banner,
      "T3 hook: unlaunched wall -> _emit_auto renders the unowned-work line + full-sid resume")

# (T3-2) older pair + newer OLD unlaunched wall, old successor still live at the chain
#        tip (not superseded, has successor) -> effective, NOT unlaunched
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootU-9801", [
    {"kind": "wall", "sid": "src-ul2-9802", "ts": _isots(_T10_KILL_TS - 7200), "tk": "tk-old2", "line": 10},
    {"kind": "launch", "tk": "tk-old2", "successor": "succ-old2-9803", "ts": _isots(_T10_KILL_TS - 7100)},
    {"kind": "wall", "sid": "src-ul2-9802", "ts": _isots(_T10_KILL_TS - 60), "tk": "tk-new2", "line": 50},
])
_tk_pkg(root, "tk-old2", "src-ul2-9802", _isots(_T10_KILL_TS - 7200), succ="succ-old2-9803")
_t10_reg("succ-old2-9803", _T10_LIVE_MS)
d = proj_with([("src-ul2-9802.jsonl", KILL_TS, OLD_MT),
              ("succ-old2-9803.jsonl", WORK_SUCC, OLD_MT)])
out = _out(os.path.join(d, "src-ul2-9802.jsonl"), d)
check(out[0] == "effective" and out[1] == "succ-old2-9803",
      "T3: newer wall is the active capture — the older pair's launch is obsolete, but the "
      "chain tip's still-driving successor restores the outcome as effective, not unlaunched")

# (T4-1) chain: dead successor that itself was interrupted IS the recommended row,
#        with the lineage label; the source appears in --json with its outcome
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootC-9901", [
    {"kind": "wall", "sid": "src-chain-9902", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-c", "line": 50},
    {"kind": "launch", "tk": "tk-c", "successor": "succ-chain-9903", "ts": _isots(_T10_KILL_TS - 29)},
])
_tk_pkg(root, "tk-c", "src-chain-9902", _isots(_T10_KILL_TS - 30), succ="succ-chain-9903")
SUCC_KILL = [dict(U("continue"), timestamp=_isots(_T10_KILL_TS - 20), uuid="c-1"),
             dict(A("working on the handoff"), timestamp=_isots(_T10_KILL_TS - 10), uuid="c-2"),
             dict(AS_(KILL429, 429), timestamp=_isots(_T10_KILL_TS), uuid="c-3"),
             dict(LP("continue"), timestamp=_isots(_T10_KILL_TS))]
d = proj_with([("src-chain-9902.jsonl", KILL_TS, OLD_MT),
              ("succ-chain-9903.jsonl", SUCC_KILL, int(time.time()))])
out = run([], stdin=HOOKIN(d))
o = json.loads(out) if out.strip() else {}
banner = o.get("systemMessage", "")
ctx = o.get("hookSpecificOutput", {}).get("additionalContext", "")
check("Takeover lineage" in banner and "src-chain-9902"[:8] in banner,
      "T4 hook: the dead successor is offered with its lineage label")
doc_out = launch(["list", "--include-picked-up", "--dir", d, "--json"])[0]
doc = json.loads(doc_out) if doc_out.strip() else {"items": []}
src_item = next((i for i in doc["items"] if i["session_id"] == "src-chain-9902"), None)
succ_item = next((i for i in doc["items"] if i["session_id"] == "succ-chain-9903"), None)
check(succ_item is not None and succ_item.get("recommended"),
      "T4: --json marks the dead successor as recommended")
check(src_item is not None and src_item.get("picked_up_by", {}).get("how") == "takeover"
      and src_item.get("takeover_outcome") == "effective",
      "T4: the source is listed with picked_up_by takeover + outcome effective")

# (T4-2) fork behaviour documented (PARKED item): a copied transcript sharing the tail
#        uuid counts as "continued" today — resumed-first ordering is the mitigation
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
d = proj_with([("src-fork-9951.jsonl", KILL_TS, OLD_MT)])
fork = os.path.join(d, "fork-9952.jsonl")
with open(fork, "w") as fh:
    for r in KILL_TS:
        fh.write(json.dumps(r) + "\n")
os.utime(fork, (int(time.time()), int(time.time())))
check(detect.picked_up_by(os.path.join(d, "src-fork-9951.jsonl"), d, REG) == ("fork-9952", "continued"),
      "T4: fork sharing the tail uuid reads as continued today (parked caveat documented)")

# ==============================================================================
# Tasks 5-7 (v0.10.4, plan): G7 stalled-driver note, G10/G11 hold+delta notes,
# G8-as-constraint bounded cross-project hook scan
# ==============================================================================
print("\n== Tasks 5-7 (v0.10.4): stalled driver / hold+delta notes / foreign gap scan ==")
_repin()
os.environ.pop("FA_HOLD_CAP_S", None)

def _note(fn_name, *a):
    fn = getattr(detect, fn_name, None)
    return fn(*a) if fn is not None else None

# (T5-1) effective takeover, driver alive but idle since its start past the grace -> note
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootS-10001", [
    {"kind": "wall", "sid": "src-stall-10002", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-s", "line": 50},
    {"kind": "launch", "tk": "tk-s", "successor": "drv-stall-10003", "ts": _isots(_T10_KILL_TS - 29)},
])
_tk_pkg(root, "tk-s", "src-stall-10002", _isots(_T10_KILL_TS - 30), succ="drv-stall-10003")
# records predate the pid-1 boot start, so the driver is legitimately idle since boot
PRE_BOOT_TS = "2020-01-01T00:00:00.000Z"
STALE_IDLE = [dict(U("continue"), timestamp=PRE_BOOT_TS, uuid="sd-1"),
              dict(A("ack"), timestamp=PRE_BOOT_TS, uuid="sd-2"),
              dict(LP("continue"), timestamp=PRE_BOOT_TS)]

_reg_live_pid1("drv-stall-10003")   # live since boot, no work since -> well past any grace
d = proj_with([("src-stall-10002.jsonl", KILL_TS, OLD_MT),
              ("drv-stall-10003.jsonl", STALE_IDLE, OLD_MT)])
note = _note("_stalled_driver_note", d, REG)
check(note is not None and "drv-stall-10003"[:8] in note and "idle" in note,
      "T5: driver alive but idle past max(FA_HOLD_CAP_S,1800)+120 grace -> side-note line")
out = run([], stdin=HOOKIN(d))
o = json.loads(out) if out.strip() else {}
_hooktext = (o.get("systemMessage", "") + o.get("hookSpecificOutput", {}).get("additionalContext", ""))
_sn = _note("_stalled_driver_note", d, REG)
check(_sn is not None and _sn in _hooktext,
      "T5 hook: the stalled-driver line reaches the notice output")

# (T5-2) driver alive but with FRESH work after its start -> NO note (a long turn is not
# a stall); the grace floor itself is the deterministic guarantee for the idle case)
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootS-10101", [
    {"kind": "wall", "sid": "src-stall2-10102", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-s2", "line": 50},
    {"kind": "launch", "tk": "tk-s2", "successor": "drv-fresh-10103", "ts": _isots(_T10_KILL_TS - 29)},
])
_tk_pkg(root, "tk-s2", "src-stall2-10102", _isots(_T10_KILL_TS - 30), succ="drv-fresh-10103")
FRESH_WORK = [dict(U("keep going"), timestamp=_isots(time.time() - 5), uuid="fw-1"),
              dict(A("still working"), timestamp=_isots(time.time()), uuid="fw-2")]
_reg_live_pid1("drv-fresh-10103")
d = proj_with([("src-stall2-10102.jsonl", KILL_TS, OLD_MT),
              ("drv-fresh-10103.jsonl", FRESH_WORK, OLD_MT)])
check(_note("_stalled_driver_note", d, REG) is None,
      "T5: live driver with fresh work after its start -> no note (a long turn is not a stall)")

# (T5-3) driver idle only since THIS process started (< default grace) -> no note;
#        the mutation battery flips this RED when the grace is cut below the process age
def _proc_start_ms():
    out = subprocess.run(["ps", "-o", "etime=", "-p", str(MY_PID)],
                         capture_output=True, text=True, timeout=5).stdout.strip()
    days = 0
    rest = out
    if "-" in out:
        days, rest = out.split("-", 1)
        days = int(days)
    parts = [int(x) for x in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return (time.time() - (days * 86400 + parts[-3] * 3600 + parts[-2] * 60 + parts[-1])) * 1000

clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
root = _tk_root_with_journal("rootS-10201", [
    {"kind": "wall", "sid": "src-stall3-10202", "ts": _isots(_T10_KILL_TS - 30), "tk": "tk-s3", "line": 50},
    {"kind": "launch", "tk": "tk-s3", "successor": "drv-proc-10203", "ts": _isots(_T10_KILL_TS - 29)},
])
_tk_pkg(root, "tk-s3", "src-stall3-10202", _isots(_T10_KILL_TS - 30), succ="drv-proc-10203")
reg_entry("proc-%s.json" % "drv-proc-10203",
          {"pid": MY_PID, "sessionId": "drv-proc-10203", "startedAt": _proc_start_ms()})
d = proj_with([("src-stall3-10202.jsonl", KILL_TS, OLD_MT),
              ("drv-proc-10203.jsonl", STALE_IDLE, OLD_MT)])
check(_note("_stalled_driver_note", d, REG) is None,
      "T5: driver idle only since this process started (< default grace 1920 s) -> no note")

# (T6) overdue hold + unacked terminal delta -> side-note lines; acked/cancelled -> none
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
held_ts = time.time() - 7200
root = _tk_root_with_journal("rootH6-10201", [
    {"kind": "wall", "sid": "src-h6-10202", "ts": _isots(held_ts - 30), "tk": "tk-h6", "line": 10},
    {"kind": "held", "sid": "src-h6-10202", "tk": "tk-h6", "ts": _isots(held_ts),
     "cap_at": _isots(held_ts + 600)},
    {"kind": "delta", "to": "succ-h6-10203", "delta_id": "d1", "ts": _isots(held_ts - 10), "what": "standdown"},
])
d = proj_with([("src-h6-10202.jsonl", KILL_TS, OLD_MT)])
notes = _note("_hold_delta_notes", d)
notes = notes or []
check(any("hold" in n and "expired" in n for n in notes),
      "T6: held past cap_at with no release -> 'hold expired' note")
check(any("never acked" in n and "succ-h6-10203"[:8] in n for n in notes),
      "T6: terminal delta with no ack -> 'never acked' note")
root = _tk_root_with_journal("rootH6-10301", [
    {"kind": "wall", "sid": "src-h6b-10302", "ts": _isots(held_ts - 30), "tk": "tk-h6b", "line": 10},
    {"kind": "held", "sid": "src-h6b-10302", "tk": "tk-h6b", "ts": _isots(held_ts), "cap_at": _isots(held_ts + 600)},
    {"kind": "released", "tk": "tk-h6b", "ts": _isots(held_ts + 60)},
    {"kind": "delta", "to": "succ-h6b-10303", "delta_id": "d9", "ts": _isots(held_ts - 10)},
    {"kind": "ack", "sid": "succ-h6b-10303", "delta_id": "d9", "ts": _isots(held_ts - 5)},
])
d = proj_with([("src-h6b-10302.jsonl", KILL_TS, OLD_MT)])
notes = _note("_hold_delta_notes", d) or []
check(notes == [], "T6: released hold + acked delta -> no notes")

# (T6-2) a hold whose cap_at is still in the future -> no note (mutation target)
root = _tk_root_with_journal("rootH6-10401", [
    {"kind": "wall", "sid": "src-h6c-10402", "ts": _isots(time.time() - 60), "tk": "tk-h6c", "line": 10},
    {"kind": "held", "sid": "src-h6c-10402", "tk": "tk-h6c", "ts": _isots(time.time() - 30),
     "cap_at": _isots(time.time() + 3600)},
])
d = proj_with([("src-h6c-10402.jsonl", KILL_TS, OLD_MT)])
notes = _note("_hold_delta_notes", d) or []
check(notes == [], "T6: hold with cap_at in the future (not yet due) -> no note")

# (T7) foreign gap scan: fresh interrupted file in ANOTHER project dir surfaces as one
#      hook line; >48 h old does not
clear_reg()
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
proot = tempfile.mkdtemp()
_save_proot = os.environ.get("RESUME_INTERRUPTED_PROJECTS_ROOT")
os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = proot
pa = os.path.join(proot, "-Users-x-main"); os.makedirs(pa)
pb = os.path.join(proot, "-Users-x-other"); os.makedirs(pb)
d = proj_with([("local-clean-10401.jsonl", CLEAN, int(time.time()))])
# move the clean file into pa (the "current" project)
os.replace(os.path.join(d, "local-clean-10401.jsonl"), os.path.join(pa, "local-clean-10401.jsonl"))
d = pa
fresh_foreign = os.path.join(pb, "foreign-gap-10402.jsonl")
with open(fresh_foreign, "w") as fh:
    for r in KILL_TS:
        fh.write(json.dumps(r) + "\n")
os.utime(fresh_foreign, (int(time.time()), int(time.time())))
old_foreign = os.path.join(pb, "foreign-old-10403.jsonl")
with open(old_foreign, "w") as fh:
    for r in KILL_TS:
        fh.write(json.dumps(r) + "\n")
os.utime(old_foreign, (int(time.time() - 50 * 3600), int(time.time() - 50 * 3600)))
gap = _note("_foreign_gap_scan", d)
check(gap is not None and gap[0].endswith("foreign-gap-10402.jsonl"),
      "T7: foreign gap scan finds the fresh foreign interrupted session (newest, in-window)")
t0 = time.time()
gap2 = _note("_foreign_gap_scan", d)
check(time.time() - t0 < 5, "T7: scan is fast on the fixture (< 5 s proxy; the 120 s ceiling is a measurement-of-record)")
os.utime(fresh_foreign, (int(time.time() - 50 * 3600), int(time.time() - 50 * 3600)))
gap3 = _note("_foreign_gap_scan", d)
check(gap3 is None,
      "T7: with BOTH foreign files outside the 48 h window -> no gap (scan finds nothing)")
if _save_proot is None:
    os.environ.pop("RESUME_INTERRUPTED_PROJECTS_ROOT", None)
else:
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = _save_proot

# ==============================================================================
# (T7b) foreign-scan v0.10.5: wall-clock budget + newest-first early exit +
#       temp-prefix skip. RED on 0.10.4: any call passing budget_s= raises
#       TypeError (caught -> failed check, never a crash), RESUME_INTERRUPTED_
#       FOREIGN_BUDGET_S is ignored, and the walk is neither ordered nor
#       skipped. T7b-tie / T7b-vanish are regression guards: green on BOTH.
# ==============================================================================
print("\n== T7b: foreign-scan budget / newest-first / temp-skip (v0.10.5) ==")
import contextlib

def _t7b_call(*args, **kwargs):
    """_foreign_gap_scan with TypeError containment: old code has no budget_s=,
    and the RED for a new-API test must be a failed check, not a dead script."""
    try:
        return detect._foreign_gap_scan(*args, **kwargs)
    except TypeError:
        return "OLD-CODE-TYPEERROR"

def _t7b_file(pdir, name, recs, mt):
    p = os.path.join(pdir, name)
    with open(p, "w") as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")
    os.utime(p, (mt, mt))
    return p

_T7B_SAVE = {k: os.environ.get(k) for k in (
    "RESUME_INTERRUPTED_PROJECTS_ROOT", "RESUME_INTERRUPTED_STATE_DIR",
    "RESUME_INTERRUPTED_SESSIONS_DIR", "FA_TAKEOVER_DIR",
    "RESUME_INTERRUPTED_FOREIGN_BUDGET_S")}
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = tempfile.mkdtemp()
os.environ["RESUME_INTERRUPTED_SESSIONS_DIR"] = tempfile.mkdtemp()
os.environ["FA_TAKEOVER_DIR"] = tempfile.mkdtemp()
os.environ.pop("RESUME_INTERRUPTED_FOREIGN_BUDGET_S", None)
try:
    # --- T7b-budget: budget_s bounds wall time even when every candidate is picked up
    proot = tempfile.mkdtemp()
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = proot
    busy = os.path.join(proot, "-Users-x-busy")
    os.makedirs(busy)
    now_t = int(time.time())
    for i in range(60):
        _t7b_file(busy, "busy-%05d.jsonl" % i, KILL_TS, now_t - i)
    real_picked = detect.picked_up_by
    picks = {"n": 0}
    def _picking_stub(*a, **k):
        picks["n"] += 1
        return (time.sleep(0.2), ("picked-stub", "picked"))[1]
    detect.__dict__["picked_up_by"] = _picking_stub
    try:
        t0 = time.monotonic()
        r = _t7b_call(proot + "/-Users-x-cur", budget_s=0.5)
        elapsed = time.monotonic() - t0
    finally:
        detect.__dict__["picked_up_by"] = real_picked
    # Lower bound (M1 QC R1, sharper form): with 60 candidates the budget MUST actually be
    # consumed — an implementation that returned None instantly would pass a bare elapsed<1.5.
    # picks>=1 kept loose (not >=2): a slow classify under load legitimately leaves fewer picks.
    check(r is None and elapsed < 1.5 and elapsed >= 0.45 and picks["n"] >= 1,
          "T7b-budget: budget_s=0.5 -> None, budget actually consumed (elapsed %.2f, picks %d)"
          % (elapsed, picks["n"]))

    # --- T7b-newest-first: first survivor is the newest, ONE picked_up_by call (early exit)
    # The semantic T7b tests pass budget_s=60 explicitly: the scan reads the budget from the
    # MODULE CONSTANT frozen at import (FOREIGN_GAP_BUDGET_S, line ~1596), so a runtime env
    # change is a no-op, and under heavy load the 2 s default can expire mid-classify and
    # return None fail-open (observed 2026-12-18 at load 47.8 — waypoint
    # resume-interrupted-t7b-suite). The budget behaviour itself stays covered by
    # T7b-budget/zero/env, which pin their own values.
    proot = tempfile.mkdtemp()
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = proot
    d1 = os.path.join(proot, "-aaa-1")
    d2 = os.path.join(proot, "-bbb-2")
    d3 = os.path.join(proot, "-ccc-3")
    for dd in (d1, d2, d3):
        os.makedirs(dd)
    _t7b_file(d1, "old-200.jsonl", KILL_TS, now_t - 200)
    _t7b_file(d2, "mid-100.jsonl", KILL_TS, now_t - 100)
    _t7b_file(d3, "new-0.jsonl", KILL_TS, now_t)
    calls = {"n": 0}
    def _counting_picked(*a, **k):
        calls["n"] += 1
        return real_picked(*a, **k)
    detect.__dict__["picked_up_by"] = _counting_picked
    try:
        r = _t7b_call(proot + "/-Users-x-cur", budget_s=60)
    finally:
        detect.__dict__["picked_up_by"] = real_picked
    check(r is not None and os.path.basename(r[0]) == "new-0.jsonl" and calls["n"] == 1,
          "T7b-newest-first: newest survivor, exactly 1 picked_up_by call (path=%s, calls=%d)"
          % (os.path.basename(r[0]) if r is not None else "None", calls["n"]))

    # --- T7b-tie: equal mtime -> lexicographically smallest project dir (guard, green on both)
    proot = tempfile.mkdtemp()
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = proot
    da = os.path.join(proot, "-a")
    dab = os.path.join(proot, "-a-b")
    os.makedirs(da)
    os.makedirs(dab)
    mt_tie = int(time.time())
    # tie-b created BEFORE tie-a (creation order != sorted order, so a sort key that drops
    # the path component reads listdir order and picks tie-b — M1 QC R3, intra-dir tie)
    _t7b_file(dab, "tie-ab.jsonl", KILL_TS, mt_tie)
    _t7b_file(da, "tie-b.jsonl", KILL_TS, mt_tie)
    _t7b_file(da, "tie-a.jsonl", KILL_TS, mt_tie)
    r = _t7b_call(proot + "/-Users-x-cur", budget_s=60)
    check(r is not None and os.path.basename(r[1]) == "-a"
          and os.path.basename(r[0]) == "tie-a.jsonl",
          "T7b-tie: equal mtime -> smallest project dir (-a) AND smallest path in it (got %s / %s)"
          % (os.path.basename(r[1]) if r is not None else "None",
             os.path.basename(r[0]) if r is not None else "None"))

    # --- T7b-zero: budget 0 -> None, zero classify calls, zero directory access
    proot = tempfile.mkdtemp()
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = proot
    dz = os.path.join(proot, "-Users-x-z")
    os.makedirs(dz)
    _t7b_file(dz, "zero-1.jsonl", KILL_TS, int(time.time()))
    classify_calls = {"n": 0}
    scandir_calls = {"n": 0}
    real_classify = detect.classify
    real_scandir = os.scandir
    def _counting_classify(*a, **k):
        classify_calls["n"] += 1
        return real_classify(*a, **k)
    def _counting_scandir(*a, **k):
        scandir_calls["n"] += 1
        return real_scandir(*a, **k)
    detect.__dict__["classify"] = _counting_classify
    os.scandir = _counting_scandir
    try:
        r0 = _t7b_call(proot + "/-Users-x-cur", budget_s=0)
        c0, s0 = classify_calls["n"], scandir_calls["n"]
        classify_calls["n"] = 0
        scandir_calls["n"] = 0
        rn = _t7b_call(proot + "/-Users-x-cur", budget_s=-1)
        cn, sn = classify_calls["n"], scandir_calls["n"]
    finally:
        detect.__dict__["classify"] = real_classify
        os.scandir = real_scandir
    check(r0 is None and c0 == 0 and s0 == 0,
          "T7b-zero: budget_s=0 -> None with zero classify and zero scandir calls (classify=%d scandir=%d)"
          % (c0, s0))
    check(rn is None and cn == 0 and sn == 0,
          "T7b-zero: budget_s=-1 -> None with zero classify and zero scandir calls (classify=%d scandir=%d)"
          % (cn, sn))

    # --- T7b-tmpskip: temp-prefix project dirs are skipped in the cross-project scan
    proot = tempfile.mkdtemp()
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = proot
    dt1 = os.path.join(proot, "-private-var-folders-x")
    dt2 = os.path.join(proot, "-tmp-y")
    dtv = os.path.join(proot, "-var-folders-w")
    dtp = os.path.join(proot, "-private-tmp-v")
    dn = os.path.join(proot, "-Users-x-norm")
    for dd in (dt1, dt2, dtv, dtp, dn):
        os.makedirs(dd)
    _t7b_file(dt1, "temp-fresh.jsonl", KILL_TS, now_t)
    _t7b_file(dt2, "temp-mid.jsonl", KILL_TS, now_t - 10)
    _t7b_file(dtv, "temp-var.jsonl", KILL_TS, now_t - 20)
    _t7b_file(dtp, "temp-ptmp.jsonl", KILL_TS, now_t - 30)
    _t7b_file(dn, "norm-old.jsonl", KILL_TS, now_t - 3600)
    r = _t7b_call(proot + "/-Users-x-cur", budget_s=60)
    check(r is not None and os.path.basename(r[1]) == "-Users-x-norm",
          "T7b-tmpskip: temp-prefix dirs skipped, normal dir's older session wins (got %s)"
          % (os.path.basename(r[1]) if r is not None else "None"))
    proot2 = tempfile.mkdtemp()
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = proot2
    dt3 = os.path.join(proot2, "-tmp-only")
    os.makedirs(dt3)
    _t7b_file(dt3, "temp-only.jsonl", KILL_TS, int(time.time()))
    r2 = _t7b_call(proot2 + "/-Users-x-cur", budget_s=60)
    check(r2 is None, "T7b-tmpskip: only temp dirs present -> None (got %s)"
          % ("a session" if r2 is not None else "None"))

    # --- T7b-cap: the file cap keeps the NEWEST candidates, not the first in directory order
    proot = tempfile.mkdtemp()
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = proot
    for i in range(5):
        dd = os.path.join(proot, "-aaa-early-%d" % i)
        os.makedirs(dd)
        _t7b_file(dd, "early-%d.jsonl" % i, KILL_TS, now_t - 3600 - i)
        os.utime(dd, (now_t - 7200, now_t - 7200))  # AFTER the write: creating a file bumps
    dl = os.path.join(proot, "-zzz-late")  # the dir mtime, which would erase this ordering
    os.makedirs(dl)
    _t7b_file(dl, "late-newest.jsonl", KILL_TS, now_t)
    # The late dir carries the OLDEST dir-mtime (set last, after its file): under M5
    # (candidate sort removed) the dir-mtime order puts it last, the early dirs fill the
    # cap of 3, and the newest file is never classified — RED deterministically, with no
    # reliance on scandir order (battery attempts 3-4: APFS order is neither creation
    # order nor name order; and file writes bump dir mtimes).
    os.utime(dl, (now_t - 10800, now_t - 10800))
    real_max = detect.FOREIGN_GAP_SCAN_MAX_FILES
    detect.__dict__["FOREIGN_GAP_SCAN_MAX_FILES"] = 3
    try:
        r = _t7b_call(proot + "/-Users-x-cur", budget_s=60)
    finally:
        detect.__dict__["FOREIGN_GAP_SCAN_MAX_FILES"] = real_max
    check(r is not None and os.path.basename(r[0]) == "late-newest.jsonl",
          "T7b-cap: cap=3 keeps the NEWEST 3 — the newest in the alphabetically last dir is found (got %s)"
          % (os.path.basename(r[0]) if r is not None else "None"))

    # --- T7b-vanish: candidate deleted between classification and the next (guard, green on both)
    proot = tempfile.mkdtemp()
    os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = proot
    dv = os.path.join(proot, "-Users-x-vanish")
    dw = os.path.join(proot, "-Users-x-keep")
    os.makedirs(dv)
    os.makedirs(dw)
    vanishing = _t7b_file(dv, "vanish-probe.jsonl", PROBE, now_t - 5)
    keeper = _t7b_file(dw, "keep-interrupted.jsonl", KILL_TS, now_t - 60)
    real_classify = detect.classify
    def _vanish_classify(f, *a, **k):
        if f == vanishing:
            os.remove(vanishing)  # deleted BETWEEN collection and classification — the plan's
        return real_classify(f, *a, **k)  # exact scenario (Review Focus 5): _records' OSError
        # guard must turn this into an empty read, never a crash (M1 QC R8; no production
        # change needed — verified by this test going green)
    detect.__dict__["classify"] = _vanish_classify
    try:
        try:
            r = _t7b_call(proot + "/-Users-x-cur", budget_s=60)
        except Exception:
            r = None
    finally:
        detect.__dict__["classify"] = real_classify
    check(r is not None and r[0] == keeper,
          "T7b-vanish: deleted candidate skipped without a crash, remaining candidate found (got %s)"
          % (os.path.basename(r[0]) if r is not None else "None"))

    # --- T7b-env: _budget_from_env() parsing; the warning is once-per-process by spec,
    #     so only the FIRST invalid value asserts the stderr mention.
    fn = getattr(detect, "_budget_from_env", None)
    if fn is None:
        check(False, "T7b-env: _budget_from_env() exists (old code: absent)")
    else:
        save_v = os.environ.get("RESUME_INTERRUPTED_FOREIGN_BUDGET_S")
        try:
            os.environ["RESUME_INTERRUPTED_FOREIGN_BUDGET_S"] = "abc"
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                v = fn()
            check(v == 2.0 and "RESUME_INTERRUPTED_FOREIGN_BUDGET_S" in err.getvalue(),
                  "T7b-env: 'abc' -> default 2.0 + stderr names the variable (v=%r)" % v)
            os.environ["RESUME_INTERRUPTED_FOREIGN_BUDGET_S"] = "-1"
            detect.__dict__["_FOREIGN_BUDGET_WARNED"]["done"] = False  # once-latch: reset so the
            err = io.StringIO()  # negative branch's OWN warning is observable (M1 QC R7)
            with contextlib.redirect_stderr(err):
                v = fn()
            detect.__dict__["_FOREIGN_BUDGET_WARNED"]["done"] = True  # re-latch for later cases
            check(v == 2.0 and "RESUME_INTERRUPTED_FOREIGN_BUDGET_S" in err.getvalue(),
                  "T7b-env: '-1' -> default 2.0 + stderr names the variable (v=%r)" % v)
            os.environ["RESUME_INTERRUPTED_FOREIGN_BUDGET_S"] = "0"
            v = fn()
            check(v == 0.0, "T7b-env: '0' is valid -> 0.0 (v=%r)" % v)
            os.environ["RESUME_INTERRUPTED_FOREIGN_BUDGET_S"] = "1.5"
            v = fn()
            check(v == 1.5, "T7b-env: '1.5' -> 1.5 (v=%r)" % v)
            os.environ.pop("RESUME_INTERRUPTED_FOREIGN_BUDGET_S", None)
            v = fn()
            check(v == 2.0, "T7b-env: unset -> default 2.0 (v=%r)" % v)
        finally:
            if save_v is None:
                os.environ.pop("RESUME_INTERRUPTED_FOREIGN_BUDGET_S", None)
            else:
                os.environ["RESUME_INTERRUPTED_FOREIGN_BUDGET_S"] = save_v

    # --- T7b-default-path: the real entrypoint reaches the scan branch and honours the budget
    proot = tempfile.mkdtemp()
    cur = os.path.join(proot, "-Users-x-curt")
    frn = os.path.join(proot, "-Users-x-foreign")
    os.makedirs(cur)
    os.makedirs(frn)
    clean_cur = _t7b_file(cur, "clean-current.jsonl", CLEAN, now_t - 30)
    # a resumed-but-idle local session: with path=None and nothing else to say, bare
    # extra_lines are dropped (_run_auto's not-path chain) — the idle branch is what
    # carries the Cross-project line to stdout (_emit_idle_side_notes renders extra_lines)
    _t7b_file(cur, "idle-resumed.jsonl", KILL_TS, now_t - 120)
    _t7b_file(frn, "foreign-fresh.jsonl", KILL_TS, now_t)
    tmpd = tempfile.mkdtemp()
    flaggedir = os.path.join(tmpd, "claude-sessionstart-banners")
    os.makedirs(flaggedir)
    open(os.path.join(flaggedir, "probe-newpath.no-hidden-changes.done"), "w").close()
    sessdir = tempfile.mkdtemp()
    with open(os.path.join(sessdir, "idle-resumed.json"), "w") as fh:
        json.dump({"pid": MY_PID, "sessionId": "idle-resumed", "startedAt": _T10_LIVE_MS}, fh)
    hookenv = dict(os.environ)
    hookenv.update({
        "RESUME_INTERRUPTED_PROJECTS_ROOT": proot,
        "RESUME_INTERRUPTED_STATE_DIR": tempfile.mkdtemp(),
        "RESUME_INTERRUPTED_SESSIONS_DIR": sessdir,
        "FA_TAKEOVER_DIR": tempfile.mkdtemp(),
        "TMPDIR": tmpd,
    })
    hookenv.pop("RESUME_INTERRUPTED_FOREIGN_BUDGET_S", None)
    stdin_json = json.dumps({"session_id": "probe-newpath", "transcript_path": clean_cur,
                             "source": "startup", "cwd": cur})
    p1 = subprocess.run([sys.executable, SCRIPT], input=stdin_json, capture_output=True,
                        text=True, env=hookenv, timeout=60)
    check(p1.returncode == 0 and "Cross-project" in p1.stdout
          and "-Users-x-foreign" in p1.stdout and "foreign-fresh" in p1.stdout,
          "T7b-default-path: scan branch reached from the real entrypoint (rc=%d, cross=%s)"
          % (p1.returncode, "Cross-project" in p1.stdout))
    hookenv["RESUME_INTERRUPTED_FOREIGN_BUDGET_S"] = "0"
    p2 = subprocess.run([sys.executable, SCRIPT], input=stdin_json, capture_output=True,
                        text=True, env=hookenv, timeout=60)
    check(p2.returncode == 0 and "Cross-project" not in p2.stdout,
          "T7b-default-path: budget 0 -> no cross-project line, exit 0 (rc=%d)" % p2.returncode)
finally:
    for k, v in _T7B_SAVE.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

# --- T11 (0.10.6): _latest_package_for is answered from a fingerprinted per-process index ---
# Profiled 2026-12-16: 56.3 s over 11 calls (5.1 s/call at load 28) — every call re-listed all
# tk-* packages and re-read SUPERSEDED + manifest.json of each. The answer must not change.
print("\n== T11: _latest_package_for index (0.10.6) ==")
_T11_SAVE = os.environ.get("FA_TAKEOVER_DIR")


def _t11_mk(root, name, sid, created_at="2030-01-01T00:00:00Z", superseded=None,
            manifest_raw=None, mtime=None):
    p = os.path.join(root, name)
    os.makedirs(p)
    if manifest_raw is not None:
        with open(os.path.join(p, "manifest.json"), "w") as fh:
            fh.write(manifest_raw)
    elif sid is not None:
        m = {"source": {"session_id": sid}}
        if created_at is not None:
            m["created_at"] = created_at
        with open(os.path.join(p, "manifest.json"), "w") as fh:
            json.dump(m, fh)
    if superseded is not None:
        with open(os.path.join(p, "SUPERSEDED"), "w") as fh:
            fh.write(superseded)
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


def _t11_ref(root, source_sid):
    """Verbatim copy of 0.10.5's _latest_package_for: the behaviour the index must preserve."""
    best, best_key = None, -1.0
    try:
        names = os.listdir(root)
    except OSError:
        return None
    for name in names:
        if not name.startswith("tk-"):
            continue
        if (detect._pkg_read(root, name, "SUPERSEDED") or "").strip():
            continue
        m = detect._pkg_json(root, name, "manifest.json")
        if not (isinstance(m, dict) and (m.get("source") or {}).get("session_id") == source_sid):
            continue
        ts = detect._parse_iso_utc(m.get("created_at") or "")
        key = ts.timestamp() if ts is not None else -1.0
        try:
            key = max(key, os.path.getmtime(os.path.join(root, name)))
        except OSError:
            pass
        if key > best_key:
            best, best_key = name, key
    return best


def _t11_counting_reads(fn):
    """Run fn() with detect._pkg_read counted; returns the number of reads."""
    n = [0]
    real = detect._pkg_read

    def counting(root_, tk, name):
        n[0] += 1
        return real(root_, tk, name)
    detect.__dict__["_pkg_read"] = counting
    try:
        fn()
    finally:
        detect.__dict__["_pkg_read"] = real
    return n[0]


# (T11-diff) the index answers exactly what the old per-call scan answered
_t11_t0 = time.time() - 3600
_t11_root = tempfile.mkdtemp()
_t11_mk(_t11_root, "tk-a1", "sid-a", "2030-01-01T00:00:00Z", mtime=_t11_t0)
_t11_mk(_t11_root, "tk-a2", "sid-a", "2030-01-02T00:00:00Z", mtime=_t11_t0)
_t11_mk(_t11_root, "tk-b1", "sid-b", "2030-01-01T00:00:00Z", mtime=_t11_t0)
_t11_mk(_t11_root, "tk-b2", "sid-b", "2030-01-02T00:00:00Z", superseded="tk-b3", mtime=_t11_t0)
_t11_mk(_t11_root, "tk-c1", "sid-c", "2030-01-01T00:00:00Z", superseded="  \n", mtime=_t11_t0)
_t11_mk(_t11_root, "tk-d1", None, mtime=_t11_t0)                       # no manifest at all
_t11_mk(_t11_root, "tk-e1", "sid-e", manifest_raw="not json{", mtime=_t11_t0)
_t11_mk(_t11_root, "tk-f1", "sid-f", "garbage", mtime=_t11_t0 + 5)     # key falls to dir mtime
_t11_mk(_t11_root, "tk-f2", "sid-f", "garbage", mtime=_t11_t0 + 9)
for _i in range(12):                                                   # equal keys: listdir order decides
    _t11_mk(_t11_root, "tk-g%02d" % _i, "sid-g", "2030-01-05T00:00:00Z", mtime=_t11_t0)
_t11_mk(_t11_root, "other-x", "sid-a", "2031-01-01T00:00:00Z", mtime=_t11_t0)   # not a tk-* dir
_t11_bad = []
for _sid in ("sid-a", "sid-b", "sid-c", "sid-d", "sid-e", "sid-f", "sid-g", "sid-absent"):
    _got, _want = detect._latest_package_for(_t11_root, _sid), _t11_ref(_t11_root, _sid)
    if _got != _want:
        _t11_bad.append((_sid, _got, _want))
check(not _t11_bad, "T11-diff: index == the 0.10.5 scan for 8 source sessions (%s)" % (_t11_bad or "all equal"))
check(detect._latest_package_for(_t11_root, "sid-a") == "tk-a2"
      and detect._latest_package_for(_t11_root, "sid-b") == "tk-b1"
      and detect._latest_package_for(_t11_root, "sid-c") == "tk-c1"
      and detect._latest_package_for(_t11_root, "sid-f") == "tk-f2",
      "T11-diff: the pinned answers (newest wins; SUPERSEDED skipped; blank SUPERSEDED is not a marker; mtime key)")
check(detect._latest_package_for(_t11_root, "sid-d") is None
      and detect._latest_package_for(_t11_root, "sid-e") is None
      and detect._latest_package_for(os.path.join(_t11_root, "no-such-root"), "sid-a") is None,
      "T11-diff: no manifest / garbage manifest / missing root -> None, never raises")

# (T11-reads) N source sessions x M packages: manifest reads bounded by M, not N x M
_T11_M, _T11_N = 120, 15
_t11_root2 = tempfile.mkdtemp()
for _i in range(_T11_M):
    _t11_mk(_t11_root2, "tk-r%03d" % _i, "sid-r%d" % (_i % _T11_N), "2030-02-%02dT00:00:00Z" % (1 + _i % 28))
_t11_n = _t11_counting_reads(
    lambda: [detect._latest_package_for(_t11_root2, "sid-r%d" % _s) for _s in range(_T11_N)])
check(_t11_n <= 2 * _T11_M + 10,
      "T11-reads: %d source sessions x %d packages -> %d package-file reads (bound %d; 0.10.5 did ~%d)"
      % (_T11_N, _T11_M, _t11_n, 2 * _T11_M + 10, _T11_N * 2 * _T11_M))

# (T11-add) a package created after the first call is seen by the next call
_t11_root3 = tempfile.mkdtemp()
_t11_mk(_t11_root3, "tk-x1", "sid-x", "2030-03-01T00:00:00Z")
_t11_first = detect._latest_package_for(_t11_root3, "sid-x")
_t11_mk(_t11_root3, "tk-x2", "sid-x", "2030-03-02T00:00:00Z")
check(_t11_first == "tk-x1" and detect._latest_package_for(_t11_root3, "sid-x") == "tk-x2",
      "T11-add: a package added after the first call is returned by the next call (regression guard)")

# (T11-supersede) SUPERSEDED written into an EXISTING package after the first call: the root
# dir's mtime does not change, the package dir's does — the fingerprint must notice
_t11_root4 = tempfile.mkdtemp()
_t11_mk(_t11_root4, "tk-y1", "sid-y", "2030-04-01T00:00:00Z")
_t11_y2 = _t11_mk(_t11_root4, "tk-y2", "sid-y", "2030-04-02T00:00:00Z")
_t11_first = detect._latest_package_for(_t11_root4, "sid-y")
with open(os.path.join(_t11_y2, "SUPERSEDED"), "w") as _fh:
    _fh.write("tk-y3")
check(_t11_first == "tk-y2" and detect._latest_package_for(_t11_root4, "sid-y") == "tk-y1",
      "T11-supersede: SUPERSEDED written into an existing package is honoured by the next call (regression guard)")

# (T11-order) equal keys: the EARLIER os.listdir entry wins, whatever order the filesystem
# returns. os.listdir is forced to reverse-sorted order so the check does not depend on the
# machine (APFS order is hash-based; on a sorted filesystem `sorted()` would be equivalent) —
# found by mutation m4 (sorted instead of listdir order) staying green on the 12-package tie.
_t11_rootO = tempfile.mkdtemp()
for _n in ("tk-o-a", "tk-o-m", "tk-o-z"):
    _t11_mk(_t11_rootO, _n, "sid-o", "2030-06-01T00:00:00Z", mtime=_t11_t0)
_t11_real_listdir = os.listdir


def _t11_rev_listdir(p=".", *a, **k):
    return sorted(_t11_real_listdir(p, *a, **k), reverse=True)


os.listdir = _t11_rev_listdir
try:
    _t11_got, _t11_want = detect._latest_package_for(_t11_rootO, "sid-o"), _t11_ref(_t11_rootO, "sid-o")
finally:
    os.listdir = _t11_real_listdir
check(_t11_got == _t11_want == "tk-o-z",
      "T11-order: equal keys -> the earlier os.listdir entry wins (reverse-listed root: got %r, ref %r, want 'tk-o-z')"
      % (_t11_got, _t11_want))

# (T11-negkey) the -1.0 key: created_at unusable AND the dir mtime unreadable -> key -1.0, and
# `key > -1.0` is strict, so such a package is never returned (a usable created_at still is).
# Reachable only when os.path.getmtime raises, so it is forced here (restored in a finally).
_t11_rootN = tempfile.mkdtemp()
_t11_mk(_t11_rootN, "tk-n1", "sid-n", "garbage")                 # created_at unusable
_t11_mk(_t11_rootN, "tk-n2", "sid-m", "2030-07-01T00:00:00Z")    # created_at usable
_t11_real_getmtime = os.path.getmtime


def _t11_no_mtime(p):
    raise OSError("T11-negkey: mtime unavailable")


os.path.getmtime = _t11_no_mtime
try:
    _t11_nk = (detect._latest_package_for(_t11_rootN, "sid-n"), _t11_ref(_t11_rootN, "sid-n"),
               detect._latest_package_for(_t11_rootN, "sid-m"), _t11_ref(_t11_rootN, "sid-m"))
finally:
    os.path.getmtime = _t11_real_getmtime
check(_t11_nk == (None, None, "tk-n2", "tk-n2"),
      "T11-negkey: unusable created_at + unreadable mtime -> key -1.0 -> never returned; usable created_at still is (%r)"
      % (_t11_nk,))

# (T11-nonstr) a manifest whose session_id is not a string (list / dict / int / bool / null) must
# neither match a str lookup nor raise: an unhashable id would crash a dict-keyed index.
_t11_rootS = tempfile.mkdtemp()
for _i, _v in enumerate(([1, 2], {"a": 1}, 12345, True, None)):
    _t11_p = os.path.join(_t11_rootS, "tk-s%d" % _i)
    os.makedirs(_t11_p)
    with open(os.path.join(_t11_p, "manifest.json"), "w") as _fh:
        json.dump({"source": {"session_id": _v}, "created_at": "2030-08-01T00:00:00Z"}, _fh)
_t11_mk(_t11_rootS, "tk-s9", "sid-s", "2030-08-02T00:00:00Z")
try:
    _t11_ok = (detect._latest_package_for(_t11_rootS, "sid-s") == "tk-s9"
               and detect._latest_package_for(_t11_rootS, "12345") is None
               and _t11_ref(_t11_rootS, "12345") is None)
except Exception as _e:
    _t11_ok = "raised %r" % (_e,)
check(_t11_ok is True,
      "T11-nonstr: non-string session_id in a manifest neither matches a str lookup nor raises (%s)" % (_t11_ok,))

# (T11-through-callers) the same bound through the REAL callers (default wiring)
_t11_jr = _tk_root_with_journal("rootT11", [])
for _i in range(_T11_M):
    _t11_mk(_t11_jr, "tk-c%03d" % _i, "src-t11-%d" % (_i % _T11_N), "2030-05-%02dT00:00:00Z" % (1 + _i % 28))
_t11_d = proj_with([("src-t11-%d.jsonl" % _i, KILL_TS, OLD_MT) for _i in range(_T11_N)])


def _t11_callers():
    for _i in range(_T11_N):
        _p = os.path.join(_t11_d, "src-t11-%d.jsonl" % _i)
        detect._takeover_outcome_uncached(_p, _t11_d, REG)
        detect._resolve_takeover(_p, os.path.join(_t11_jr, "lineage"), "src-t11-%d" % _i)


_t11_n = _t11_counting_reads(_t11_callers)
check(_t11_n <= 2 * _T11_M + 8 * _T11_N + 10,
      "T11-through-callers: _takeover_outcome_uncached + _resolve_takeover over %d sources x %d packages -> %d reads (bound %d)"
      % (_T11_N, _T11_M, _t11_n, 2 * _T11_M + 8 * _T11_N + 10))
if _T11_SAVE is None:
    os.environ.pop("FA_TAKEOVER_DIR", None)
else:
    os.environ["FA_TAKEOVER_DIR"] = _T11_SAVE

# --- T12 (0.10.7): `interrupted prune-temp` — quarantine-then-purge of throwaway project dirs ---
print("== T12: prune-temp ==")
import shutil
_T12_NOW = time.time()
_T12_D = 86400.0


def _t12_put(root, name, files, dir_age_d, sub_ages=None):
    """A project dir whose files have the given ages (days); dir mtimes set LAST, since
    creating a file bumps its parent. sub_ages: {relpath: age_days} under subdirectories."""
    p = os.path.join(root, name)
    os.makedirs(p)
    for fn, age_d in files.items():
        fp = os.path.join(p, fn)
        with open(fp, "w") as fh:
            fh.write("x" * 100)
        os.utime(fp, (_T12_NOW - age_d * _T12_D,) * 2)
    for rel, age_d in (sub_ages or {}).items():
        fp = os.path.join(p, rel)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        with open(fp, "w") as fh:
            fh.write("y" * 50)
        os.utime(fp, (_T12_NOW - age_d * _T12_D,) * 2)
    for dp, _dns, _fns in os.walk(p, topdown=False):
        os.utime(dp, (_T12_NOW - dir_age_d * _T12_D,) * 2)
    return p


def _t12_fixture():
    root = tempfile.mkdtemp()
    _t12_put(root, "-tmp-retain", {"s.jsonl": 1 / 24.0}, 20)           # live append, stale dir
    _t12_put(root, "-tmp-old", {"s.jsonl": 20}, 20)                   # candidate
    _t12_put(root, "-private-var-folders-old", {"a.jsonl": 21, "b.jsonl": 22}, 21)  # candidate
    _t12_put(root, "important-tmp-data", {"s.jsonl": 30}, 30)         # prefix not at position 0
    _t12_put(root, "-Users-me-proj", {"s.jsonl": 40}, 40)             # non-temp, old
    _t12_put(root, "-tmp-sub", {"s.jsonl": 20}, 20, {"subagents/x.jsonl": 1 / 24.0})  # subagent fresh
    _t12_put(root, "-tmp-young", {"s.jsonl": 3}, 3)                   # too young
    _t12_put(root, "-tmp-freshdir", {"s.jsonl": 20}, 1 / 24.0)        # stale files, dir touched 1 h ago
    _t12_put(root, "-tmp-deep", {"s.jsonl": 20}, 20, {"a/b/c.jsonl": 1 / 24.0})  # fresh file at depth 2
    p = _t12_put(root, "-tmp-subdironly", {"s.jsonl": 20}, 20, {"subagents/gone.jsonl": 20})
    os.remove(os.path.join(p, "subagents", "gone.jsonl"))             # a delete bumps ONLY subagents/
    os.utime(os.path.join(p, "subagents"), (_T12_NOW - 3600,) * 2)
    p = _t12_put(root, "-tmp-unreadable", {"s.jsonl": 20}, 20, {"locked/x.jsonl": 1 / 24.0})
    os.chmod(os.path.join(p, "locked"), 0)                            # its fresh file is unlistable
    tgt = _t12_put(tempfile.mkdtemp(), "-tmp-target", {"s.jsonl": 30}, 30)
    os.symlink(tgt, os.path.join(root, "-tmp-link"))                  # an old dir, reached by symlink
    os.utime(os.path.join(root, "-tmp-link"), (_T12_NOW - 30 * _T12_D,) * 2, follow_symlinks=False)  # link itself old too
    return root


def _t12_snapshot(root):
    out = []
    for dp, dns, fns in os.walk(root):
        for n in sorted(dns + fns):
            st = os.lstat(os.path.join(dp, n))
            out.append((os.path.relpath(os.path.join(dp, n), root), st.st_mtime, st.st_size))
    return sorted(out)


_t12_sel = getattr(detect, "select_stale_temp_projects", None)
_t12_root = _t12_fixture()
try:
    _t12_c = _t12_sel(_t12_root, _T12_NOW, 14, detect._FOREIGN_TEMP_PREFIXES)
    _t12_names = [os.path.basename(c["dir"]) for c in _t12_c]
except Exception as _e:
    _t12_c, _t12_names = [], "raised %r" % (_e,)
check(isinstance(_t12_names, list) and "-tmp-retain" not in _t12_names,
      "T12-retention: dir mtime 20 d old + transcript written 1 h ago is NOT a candidate (%s)" % (_t12_names,))
_t12_old = [c for c in _t12_c if os.path.basename(c["dir"]) == "-tmp-old"]
check(len(_t12_old) == 1 and int(_t12_old[0]["age_days"]) == 20 and _t12_old[0]["bytes"] == 100
      and _t12_old[0]["files"] == 1,
      "T12-candidate: a 20-day-old temp dir IS a candidate with age_days 20, 1 file, 100 bytes (%s)" % (_t12_old,))
check(isinstance(_t12_names, list) and "-private-var-folders-old" in _t12_names
      and "important-tmp-data" not in _t12_names,
      "T12-prefix-exact: a temp prefix at position 0 matches; 'important-tmp-data' does not (%s)" % (_t12_names,))
check(isinstance(_t12_names, list) and "-Users-me-proj" not in _t12_names and "-tmp-young" not in _t12_names,
      "T12-non-temp-untouched: non-temp and younger-than-threshold dirs never in the manifest (%s)" % (_t12_names,))
check(isinstance(_t12_names, list) and "-tmp-sub" not in _t12_names,
      "T12-subagent-fresh: a fresh subagents/x.jsonl keeps an old temp dir out (%s)" % (_t12_names,))
check(_t12_names == sorted(_t12_names) and len(_t12_names) == 2,
      "T12-order: exactly the 2 candidates, sorted by path (%s)" % (_t12_names,))
for _n, _why in (("-tmp-freshdir", "a dir touched 1 h ago over 20-day-old files"),
                 ("-tmp-deep", "a fresh file two levels down (a/b/c.jsonl)"),
                 ("-tmp-subdironly", "a subdir whose only change is a delete 1 h ago"),
                 ("-tmp-unreadable", "an unreadable subdir hiding a fresh file"),
                 ("-tmp-link", "a symlink to an old dir")):
    check(isinstance(_t12_names, list) and _n not in _t12_names,
          "T12-kept: %s is never a candidate (%s)" % (_why, _t12_names))
try:
    _c19 = [os.path.basename(c["dir"]) for c in _t12_sel(_t12_root, _T12_NOW, 19, detect._FOREIGN_TEMP_PREFIXES)]
    _c21 = [os.path.basename(c["dir"]) for c in _t12_sel(_t12_root, _T12_NOW, 21, detect._FOREIGN_TEMP_PREFIXES)]
except Exception as _e:
    _c19 = _c21 = "raised %r" % (_e,)
check("-tmp-old" in _c19 and "-tmp-old" not in _c21,
      "T12-cutoff: a 20-day-old dir is in at 19 days and out at 21 (%s / %s)" % (_c19, _c21))
check(set(_t12_c[0]) >= {"dir", "dir_mtime", "newest_file_mtime", "age_days", "files", "bytes"} if _t12_c else False,
      "T12-shape: each candidate carries dir/dir_mtime/newest_file_mtime/age_days/files/bytes")

# The CLI, through the real launcher, against a pinned projects root + state dir.
_T12_SAVE = {k: os.environ.get(k) for k in ("RESUME_INTERRUPTED_PROJECTS_ROOT", "RESUME_INTERRUPTED_STATE_DIR")}
_t12_state = tempfile.mkdtemp()
os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = _t12_root
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = _t12_state
_t12_q = os.path.join(_t12_state, "quarantine")
try:
    _before = _t12_snapshot(_t12_root)
    out, err, rc = launch(["prune-temp", "--older-than", "14"])
    check(rc == 0 and _t12_snapshot(_t12_root) == _before and not os.path.exists(_t12_q),
          "T12-dry-run-no-changes: the default run changes nothing (rc %s, quarantine absent)" % rc)
    check("-tmp-old" in out and "2 dirs" in out and "dry run" in out.lower(),
          "T12-dry-run-report: names the candidates, the count and says it is a dry run (%r)" % out[-300:])

    out, err, rc = launch(["prune-temp"])
    check(rc == 0 and "2 dirs" in out and "older than 14 days" in out,
          "T12-default-14: with no --older-than the 14-day default selects the same 2 dirs (%r)" % out[-200:])
    _before = _t12_snapshot(_t12_root)
    _hook_tp = os.path.join(_t12_root, "-tmp-old", "s.jsonl")
    _hout, _herr, _hrc = runx([], stdin=json.dumps({"transcript_path": _hook_tp, "session_id": "NEW", "source": "startup"}))
    check(_hrc == 0 and _t12_snapshot(_t12_root) == _before and not os.path.exists(_t12_q),
          "T12-hook-read-only-delivered: a real SessionStart run over old temp dirs changes nothing (rc %s)" % _hrc)
    _before = _t12_snapshot(_t12_root)
    out, err, rc = launch(["prune-temp", "--older-than", "3"])
    check(rc == 2 and "7" in err and _t12_snapshot(_t12_root) == _before,
          "T12-floor: --older-than below the 7-day floor is refused before anything runs (rc %s, %r)" % (rc, err.strip()))
    out, err, rc = launch(["prune-temp", "--apply", "--purge"])
    check(rc == 2 and _t12_snapshot(_t12_root) == _before,
          "T12-exclusive: --apply with --purge is refused before anything runs (rc %s)" % rc)
    out, err, rc = launch(["prune-temp", "--purge"])
    check(rc != 0 and _t12_snapshot(_t12_root) == _before,
          "T12-purge-needs-manifest: --purge with no quarantine manifest fails and changes nothing (rc %s)" % rc)

    _n_before = len(os.listdir(_t12_root))
    out, err, rc = launch(["prune-temp", "--older-than", "14", "--apply"])
    _qm = os.path.join(_t12_q, "quarantine-manifest.json")
    try:
        _man = json.load(open(_qm))
        _man_names = sorted(os.path.basename(e["dir"]) for e in _man["dirs"])
    except Exception as _e:
        _man_names = "unreadable %r" % (_e,)
    _qd = sorted(n for n in os.listdir(_t12_q) if n != "quarantine-manifest.json") if os.path.isdir(_t12_q) else []
    check(rc == 0 and _man_names == ["-private-var-folders-old", "-tmp-old"] and _qd == _man_names
          and len(os.listdir(_t12_root)) == _n_before - 2
          and os.path.isdir(os.path.join(_t12_root, "-tmp-retain"))
          and os.path.isdir(os.path.join(_t12_root, "-Users-me-proj")),
          "T12-apply-quarantine: exactly the manifest dirs move, manifest written, root drops by 2 (rc %s, %s, %s)"
          % (rc, _man_names, _qd))
    _before = _t12_snapshot(_t12_root)
    out, err, rc = launch(["prune-temp", "--older-than", "14", "--apply"])
    check(rc != 0 and _t12_snapshot(_t12_root) == _before and "purge" in err.lower(),
          "T12-one-batch: a second --apply while a quarantine is held is refused (rc %s, %r)" % (rc, err.strip()))

    shutil.rmtree(os.path.join(_t12_q, "-tmp-old"), ignore_errors=True)  # another cleaner got there first
    out, err, rc = launch(["prune-temp", "--purge"])
    _left = sorted(os.listdir(_t12_q)) if os.path.isdir(_t12_q) else []
    check(rc == 0 and "-tmp-old" in err and _left == []
          and os.path.isdir(os.path.join(_t12_root, "-tmp-retain")),
          "T12-purge-reverify: a vanished quarantined dir is skipped with a warning, the rest purged, rc 0 (rc %s, left %s, %r)"
          % (rc, _left, err.strip()))

    # Second batch, while a quarantine is HELD: the refusals must not be confused with "no manifest".
    _t12_put(_t12_root, "-tmp-later", {"s.jsonl": 20}, 20)
    _t12_put(_t12_root, "-tmp-later2", {"new.jsonl": 20, "old.jsonl": 25}, 20)
    out, err, rc = launch(["prune-temp", "--older-than", "14", "--apply"])
    _held = os.path.join(_t12_q, "-tmp-later")
    out, err, rc2 = launch(["prune-temp", "--apply", "--purge"])
    check(rc == 0 and rc2 == 2 and os.path.isdir(_held) and os.path.exists(_qm),
          "T12-exclusive-held: --apply --purge with a quarantine held is refused and purges nothing (rc %s/%s)" % (rc, rc2))
    try:  # a mutant may already have destroyed these; the suite must still reach its summary
        with open(os.path.join(_held, "late.jsonl"), "w") as fh:
            fh.write("written after quarantine")
        os.remove(os.path.join(_t12_q, "-tmp-later2", "old.jsonl"))  # count changes, newest does not
    except OSError:
        pass
    out, err, rc = launch(["prune-temp", "--purge"])
    try:
        _kept = [os.path.basename(e["dir"]) for e in json.load(open(_qm))["dirs"]]
    except Exception as _e:
        _kept = "unreadable %r" % (_e,)
    check(rc == 0 and os.path.isdir(_held) and "-tmp-later" in _kept and "changed" in err,
          "T12-purge-changed: a quarantined dir written to since --apply is kept and stays in the manifest (rc %s, %s, %r)"
          % (rc, _kept, err.strip()))
    check(os.path.isdir(os.path.join(_t12_q, "-tmp-later2")) and "-tmp-later2" in _kept,
          "T12-purge-count: a quarantined dir that lost a file (newest mtime unchanged) is kept (%s)" % (_kept,))

    # The purge deletes ONLY quarantine/<basename>: a manifest naming a path outside is not followed.
    _outside = _t12_put(tempfile.mkdtemp(), "-tmp-outside-%d" % os.getpid(), {"s.jsonl": 30}, 30)
    _of, _, _ofn, _ = detect._tree_stats(_outside)
    _T0 = _T12_NOW - 40 * _T12_D

    def _t12_plant(entries_fn):
        os.makedirs(_t12_q, exist_ok=True)  # a mutant may never have created it
        with open(_qm, "w") as fh:
            json.dump({"dirs": entries_fn()}, fh)
        os.utime(_qm, (_T0, _T0))

    _t12_plant(lambda: [])
    _qf, _, _qfn, _ = detect._tree_stats(_t12_q)  # the quarantine root's own stats, manifest included
    _t12_plant(lambda: [{"dir": _outside, "newest_file_mtime": _of, "files": _ofn},
                        {"dir": "", "newest_file_mtime": _qf, "files": _qfn}])
    out, err, rc = launch(["prune-temp", "--purge"])
    check(os.path.isdir(_outside), "T12-purge-confined: a manifest entry naming a real dir outside the quarantine "
          "(its stats matching) is never deleted")
    check(os.path.isdir(_t12_q) and os.path.isdir(_held),
          "T12-purge-empty-name: an entry whose name normalises to nothing never targets the quarantine root")
finally:
    for _k, _v in _T12_SAVE.items():
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v

# Isolated roots for the apply edge cases (each its own projects root + state dir).
def _t12_iso(env_extra, argv):
    save = {k: os.environ.get(k) for k in ("RESUME_INTERRUPTED_PROJECTS_ROOT", "RESUME_INTERRUPTED_STATE_DIR",
                                           "XDG_STATE_HOME")}
    try:
        for k, v in env_extra.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return launch(argv)
    finally:
        for k, v in save.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


_r = tempfile.mkdtemp(); _st = tempfile.mkdtemp()
_t12_put(_r, "-tmp-a", {"s.jsonl": 20}, 20)
_t12_put(_r, "-tmp-b", {"s.jsonl": 20}, 20)
os.makedirs(os.path.join(_st, "quarantine", "-tmp-a"))                # -tmp-a cannot move
out, err, rc = _t12_iso({"RESUME_INTERRUPTED_PROJECTS_ROOT": _r, "RESUME_INTERRUPTED_STATE_DIR": _st},
                        ["prune-temp", "--apply"])
try:
    _mn = [os.path.basename(e["dir"]) for e in json.load(open(os.path.join(_st, "quarantine", "quarantine-manifest.json")))["dirs"]]
except Exception as _e:
    _mn = "unreadable %r" % (_e,)
check(rc == 1 and _mn == ["-tmp-b"] and os.path.isdir(os.path.join(_r, "-tmp-a")),
      "T12-partial: a blocked move gives rc 1 and the manifest names only what moved (rc %s, %s)" % (rc, _mn))

_r = tempfile.mkdtemp(); _st = tempfile.mkdtemp()
_t12_put(_r, "-tmp-a", {"s.jsonl": 20}, 20)
os.makedirs(os.path.join(_st, "quarantine", "-tmp-a"))
out, err, rc = _t12_iso({"RESUME_INTERRUPTED_PROJECTS_ROOT": _r, "RESUME_INTERRUPTED_STATE_DIR": _st},
                        ["prune-temp", "--apply"])
check(rc == 1 and not os.path.exists(os.path.join(_st, "quarantine", "quarantine-manifest.json")),
      "T12-none-moved: when nothing moves no manifest is left to block the next --apply (rc %s)" % rc)

_r = tempfile.mkdtemp(); _xdg = tempfile.mkdtemp()
_t12_put(_r, "-tmp-a", {"s.jsonl": 20}, 20)
out, err, rc = _t12_iso({"RESUME_INTERRUPTED_PROJECTS_ROOT": _r, "RESUME_INTERRUPTED_STATE_DIR": None,
                         "XDG_STATE_HOME": _xdg}, ["prune-temp", "--apply"])
check(rc == 0 and os.path.isdir(os.path.join(_xdg, "resume-interrupted", "quarantine", "-tmp-a"))
      and os.listdir(_r) == [],
      "T12-default-quarantine: with no override the quarantine is <XDG state>/resume-interrupted/quarantine, "
      "outside the projects root (rc %s, %r)" % (rc, err.strip()))

# The re-check right before each move: a dir written to between the scan and the move stays put.
_r = tempfile.mkdtemp(); _st = tempfile.mkdtemp()
_fresh = _t12_put(_r, "-tmp-fresh", {"s.jsonl": 1 / 24.0}, 1 / 24.0)
_T12_SAVE2 = {k: os.environ.get(k) for k in ("RESUME_INTERRUPTED_PROJECTS_ROOT", "RESUME_INTERRUPTED_STATE_DIR")}
_orig_sel = detect.select_stale_temp_projects
os.environ["RESUME_INTERRUPTED_PROJECTS_ROOT"] = _r
os.environ["RESUME_INTERRUPTED_STATE_DIR"] = _st
detect.select_stale_temp_projects = lambda root, now, d, pr: [  # the scan's (now stale) view
    {"dir": _fresh, "dir_mtime": 0.0, "newest_file_mtime": 0.0, "age_days": 99.0, "files": 1, "bytes": 100}]
try:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        _rc = detect._cli_prune_temp({"apply": True, "purge": False, "older_than": 14})
except Exception as _e:
    _rc = "raised %r" % (_e,)
finally:
    detect.select_stale_temp_projects = _orig_sel
    for _k, _v in _T12_SAVE2.items():
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v
check(_rc == 1 and os.path.isdir(_fresh),
      "T12-recheck: a dir written to after the scan is not moved (rc %s)" % (_rc,))

# ---- perf (v0.10.8): classify() is memoized per file identity --------------------------------
print("== classify memo ==")
_cm = session([U("go"), A("working"), A("done"), LP("go")])
_calls = []
_orig_records = detect._records
detect._records = lambda p: (_calls.append(p), _orig_records(p))[1]
try:
    detect._CLASSIFY_CACHE.clear()
    _c1 = detect.classify(_cm); _c2 = detect.classify(_cm)
finally:
    detect._records = _orig_records
check(len(_calls) == 1 and _c1 == _c2,
      "classify-memo-parses-once: two classify() calls on an unchanged file parse it once (%d parses)" % len(_calls))

_before = detect.classify(_cm)["work_count"]
with open(_cm, "a", encoding="utf-8") as _fh:
    _fh.write(json.dumps(A("one more turn of work")) + "\n")
_after = detect.classify(_cm)["work_count"]
check(_after == _before + 1,
      "classify-memo-invalidates-on-append: an appended record changes the file identity (%s -> %s)" % (_before, _after))

_iso = detect.classify(_cm)
_iso["work_count"] = -99; _iso["reason"] = "tampered"
_again = detect.classify(_cm)
check(_again["work_count"] != -99 and _again["reason"] != "tampered",
      "classify-returns-isolated-copy: mutating a returned dict does not poison the cache")

# ---- perf (v0.10.8): the continuation lookup reads each newer file at most once -----------------
print("== continuation uuid index ==")
import uuid as _uuidmod


def _cont_proj(old_uuids, newer):
    """A project dir: one old transcript per entry of old_uuids (last record carries that uuid) and
    newer = [(name, [records])] written afterwards with a later mtime. Returns (dir, [old paths])."""
    dd = tempfile.mkdtemp(); olds = []
    for i, uu in enumerate(old_uuids):
        po = os.path.join(dd, "old%d.jsonl" % i)
        with open(po, "w") as fh:
            fh.write(json.dumps(dict(U("work"), uuid=uu)) + "\n")
        os.utime(po, (time.time() - 500, time.time() - 500)); olds.append(po)
    for name, recs in newer:
        pn = os.path.join(dd, name)
        with open(pn, "w") as fh:
            for r in recs:
                fh.write(json.dumps(r) + "\n")
        os.utime(pn, (time.time() - 50, time.time() - 50))
    return dd, olds


_u1, _u2 = str(_uuidmod.uuid4()), str(_uuidmod.uuid4())
_dd, _olds = _cont_proj([_u1], [("fork-aaaa.jsonl", [dict(A("resumed"), uuid=str(_uuidmod.uuid4()),
                                                            parentUuid=_u1)])])
check(detect._find_continuation_by_uuid(_dd, _olds[0]) == ("fork-aaaa", os.path.join(_dd, "fork-aaaa.jsonl")),
      "uuid-shaped-fork-continued: a real uuid4 last-uuid found in a newer file's parentUuid -> continued")

_dd, _olds = _cont_proj([_u1], [("fork-bbbb.jsonl", [dict(A("see message %s for context" % _u1),
                                                            uuid=str(_uuidmod.uuid4()))])])
check(detect._find_continuation_by_uuid(_dd, _olds[0])[0] == "fork-bbbb",
      "uuid-in-text-counts: the needle only inside a message TEXT still counts (substring semantics kept)")

_dd, _olds = _cont_proj([_u1, _u2], [("n%d.jsonl" % i, [dict(A("x"), uuid=str(_uuidmod.uuid4()))])
                                     for i in range(3)])
_opens = {}
_real_open = open


def _counting_open(f, *a, **k):
    if str(f).startswith(_dd) and "/n" in str(f):
        _opens[f] = _opens.get(f, 0) + 1
    return _real_open(f, *a, **k)


detect.open = _counting_open
try:
    detect._UUID_TOKENS_CACHE.clear()
    _r = [detect._find_continuation_by_uuid(_dd, o) for o in _olds]
finally:
    del detect.open
check(_r == [(None, None), (None, None)] and len(_opens) == 3 and max(_opens.values()) == 1,
      "newer-files-opened-once: two candidates x three newer files -> each newer file read once (%r)"
      % (sorted(_opens.values()),))

_dd, _olds = _cont_proj([_u1], [("gone.jsonl", [dict(A("x"), uuid=str(_uuidmod.uuid4()))])])
_gone = os.path.join(_dd, "gone.jsonl")


def _vanishing_open(f, *a, **k):
    if str(f) == _gone and os.path.exists(_gone):
        os.remove(_gone)
    return _real_open(f, *a, **k)


detect.open = _vanishing_open
try:
    detect._UUID_TOKENS_CACHE.clear()
    _rv = detect._find_continuation_by_uuid(_dd, _olds[0])
except Exception as _e:
    _rv = "raised %r" % (_e,)
finally:
    del detect.open
check(_rv == (None, None),
      "vanished-newer-file: a file deleted between listing and reading is not a continuation, no crash (%r)" % (_rv,))

# ---- perf (v0.10.8): lineage-journal + registry reads are memoized per file identity -------------
print("== journal / registry memo ==")
_real_open3 = open


def _opens_under(prefix, fn):
    """Run fn() with detect.open counting opens of files under prefix; returns {path: n}."""
    seen = {}

    def _o(f, *a, **k):
        if str(f).startswith(prefix):
            seen[str(f)] = seen.get(str(f), 0) + 1
        return _real_open3(f, *a, **k)
    detect.open = _o
    try:
        fn()
    finally:
        del detect.open
    return seen


_jr = tempfile.mkdtemp()
_jf = os.path.join(_jr, "rootsid.jsonl")
with open(_jf, "w") as fh:
    fh.write(json.dumps({"kind": "wall", "sid": "srcsid", "tk": "tk-1"}) + "\n")
detect._JOURNAL_CACHE.clear()
_seen = _opens_under(_jr, lambda: (detect._wall_events(_jr, "srcsid"), detect._wall_events(_jr, "srcsid")))
check(_seen == {_jf: 1}, "journal-read-once-per-identity: two _wall_events calls open the journal once (%r)" % (_seen,))

with open(_jf, "a") as fh:
    fh.write(json.dumps({"kind": "wall", "sid": "srcsid", "tk": "tk-2"}) + "\n")
check(len(detect._wall_events(_jr, "srcsid")) == 2,
      "journal-append-reread: an appended journal event is seen by the next read")
_evs = detect._read_lineage_journal(_jr, "rootsid"); _evs.append({"kind": "junk"})
check(len(detect._read_lineage_journal(_jr, "rootsid")) == 2,
      "journal-returns-fresh-list: appending to a returned list does not poison the cache")

_rg = tempfile.mkdtemp()
with open(os.path.join(_rg, "a.json"), "w") as fh:
    json.dump({"pid": 0, "sessionId": "other"}, fh)
with open(os.path.join(_rg, "b.json"), "w") as fh:
    json.dump({"pid": 0, "sessionId": "other2"}, fh)
detect._REGISTRY_CACHE.clear()
_seen = _opens_under(_rg, lambda: (detect.session_live("zzz", _rg), detect.session_live("zzz", _rg)))
check(sorted(_seen.values()) == [1, 1] and len(_seen) == 2,
      "registry-parsed-once: two session_live calls open each registry file once (%r)" % (sorted(_seen.values()),))

_rg = tempfile.mkdtemp()
_child = subprocess.Popen(["sleep", "60"])
try:
    with open(os.path.join(_rg, "c.json"), "w") as fh:
        json.dump({"pid": _child.pid, "sessionId": "sid-dies", "startedAt": time.time() * 1000}, fh)
    detect._REGISTRY_CACHE.clear()
    _alive = detect.session_live("sid-dies", _rg)
    _child.kill(); _child.wait()
    _dead = detect.session_live("sid-dies", _rg)
finally:
    if _child.poll() is None:
        _child.kill(); _child.wait()
check(_alive is True and _dead is False,
      "registry-liveness-not-cached: a pid that dies between calls is not served from the cache (%r -> %r)" % (_alive, _dead))

# ---- M1 QC hardening (out-of-family review): pin each part of the memo contract ----------------
print("== memo hardening ==")
# A: size is part of the identity (an append that restores mtime must still be re-read)
_fa = session([U("go"), A("working"), LP("go")])
_ns0 = os.stat(_fa).st_mtime_ns
_wa = detect.classify(_fa)["work_count"]
with open(_fa, "a", encoding="utf-8") as _fh:
    _fh.write(json.dumps(A("more work")) + "\n")
os.utime(_fa, ns=(_ns0, _ns0))
check(detect.classify(_fa)["work_count"] == _wa + 1,
      "memo-key-size: an append with a restored mtime is re-read (size is in the identity)")

# B: mtime_ns is part of the identity (same size, new content, new mtime)
_fb = session([U("go"), A("working"), A("done"), LP("go")])
_wb = detect.classify(_fb)["work_count"]
_raw = open(_fb).read()
_alt = _raw.replace('"role": "assistant"', '"role": "assistanx"', 1)
assert len(_alt) == len(_raw) and _alt != _raw
open(_fb, "w").write(_alt)
_nsb = os.stat(_fb).st_mtime_ns + 5_000_000_000
os.utime(_fb, ns=(_nsb, _nsb))
_wb2 = detect.classify(_fb)["work_count"]
check(_wb2 == detect._classify_uncached(_fb)["work_count"] and _wb2 != _wb,
      "memo-key-mtime: same-size rewrite with a new mtime is re-read (%s -> %s)" % (_wb, _wb2))

# C: a file that vanished after being cached is not served from the cache
_fc = session([U("go"), A("working"), A("done"), LP("go")])
_stale = detect.classify(_fc)
os.remove(_fc)
_gone_info = detect.classify(_fc)
check(_gone_info == detect._classify_uncached(_fc) and _gone_info != _stale,
      "memo-vanished-not-stale: classify() of a deleted, previously cached file is the empty answer")

# D: a non-uuid-shaped last uuid still uses the substring scan
_dd, _olds = _cont_proj(["legacy-id-77"], [("fork-dddd.jsonl", [dict(A("see legacy-id-77 above"), uuid="x-1")])])
check(detect._find_continuation_by_uuid(_dd, _olds[0])[0] == "fork-dddd",
      "substring-fallback: a non-uuid-shaped needle is still found by substring")

# E: the token index reads the WHOLE newer file, not just its head
_dd, _olds = _cont_proj([_u1], [("fork-eeee.jsonl", [dict(A("x" * 9000), uuid=str(_uuidmod.uuid4())),
                                                       dict(A("tail"), uuid=str(_uuidmod.uuid4()), parentUuid=_u1)])])
check(detect._find_continuation_by_uuid(_dd, _olds[0])[0] == "fork-eeee",
      "token-index-reads-whole-file: a needle after the first 9 KB is still found")

# F: a non-object JSON line is skipped when looking for the last uuid (the old code crashed here)
_dd, _olds = _cont_proj([_u1], [("fork-ffff.jsonl", [dict(A("c"), uuid=str(_uuidmod.uuid4()), parentUuid=_u1)])])
with open(_olds[0], "a") as _fh:
    _fh.write("[1, 2]\n")
os.utime(_olds[0], (time.time() - 500, time.time() - 500))
try:
    _rf = detect._find_continuation_by_uuid(_dd, _olds[0])[0]
except Exception as _e:
    _rf = "raised %r" % (_e,)
check(_rf == "fork-ffff", "last-uuid-skips-non-object-lines: a JSON array line does not hide the real last uuid (%r)" % (_rf,))

# G: one corrupt registry file does not blind session_live to the others
_rg = tempfile.mkdtemp()
with open(os.path.join(_rg, "bad.json"), "w") as fh:
    fh.write("{not json")
with open(os.path.join(_rg, "me.json"), "w") as fh:
    json.dump({"pid": MY_PID, "sessionId": "sid-live-g", "startedAt": NOW_MS}, fh)
check(detect.session_live("sid-live-g", _rg) is True,
      "registry-corrupt-file-skipped: an unparseable registry file is skipped, the live entry still answers")

# ---- review finding (source session 22931645): _last_uuid must split lines exactly like `for line in fh` ----
print("== last-uuid line splitting ==")
_lu1, _lu2 = "aaaaaaaa-aaaa-4aaa-8aaa-000000000001", "bbbbbbbb-bbbb-4bbb-8bbb-000000000002"
_dd = tempfile.mkdtemp()
_old = os.path.join(_dd, "old-u2028.jsonl")
with open(_old, "w", encoding="utf-8") as _fh:   # JS JSON.stringify writes U+2028 raw: ensure_ascii=False does too
    _fh.write(json.dumps(dict(U("first"), uuid=_lu1), ensure_ascii=False) + "\n")
    _fh.write(json.dumps(dict(A("line one\u2028line two"), uuid=_lu2), ensure_ascii=False) + "\n")
os.utime(_old, (time.time() - 500, time.time() - 500))
_new = os.path.join(_dd, "fork-u2028.jsonl")
with open(_new, "w", encoding="utf-8") as _fh:
    _fh.write(json.dumps(dict(A("picked it up"), uuid=str(_uuidmod.uuid4()), parentUuid=_lu2)) + "\n")
os.utime(_new, (time.time() - 50, time.time() - 50))
check(detect._last_uuid(_old) == _lu2,
      "last-uuid-u2028: a raw U+2028 inside the last record's text does not split the line (%r)" % (detect._last_uuid(_old),))
clear_reg()
check(detect.picked_up_by(_old, _dd, REG) == ("fork-u2028", "continued"),
      "last-uuid-u2028-continuation: the continuation holding the LAST uuid is found (%r)" % (detect.picked_up_by(_old, _dd, REG),))

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)