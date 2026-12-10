#!/usr/bin/env python3
"""Framework-free test that the `shortcuts` file declares real executables.

Usage: python3 tests/test_shortcuts.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPECTED = ["interrupted"]


def declared():
    with open(os.path.join(ROOT, "shortcuts")) as f:
        return [line.split("#")[0].strip() for line in f if line.split("#")[0].strip()]


def main():
    try:
        names = declared()
    except OSError as exc:
        print(f"  FAIL: cannot read shortcuts file: {exc}")
        return 1
    failures = []
    if names != EXPECTED:
        failures.append(f"shortcuts lists {names}, expected {EXPECTED}")
    for name in names:
        target = os.path.join(ROOT, "bin", name)
        if not (os.path.isfile(target) and os.access(target, os.X_OK)):
            failures.append(f"bin/{name} is missing or not executable")
    if not test_no_arg_invocation_through_path_shim_is_cli_list():
        failures.append("obs 0224: bare `interrupted` through the PATH shim is not CLI list mode, "
                        "or the no-arg hook file left hook mode")
    for failure in failures:
        print(f"  FAIL: {failure}")
    if not failures:
        print("  PASS: shortcuts declares real executables")
        print("  PASS: no-arg contract holds through the PATH shim (CLI) and the hook file (hook mode)")
    return 1 if failures else 0


def test_no_arg_invocation_through_path_shim_is_cli_list():
    """obs 0224: the no-arg contract is pinned through the REAL PATH shim (what a user's
    shell resolves), not the module — bare `interrupted` must land in CLI list mode, and
    the installed hook file with no args + hook JSON on stdin must stay in hook mode."""
    import subprocess
    import tempfile
    home = tempfile.mkdtemp()
    bindir = tempfile.mkdtemp()
    os.symlink(os.path.join(ROOT, "bin", "interrupted"), os.path.join(bindir, "interrupted"))
    env = dict(os.environ, HOME=home,
               PATH=bindir + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"))
    r = subprocess.run(["interrupted"], capture_output=True, text=True, env=env,
                       cwd=home, stdin=subprocess.DEVNULL)
    cli_ok = (r.returncode == 0 and "hookSpecificOutput" not in r.stdout
              and ("project" in r.stdout.lower() or "No interrupted" in r.stdout))
    hook = os.path.join(ROOT, "hooks", "detect-interrupted.py")
    r2 = subprocess.run([sys.executable, hook], input='{"session_id":"s","cwd":"%s"}' % home,
                        capture_output=True, text=True, env=env)
    hook_ok = r2.returncode == 0 and "project transcript" not in r2.stdout \
        and "No interrupted" not in r2.stdout
    return cli_ok and hook_ok


if __name__ == "__main__":
    sys.exit(main())
