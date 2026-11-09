"""install_encoding_test.py — install.py/doctor.py print UTF-8 on a cp1252 console (#63), offline.

A real Windows run (default console code page cp1252) crashed install.py at the end of --register
with UnicodeEncodeError, because the section rules it prints use box-drawing characters (U+2500)
that cp1252 cannot encode, and doctor's captured output showed up as mojibake. _utf8_io() makes our
own stdout/stderr UTF-8 with errors="replace" so neither happens. These run a child interpreter
under PYTHONIOENCODING=cp1252 to reproduce the exact condition without needing Windows.

    python scripts/install_encoding_test.py

Results: tmp/logs/install-encoding-test.log
"""
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGDIR = os.path.join(REPO, "tmp", "logs")
LOG = os.path.join(LOGDIR, "install-encoding-test.log")
BOX = "\u2500"                 # the section-rule glyph cp1252 has no mapping for

PASS, FAIL = [], []
_fh = None


def say(*a):
    line = " ".join(str(x) for x in a)
    print(line, flush=True)
    if _fh:
        _fh.write(line + "\n"); _fh.flush()


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    say(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def run(code):
    """A child interpreter with a cp1252 text layer, exactly like a default Windows console."""
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
    return subprocess.run([sys.executable, "-c", code], capture_output=True, env=env)


def main():
    global _fh
    os.makedirs(LOGDIR, exist_ok=True)
    _fh = open(LOG, "w")

    # Control: without the fix, a cp1252 stdout cannot encode the box-drawing rule — the #63 crash.
    r = run(f"print({BOX!r})")
    ok("a cp1252 console crashes on the section rule without the fix",
       r.returncode != 0 and b"UnicodeEncodeError" in r.stderr, r.stderr.decode("latin-1")[-80:])

    imp = f"import sys; sys.path.insert(0, {os.path.join(REPO, 'scripts')!r}); import {{mod}}; "
    for mod in ("install", "doctor"):
        r = run(imp.format(mod=mod) + f"{mod}._utf8_io(); print({BOX!r})")
        ok(f"{mod}._utf8_io() prints the section rule under cp1252 (#63)",
           r.returncode == 0 and r.stdout.decode("utf-8").strip() == BOX,
           r.stderr.decode("latin-1")[-80:])

    say(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    say(f"log: {LOG}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
