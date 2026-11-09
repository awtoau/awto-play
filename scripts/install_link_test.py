"""install_link_test.py — install.py's `--link` repoints a stale shim, offline (#68, #62).

A moved/deleted repo leaves ~/.local/bin/playwrong dangling, which made every `fetch`/`search`
fail with FileNotFoundError. `--link` used to refuse to touch any link it did not already own, so
re-running it did NOT heal the dangling link. link_cli() must now repoint a link that is ours (a
dangling one, or one pointing at another clone's `playwrong` shim) while never clobbering an
unrelated file or link. On Windows the same ownership rule applies to the `playwrong.cmd` shim it
writes instead of a symlink (#62).

    python scripts/install_link_test.py

Results: tmp/logs/install-link-test.log
"""
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))
import install  # noqa: E402

LOGDIR = os.path.join(REPO, "tmp", "logs")
LOG = os.path.join(LOGDIR, "install-link-test.log")
SRC = os.path.realpath(os.path.join(REPO, "playwrong"))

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


def run(setup):
    """Build a dest dir, run link_cli into it, report (returned, points_at_this_repo, dest)."""
    d = tempfile.mkdtemp()
    dest = os.path.join(d, "playwrong")
    setup(dest, d)
    install.say = lambda *a: None          # link_cli chatter is not the thing under test
    returned = install.link_cli(dest_dir=d)
    here = os.path.islink(dest) and os.path.realpath(dest) == SRC
    return returned, here, dest


def win_tests():
    """The Windows branch writes a `playwrong.cmd` shim instead of a symlink (#62). These exercise
    _link_windows directly so they run on any OS — it only writes a text file."""
    install.say = lambda *a: None

    d = tempfile.mkdtemp()
    run = install._link_windows(SRC, d)
    cmd = os.path.join(d, "playwrong.cmd")
    body = open(cmd, encoding="utf-8").read() if os.path.exists(cmd) else ""
    ok("windows writes a playwrong.cmd shim calling the venv python on the checkout (#62)",
       run == cmd and SRC in body and body.lstrip().startswith("@"))

    again = install._link_windows(SRC, d)
    ok("windows shim is idempotent when already current", again == cmd)

    d = tempfile.mkdtemp()
    open(os.path.join(d, "playwrong.cmd"), "w").write('@"py" "C:\\old\\clone\\playwrong" %*\r\n')
    run = install._link_windows(SRC, d)
    ok("windows repoints a stale shim from a moved clone",
       run == os.path.join(d, "playwrong.cmd") and SRC in open(run, encoding="utf-8").read())

    d = tempfile.mkdtemp()
    unrelated = os.path.join(d, "playwrong.cmd")
    open(unrelated, "w").write("@echo not ours\r\n")
    run = install._link_windows(SRC, d)
    ok("windows never clobbers an unrelated playwrong.cmd",
       run is None and SRC not in open(unrelated, encoding="utf-8").read())


def main():
    global _fh
    os.makedirs(LOGDIR, exist_ok=True)
    _fh = open(LOG, "w")

    returned, here, _ = run(lambda dest, d: os.symlink("/no/such/repo/playwrong", dest))
    ok("dangling symlink is repointed to this repo (#68)", returned and here)

    def other_clone(dest, d):
        shim = os.path.join(d, "clone", "playwrong")
        os.makedirs(os.path.dirname(shim))
        open(shim, "w").write("#!/bin/sh\n")
        os.symlink(shim, dest)
    returned, here, _ = run(other_clone)
    ok("a link to another clone's playwrong shim is repointed", returned and here)

    returned, here, dest = run(lambda dest, d: open(dest, "w").write("mine"))
    ok("a real file is never clobbered", returned is False and not os.path.islink(dest))

    returned, here, _ = run(lambda dest, d: os.symlink("/usr/bin/env", dest))
    ok("a link to an unrelated target is refused", returned is False and not here)

    returned, here, _ = run(lambda dest, d: os.symlink(SRC, dest))
    ok("an already-correct link is left alone", returned and here)

    returned, here, _ = run(lambda dest, d: None)
    ok("a fresh link is created", returned and here)

    win_tests()

    say(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    say(f"log: {LOG}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
