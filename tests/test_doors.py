#!/usr/bin/env python3
"""Door contracts for the floor rollout (Task 7): hooks.json routes through the door
wrapper, and each door at a no-CLT base floor prints ONE reason (never SILENT, never a
download). Framework-free like tests/test_shortcuts.py. Usage: python3 tests/test_doors.py
"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WRAPPER = os.path.join(ROOT, "bin", "interrupted")


def hooks_json_commands():
    with open(os.path.join(ROOT, "hooks", "hooks.json"), encoding="utf-8") as f:
        doc = json.load(f)
    return [h["command"] for evs in doc["hooks"].values() for e in evs
            for h in e.get("hooks", [])]


def _no_python_env(home):
    """Worst spawner PATH: /usr/bin:/bin with DEVELOPER_DIR=/nonexistent makes
    /usr/bin/python3 fail (xcrun resolves DEVELOPER_DIR), which the door must detect
    instead of executing blindly; HOME is isolated so no private door-kit uv is found."""
    stub = os.path.join(home, "stub-bin")
    os.makedirs(stub, exist_ok=True)
    curl = os.path.join(stub, "curl")
    with open(curl, "w", encoding="utf-8") as f:
        f.write('#!/bin/sh\ntouch "$0.was-called"\n')
    os.chmod(curl, 0o755)
    env = {"PATH": stub + ":/usr/bin:/bin", "DEVELOPER_DIR": "/nonexistent",
           "HOME": home, "TMPDIR": home}
    return env, os.path.join(stub, "curl.was-called")


def _run(argv, env, stdin_text=None):
    return subprocess.run(argv, input=stdin_text, capture_output=True, text=True,
                          env=env, cwd=ROOT, timeout=60)


def test_hooks_json_routes_through_the_door():
    cmds = hooks_json_commands()
    if not cmds:
        return ["hooks.json registers no hook commands"]
    bad = [c for c in cmds if not c.startswith(
        'sh "${CLAUDE_PLUGIN_ROOT}/bin/interrupted" --hook')]
    if bad:
        return ["hooks.json commands must route through the door wrapper, got: %r" % bad]
    return []


def test_hook_door_reason_path():
    """Spawn seam (macOS): the exact hooks.json command under the worst spawner PATH —
    hook mode prints ONE reason on stdout, exit 0, and never downloads (Do-not 9)."""
    home = tempfile.mkdtemp()
    env, curl_flag = _no_python_env(home)
    cmd = hooks_json_commands()[0].replace("${CLAUDE_PLUGIN_ROOT}", ROOT)
    r = _run(["sh", "-c", cmd], env, stdin_text='{"session_id":"doors"}')
    problems = []
    if r.returncode != 0:
        problems.append("hook door rc=%d (must be 0); stderr=%r" % (r.returncode, r.stderr))
    lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
    if len(lines) != 1:
        problems.append("hook door must print exactly ONE reason line, got %d: %r"
                        % (len(lines), r.stdout))
    for needle in ("needs Python >= 3.9", "xcode-select --install"):
        if needle not in r.stdout:
            problems.append("hook door reason must name the dependency and root-free "
                            "route; missing %r in %r" % (needle, r.stdout))
    if os.path.exists(curl_flag):
        problems.append("the hook door must never download (curl stub was invoked)")
    return problems


def test_hook_door_reason_once_per_session():
    home = tempfile.mkdtemp()
    env, _ = _no_python_env(home)
    env["DOOR_SESSION"] = "doors-once-test"
    first = _run([WRAPPER, "--hook"], env, stdin_text='{"session_id":"doors"}')
    second = _run([WRAPPER, "--hook"], env, stdin_text='{"session_id":"doors"}')
    problems = []
    if first.returncode != 0 or not first.stdout.strip():
        problems.append("first hook run must print the reason once (rc=%d, out=%r)"
                        % (first.returncode, first.stdout))
    if second.returncode != 0 or second.stdout.strip():
        problems.append("second hook run in the same session must stay silent "
                        "(rc=%d, out=%r)" % (second.returncode, second.stdout))
    return problems


def test_cli_door_reason_path():
    """Interactive door, no TTY, no interpreter: ONE reason on stderr, exit 1; never a
    download attempt (the uv offer needs a TTY — Do-not 9 holds here too)."""
    home = tempfile.mkdtemp()
    env, curl_flag = _no_python_env(home)
    r = _run([WRAPPER, "--help"], env)
    problems = []
    if r.returncode != 1:
        problems.append("cli door rc=%d (must be 1 without an interpreter)" % r.returncode)
    for needle in ("needs Python >= 3.9", "xcode-select --install"):
        if needle not in r.stderr:
            problems.append("cli door stderr must name the dependency and root-free "
                            "route; got %r" % r.stderr)
    if r.stdout.strip():
        problems.append("cli door must not print to stdout on the reason path: %r" % r.stdout)
    if os.path.exists(curl_flag):
        problems.append("the cli door must not download without a TTY yes")
    return problems


def test_door_execs_entry_when_python_present():
    """Happy path: with a Python on PATH the door finds it and door_execs the entry,
    which owns the parser — `--help` prints the CLI usage (pinned by test_portable too)."""
    r = _run([WRAPPER, "--help"], dict(os.environ))
    problems = []
    if r.returncode != 0:
        problems.append("door rc=%d with a python present; stderr=%r"
                        % (r.returncode, r.stderr))
    if "interrupted --" not in r.stdout:
        problems.append("door must exec the real entry: --help usage missing (%r)"
                        % r.stdout[:200])
    return problems


def test_hook_mode_with_python_is_quiet():
    """The reason is ONLY for the missing-interpreter path: with a python present the
    hook door execs the entry, which stays silent when nothing is to report (its
    no-findings contract; test_detect.py covers the banner itself)."""
    home = tempfile.mkdtemp()
    env = dict(os.environ, HOME=home, TMPDIR=home)
    r = _run([WRAPPER, "--hook"], env, stdin_text='{"session_id":"doors","cwd":"%s"}' % home)
    problems = []
    if r.returncode != 0:
        problems.append("hook door rc=%d with a python present" % r.returncode)
    if r.stdout.strip():
        problems.append("hook door must stay quiet when nothing is to report: %r" % r.stdout)
    return problems


def test_wrapper_sources_the_uv_library():
    # regression guard: door_need_uv lives in lib/door/door-uv.sh and is NOT defined by
    # door.sh — a wrapper that forgets to source it breaks the private-uv route with
    # "door_need_uv: not found" (summon-skills 0.5.0 lesson)
    with open(WRAPPER, encoding="utf-8") as f:
        wrapper = f.read()
    problems = []
    if "lib/door/door-uv.sh" not in wrapper:
        problems.append("wrapper must source lib/door/door-uv.sh")
    r = _run(["sh", "-c",
              '. "$1/lib/door/door.sh"; . "$1/lib/door/door-uv.sh"; '
              'command -v door_need_uv >/dev/null && echo LOADED', "sh", ROOT],
             dict(os.environ))
    if r.returncode != 0 or "LOADED" not in r.stdout:
        problems.append("sourcing both kit libraries must define door_need_uv: %r"
                        % (r.stdout + r.stderr))
    return problems


CHECKS = [("hooks.json routes through the door", test_hooks_json_routes_through_the_door),
          ("hook door reason path (no CLT, spawn seam)", test_hook_door_reason_path),
          ("hook door reason once per session", test_hook_door_reason_once_per_session),
          ("cli door reason path (no CLT, no TTY)", test_cli_door_reason_path),
          ("door execs the entry when python is present",
           test_door_execs_entry_when_python_present),
          ("hook mode with python stays quiet", test_hook_mode_with_python_is_quiet),
          ("wrapper sources the uv library", test_wrapper_sources_the_uv_library)]


def main():
    failures = []
    for name, fn in CHECKS:
        if os.uname().sysname != "Darwin" and "no CLT" in name:
            print("  SKIP: %s (the CLT-shim simulation is macOS-only)" % name)
            continue
        problems = fn()
        for p in problems:
            print("  FAIL: %s: %s" % (name, p))
        if not problems:
            print("  PASS: %s" % name)
        failures.extend(problems)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
