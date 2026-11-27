"""install.py — set awto-play up on a fresh machine and register it as an MCP server.

    python scripts/install.py                 # check + show exactly what would happen (no changes)
    python scripts/install.py --deps          # install the two runtime deps
    python scripts/install.py --register      # register with Claude Code (user scope)
    python scripts/install.py --deps --register --scope user
    python scripts/install.py --print-config  # the JSON block, for any other MCP client

Nothing is written unless you pass --deps / --register / --write-config: the bare command only
inspects. Registration prefers the `claude` CLI (`claude mcp add`) because it writes whatever config
file that version of Claude Code actually reads; the direct-file path is only a fallback.

Log: tmp/logs/install.log
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGDIR = os.path.join(REPO, "tmp", "logs")
SERVER = os.path.join(REPO, "engine", "mcp_server.py")
REQS = os.path.join(REPO, "requirements-engine.txt")
_log = []


def _utf8_io():
    """Print UTF-8 regardless of the console code page. A cp1252 Windows console (the Python default
    there) raises UnicodeEncodeError on our box-drawing/em-dash output and mis-decodes what we emit
    as mojibake (#63); reconfigure our own streams and never hard-fail on an unencodable glyph."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def say(*a):
    line = " ".join(str(x) for x in a)
    print(line, flush=True)
    _log.append(line)


def mcp_entry(name="awto-play", port=None):
    """The MCP server definition. sys.executable is deliberate: the interpreter running install.py is
    the one that has the deps, and an MCP client starts the server with no shell and no PATH of
    yours — a bare "python" would be a coin flip."""
    env = {}
    if port:
        env["PH_PORT"] = str(port)
    # normpath, not realpath: it cleans a "../venv/bin/python" invocation into an absolute path,
    # while realpath would resolve the venv symlink back to the BASE interpreter — which does not
    # have the venv's packages, so the server would start and then fail to launch a browser.
    entry = {"command": os.path.normpath(os.path.abspath(sys.executable)), "args": [SERVER]}
    if env:
        entry["env"] = env
    return name, entry


def run_doctor():
    say("── preflight ───────────────────────────────────────────────")
    r = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "doctor.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    say(r.stdout.rstrip())
    if r.stderr.strip():
        say(r.stderr.rstrip())
    return r.returncode == 0


def _dep_commands():
    """Ways to install into THIS interpreter, best first.

    pip is tried first and uv second, deliberately. `uv pip install` resolves its target from the
    ACTIVE environment, not from the python running this script — so when install.py runs as
    <venv>/bin/python without VIRTUAL_ENV exported (exactly how you'd invoke it from another
    directory), plain `uv pip install` aborts with "No virtual environment found" and, worse, a
    `--system` retry would install into the wrong interpreter. `--python <sys.executable>` pins uv to
    the right one. pip needs no such care, so it leads; uv is the fallback for interpreters that
    ship without pip.
    """
    uv = shutil.which("uv")
    cmds = [[sys.executable, "-m", "pip", "install", "-r", REQS]]
    if uv:
        cmds.append([uv, "pip", "install", "--python", sys.executable, "-r", REQS])
    return cmds


def install_deps():
    say("\n── dependencies ────────────────────────────────────────────")
    if not os.path.exists(REQS):
        say(f"missing {REQS} — re-clone the repo")
        return False
    cmds, last = _dep_commands(), ""
    for i, cmd in enumerate(cmds):
        say("running:", " ".join(cmd))
        r = subprocess.run(cmd, capture_output=True, text=True)
        last = ((r.stdout or "") + (r.stderr or "")).rstrip()
        if r.returncode == 0:
            say(last[-1500:])
            say("dependencies installed")
            return True
        if i + 1 < len(cmds):
            say(f"  -> failed (exit {r.returncode}); trying the next method")
    say(last[-2000:])
    say("dependency install FAILED")
    if "externally-managed-environment" in last:
        # Debian/Fedora system pythons refuse writes by policy (PEP 668). A venv is the right answer.
        say(f"hint: this is a distro-managed Python. Make a venv and use that interpreter:\n"
            f"  {sys.executable} -m venv .venv\n"
            f"  .venv/bin/python scripts/install.py --deps --register")
    else:
        say(f"hint: install them yourself, then re-run doctor:\n"
            f"  {sys.executable} -m pip install -r {REQS}")
    return False


CMD_NAME = "awto-play"      # the command (awto-play#69); the old name is removed by link_cli, never aliased
OLD_CMD_NAME = "playwrong"


def _cmd_shim(src):
    """A Windows `.cmd` that runs the checkout's venv python on the `awto-play` shim. sys.executable
    is the venv interpreter running install.py (#62); a bare `awto-play` cannot run from PATH on
    Windows because it is a `#!/usr/bin/env python3` script, and symlinks there need a privilege a
    normal user lacks (WinError 1314)."""
    py = os.path.normpath(os.path.abspath(sys.executable))
    return f'@"{py}" "{src}" %*\r\n'


def _owns_cmd(path, src):
    """True if `path` is a shim we may rewrite — one that calls some checkout's `awto-play` (or the
    old `playwrong`) shim: this one, or another clone whose repo moved. An unrelated file is never
    clobbered (#68)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            body = f.read()
    except OSError:
        return False
    return (f'"{src}"' in body or f'\\{CMD_NAME}"' in body or f'\\{OLD_CMD_NAME}"' in body)


def _remove_old_windows(dest_dir, src):
    """Delete the old `playwrong.cmd` if it is one of our shims (awto-play#69). Never an unrelated file."""
    old = os.path.join(dest_dir, f"{OLD_CMD_NAME}.cmd")
    if os.path.exists(old) and _owns_cmd(old, src):
        os.unlink(old)
        say(f"removed old command shim {old}")


def _link_windows(src, dest_dir):
    """Write `awto-play.cmd` into dest_dir (Windows has no usable symlink for a normal user). Rewrites
    a shim we own — a stale one whose repo moved — but never clobbers an unrelated file. Returns the
    path to run, or None on failure."""
    dest = os.path.join(dest_dir, f"{CMD_NAME}.cmd")
    shim = _cmd_shim(src)
    try:
        os.makedirs(dest_dir, exist_ok=True)
        if os.path.exists(dest):
            with open(dest, encoding="utf-8", errors="replace") as f:
                if f.read() == shim:
                    say(f"already linked: {dest}")
                    return dest
            if not _owns_cmd(dest, src):
                say(f"refusing to overwrite existing {dest}")
                return None
            verb = "repointed stale shim"
        else:
            verb = "wrote"
        with open(dest, "w", encoding="utf-8", newline="") as f:
            f.write(shim)
        say(f"{verb} {dest} -> {src}")
        _remove_old_windows(dest_dir, src)
        return dest
    except OSError as e:
        say(f"could not write shim into {dest_dir}: {e}")
        return None


def _remove_old_posix(dest_dir):
    """Delete the old `playwrong` symlink if it is ours: dangling (its shim was renamed or its repo
    moved) or pointing at a shim named `awto-play`/`playwrong`. A real file or an unrelated link stays
    (awto-play#69)."""
    old = os.path.join(dest_dir, OLD_CMD_NAME)
    if not os.path.islink(old):
        return
    target = os.path.realpath(old)
    if not os.path.exists(old) or os.path.basename(target) in (CMD_NAME, OLD_CMD_NAME):
        os.unlink(old)
        say(f"removed old command link {old} (was {target})")
    else:
        say(f"left {old} alone: points at {target}, not an awto-play shim")


def _link_posix(src, dest_dir):
    """Symlink the checkout's `awto-play` shim into dest_dir, so a git pull updates the command too.
    Returns the path to run, or None on failure."""
    dest = os.path.join(dest_dir, CMD_NAME)
    try:
        os.makedirs(dest_dir, exist_ok=True)
        os.chmod(src, 0o755)
        if os.path.islink(dest) or os.path.exists(dest):
            if os.path.realpath(dest) == os.path.realpath(src):
                say(f"already linked: {dest}")
                return dest
            # A symlink we own — dangling because its repo moved or was deleted, or pointing at
            # another clone's `awto-play` shim — is ours to repoint: that is the whole reason to
            # re-run --link after moving the repo (#68). A real file, or a link to something
            # unrelated, we must never clobber.
            ours = os.path.islink(dest) and (
                not os.path.exists(dest)                                   # dangling: target is gone
                or os.path.basename(os.path.realpath(dest)) == CMD_NAME)
            if not ours:
                say(f"refusing to overwrite existing {dest} (points at {os.path.realpath(dest)})")
                return None
            old = os.path.realpath(dest)
            os.unlink(dest)
            say(f"repointed stale link {dest} (was {old})")
        os.symlink(src, dest)
        say(f"linked {dest} -> {src}")
        _remove_old_posix(dest_dir)
        return dest
    except OSError as e:
        say(f"could not link into {dest_dir}: {e}")
        return None


def link_cli(dest_dir=None):
    """Put the `awto-play` command on PATH. On POSIX a symlink to the checkout's shim; on Windows an
    `awto-play.cmd` calling the venv python on that shim, since Windows symlinks need a privilege a
    normal user lacks and the shebang shim is not runnable from PATH there (#62). Removes the old
    `playwrong` link/shim if it is ours (awto-play#69)."""
    src = os.path.join(REPO, CMD_NAME)
    dest_dir = os.path.expanduser(dest_dir or "~/.local/bin")
    run = _link_windows(src, dest_dir) if os.name == "nt" else _link_posix(src, dest_dir)
    if run is None:
        return False
    if dest_dir not in (os.environ.get("PATH") or "").split(os.pathsep):
        say(f"NOTE: {dest_dir} is not on your PATH — add it, or run {run} directly")
    else:
        say(f"try it:  {CMD_NAME} https://example.com")
    return True


OLD_MCP_NAME = "playwrong"   # pre-#69 server name; removed on register so no stale duplicate lingers


def register_via_cli(name, entry, scope):
    claude = shutil.which("claude")
    if not claude:
        return False, "the `claude` CLI is not on PATH"
    subprocess.run([claude, "mcp", "remove", name, "-s", scope],
                   capture_output=True, text=True)          # idempotent: replace any previous entry
    if name != OLD_MCP_NAME:
        subprocess.run([claude, "mcp", "remove", OLD_MCP_NAME, "-s", scope],
                       capture_output=True, text=True)       # drop the pre-rename registration too
    cmd = [claude, "mcp", "add", name, "-s", scope]
    for k, v in (entry.get("env") or {}).items():
        cmd += ["-e", f"{k}={v}"]
    cmd += ["--", entry["command"]] + entry["args"]
    say("running:", " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True)
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    return r.returncode == 0, out


# VSCode has its OWN MCP registry, entirely separate from Claude Code's. `claude mcp add` writes
# ~/.claude.json and the server works in Claude Code — but VSCode's MCP panel reads these files and
# will show nothing, which reads as "the install failed" when it hasn't. Different schema too:
# {"servers": {...}} with an explicit "type", not {"mcpServers": {...}}.
VSCODE_USER_DIRS = {
    "Linux": ["~/.config/Code - Insiders/User", "~/.config/Code/User", "~/.config/VSCodium/User"],
    "Darwin": ["~/Library/Application Support/Code - Insiders/User",
               "~/Library/Application Support/Code/User"],
    "Windows": [r"~\AppData\Roaming\Code - Insiders\User", r"~\AppData\Roaming\Code\User"],
}


def vscode_profile_names(user_dir):
    """id -> human name, from VSCode's globalStorage, so we can say "the python profile" rather than
    "2d9cffbd"."""
    try:
        d = json.load(open(os.path.join(user_dir, "globalStorage", "storage.json")))
        return {p["location"]: p.get("name", p["location"]) for p in d.get("userDataProfiles") or []}
    except Exception:
        return {}


def vscode_targets(explicit=None):
    """Every VSCode MCP config: the default profile's, AND one per named profile.

    **VSCode MCP config is per-profile.** A workspace bound to the "python" profile reads
    User/profiles/<id>/mcp.json and never looks at User/mcp.json — so registering only at the user
    level leaves the panel empty in exactly the window you're working in, which is indistinguishable
    from a broken install. Writing every profile is deliberate: you want the browser available
    whichever profile a project happens to use.
    """
    if explicit:
        return [os.path.expanduser(explicit)]
    import glob
    import platform
    out = []
    for d in VSCODE_USER_DIRS.get(platform.system(), VSCODE_USER_DIRS["Linux"]):
        d = os.path.expanduser(d)
        if not os.path.isdir(d):
            continue
        names = vscode_profile_names(d)
        out.append((os.path.join(d, "mcp.json"), "default profile"))
        for p in sorted(glob.glob(os.path.join(d, "profiles", "*", "mcp.json"))):
            pid = os.path.basename(os.path.dirname(p))
            out.append((p, f"profile {names.get(pid, pid)!r}"))
    return out


def write_vscode(path, name, entry):
    """Merge into a VSCode mcp.json, preserving its existing inputs/servers and indent style."""
    data, indent = {}, "\t"
    if os.path.exists(path):
        raw = open(path).read()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = f"{path}.bak-{stamp}"
        shutil.copy2(path, backup)
        say(f"backed up {path} -> {backup}")
        try:
            data = json.loads(raw) if raw.strip() else {}
        except ValueError as e:
            say(f"refusing to write: {path} is not valid JSON ({e})")
            return False
        for line in raw.splitlines():          # keep whatever indent the file already uses
            if line[:1] in (" ", "\t"):
                indent = "  " if line[0] == " " else "\t"
                break
    data.setdefault("servers", {})[name] = {"type": "stdio", **entry}
    with open(path, "w") as f:
        json.dump(data, f, indent=indent)
        f.write("\n")
    say(f"wrote {name} into {path}")
    return True


def write_config(path, name, entry):
    """Fallback: merge the entry into a client's JSON config, keeping a timestamped backup."""
    path = os.path.expanduser(path)
    data = {}
    if os.path.exists(path):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = f"{path}.bak-{stamp}"
        shutil.copy2(path, backup)
        say(f"backed up {path} -> {backup}")
        try:
            data = json.load(open(path))
        except ValueError as e:
            say(f"refusing to write: {path} is not valid JSON ({e})")
            return False
    data.setdefault("mcpServers", {})[name] = entry
    with open(path, "w") as f:
        json.dump(data, f, indent=2)
    say(f"wrote {name} into {path}")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--deps", action="store_true", help="install runtime deps")
    ap.add_argument("--register", action="store_true", help="register with Claude Code")
    ap.add_argument("--link", nargs="?", const="~/.local/bin", metavar="DIR",
                    help="symlink the `awto-play` command onto PATH (default ~/.local/bin)")
    ap.add_argument("--vscode", nargs="?", const=True, metavar="PATH",
                    help="also register in VSCode's OWN mcp.json (its MCP panel is a separate "
                         "registry from Claude Code's — a server registered only with `claude mcp "
                         "add` will not appear there). Defaults to every VSCode config found.")
    ap.add_argument("--scope", default="user", choices=["local", "user", "project"],
                    help="claude mcp scope (default user = available in every project)")
    ap.add_argument("--name", default="awto-play", help="MCP server name (tools appear as "
                                                        "mcp__<name>__fetch etc.)")
    ap.add_argument("--port", type=int, help="pin the engine to a non-default PH_PORT")
    ap.add_argument("--print-config", action="store_true", help="print the JSON block and exit")
    ap.add_argument("--write-config", metavar="PATH",
                    help="merge the entry into an arbitrary MCP client config JSON")
    a = ap.parse_args()

    _utf8_io()
    os.makedirs(LOGDIR, exist_ok=True)
    name, entry = mcp_entry(a.name, a.port)

    if a.print_config:
        print(json.dumps({"mcpServers": {name: entry}}, indent=2))
        return 0

    say(f"awto-play install — repo {REPO}")
    say(f"python {sys.version.split()[0]} at {sys.executable}\n")

    if a.deps:
        install_deps()
    if a.link:
        say("\n── awto-play command ───────────────────────────────────────")
        link_cli(a.link)
    healthy = run_doctor()

    say("\n── MCP registration ────────────────────────────────────────")
    say(json.dumps({"mcpServers": {name: entry}}, indent=2))

    if a.vscode:
        say("\n── VSCode MCP registry (separate from Claude Code's) ───────")
        targets = vscode_targets(None if a.vscode is True else a.vscode)
        if not targets:
            say("no VSCode install found. Create a config via the Command Palette "
                "(\"MCP: Open User Configuration\"), then re-run with --vscode.")
        for t in targets:
            path, label = t if isinstance(t, tuple) else (t, "")
            if write_vscode(path, name, entry):
                say(f"    ^ {label}")
        if targets:
            say(f"\nwrote {len(targets)} VSCode config(s) — one per profile, because VSCode MCP "
                f"config is PER-PROFILE and a workspace only reads its own profile's file.")
            say("VSCode reads mcp.json at startup — reload the window "
                "(Command Palette -> Developer: Reload Window) to see it in the MCP panel.")

    if a.write_config:
        write_config(a.write_config, name, entry)
    elif a.register:
        okd, out = register_via_cli(name, entry, a.scope)
        if out:
            say(out)
        if okd:
            say(f"\nregistered as '{name}' ({a.scope} scope). Restart Claude Code, then check with:"
                f"\n  claude mcp list")
        else:
            say(f"\nCLI registration failed ({out or 'unknown'}). Paste the JSON above into your "
                f"client's config, or: python scripts/install.py --write-config ~/.claude.json")
    else:
        say("\n(no changes made — add --register to register with Claude Code, or --print-config "
            "to get the block for another client)")

    if not healthy:
        say("\nNOTE: preflight FAILED above — fix those first or the tools will error at call time.")
    say("\nprove it works:  python scripts/mcp_selftest.py")

    with open(os.path.join(LOGDIR, "install.log"), "w") as f:
        f.write("\n".join(_log) + "\n")
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
