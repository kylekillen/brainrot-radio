#!/usr/bin/env python3
"""Seatbelt box for the web-reading claude steps. Copied 2026-11-28 from
observer-system observer/mcp/sandbox.py (agent profile only) when that system was retired."""
from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import sys
from pathlib import Path

#: Directory markers that make anything beneath them off-limits to READ —
#: mirrors ``workbench.SECRET_DIR_MARKERS`` but expressed as Seatbelt regex
#: (path-component boundaries, not Python ``Path.parts`` membership).
_SECRET_DIR_REGEXES = (
    r"/\.ssh(/|$)",
    r"/\.aws(/|$)",
    r"/\.gnupg(/|$)",
    r"/personal-os(/|$)",
)
#: File-suffix / exact-name / prefix patterns — mirrors
#: ``workbench.SECRET_SUFFIXES`` / ``SECRET_EXACT_NAMES`` / the
#: ``id_rsa``-style prefix list.
_SECRET_FILE_REGEXES = (
    r"\.pem$", r"\.key$", r"\.p12$", r"\.pfx$",
    r"/\.env[^/]*$",
    r"/credentials\.json$", r"/token\.json$",
    r"/\.netrc$", r"/\.npmrc$", r"/\.pypirc$",
    r"/id_rsa[^/]*$", r"/id_ed25519[^/]*$", r"/id_ecdsa[^/]*$", r"/id_dsa[^/]*$",
)

#: Device nodes commands routinely need to WRITE to (redirection targets,
#: ttys) — read access to devices is already covered by the blanket
#: ``(allow file-read*)``. Without this, ordinary commands like
#: ``git status`` (which probes ``/dev/null``) fail inside the sandbox —
#: measured directly, not assumed.
_WRITABLE_DEVICES = ("/dev/null", "/dev/zero", "/dev/tty", "/dev/dtracehelper")


def is_available() -> bool:
    """True only on macOS with ``sandbox-exec`` on PATH. False anywhere else
    (Linux CI, a future non-Mac host) — callers must treat False as "run
    unsandboxed," never as an error."""
    return platform.system() == "Darwin" and shutil.which("sandbox-exec") is not None


def _sb_regex(patterns: tuple[str, ...]) -> str:
    quoted = " ".join(f'#"{p}"' for p in patterns)
    return f"(regex {quoted})"


#: Home-relative trees denied for read AND write inside an agent profile.
_AGENT_DENY_REL = (
    ".config", ".ssh", ".aws", ".gnupg", ".kube", ".docker",
    ".observer/secrets", "family-finance",
)
#: Home-relative trees denied for read only (personal material).
_AGENT_PRIVATE_REL = (
    "house/family", "house/travel", "house/screenwriting", "house/creative", "house/research",
    "house/ventures", "house/writing", "house/archive", "house/meetings", "Documents", "Desktop",
    "Downloads", "Library/Messages", "Library/Mail",
)
#: Home-relative trees the CLI itself writes to (session state, caches).
_AGENT_STATE_REL = (".claude", ".cache", ".npm", ".local/share", "Library/Caches")
#: Env names kept by :func:`agent_env` before the caller's own additions.
_AGENT_ENV_ALLOW = (
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TERM", "TMPDIR",
)


def build_agent_profile(
    write_paths: list[Path], *, allow_network: bool = True,
    extra_deny: list[Path] | None = None,
) -> str:
    """Seatbelt source for a web-reading agent: broad reads minus credential
    stores (:data:`_AGENT_DENY_REL`, ``extra_deny``, plus the secret-marker
    regexes shared with :func:`build_profile`), writes only to
    ``write_paths`` + the CLI state dirs + temp. The ``deny`` rules come after
    the ``allow`` rules and are more specific, so they win (see module
    docstring) — including a ``write_paths`` entry that sits under a denied
    tree, which is therefore refused rather than silently honoured."""
    home = Path.home()
    deny = [home / rel for rel in _AGENT_DENY_REL] + list(extra_deny or [])
    private = " ".join(f'(subpath "{(home / rel).resolve()}")' for rel in _AGENT_PRIVATE_REL)
    deny_subpaths = " ".join(f'(subpath "{d.resolve()}")' for d in deny)
    not_denied = " ".join(f'(require-not (subpath "{d.resolve()}"))' for d in deny)
    writable = [Path(p) for p in write_paths] + [home / rel for rel in _AGENT_STATE_REL]
    tmpdir = os.environ.get("TMPDIR")
    if tmpdir:
        writable.append(Path(tmpdir))
    write_subpaths = "\n  ".join(
        f'(subpath "{p.resolve()}")' for p in writable
    ) + '\n  (subpath "/private/tmp")\n  (subpath "/private/var/folders")'
    claude_json = re.escape(str(home.resolve() / ".claude.json"))
    devices = " ".join(f'(literal "{d}")' for d in _WRITABLE_DEVICES)
    network = (
        "(allow network-outbound)\n(allow network-inbound)\n(allow system-socket)"
        if allow_network else "(deny network*)"
    )
    return f"""(version 1)
(deny default)
(allow process-fork)
(allow process-exec)
(allow file-read*)
(allow file-write*
  {write_subpaths}
  (regex #"^{claude_json}"))
(deny file-read* {deny_subpaths})
(deny file-write* {deny_subpaths})
(deny file-read* {_sb_regex(_SECRET_DIR_REGEXES)})
(deny file-read* {_sb_regex(_SECRET_FILE_REGEXES)})
(deny file-write* {_sb_regex(_SECRET_DIR_REGEXES)})
(deny file-write* {_sb_regex(_SECRET_FILE_REGEXES)})
;; Kyle's private material: nothing the show needs, and the box has network
(deny file-read* {private})
(deny file-read* (require-all (subpath "{home.resolve()}/.claude/projects") (require-not (regex #"/\\.claude/projects($|/[^/]*brainrot)"))))
(deny file-read* (literal "{home.resolve()}/.claude/history.jsonl"))
;; no planting settings, hooks, skills or memory that a later session would load
(deny file-write* (regex #"/\\.claude/(settings[^/]*|CLAUDE\\.md)$") (regex #"/\\.claude/(hooks|skills|commands|agents|plugins)(/|$)") (regex #"/\\.claude/projects/[^/]+/memory(/|$)"))
;; CA bundles are public and end in .pem — without this the `.pem$` rule above
;; breaks TLS for every subprocess (python/yt-dlp: CERTIFICATE_VERIFY_FAILED,
;; measured 2026-10-26). Never re-opens a credential-store tree.
(allow file-read*
  (require-all
    (regex #"/(cacert|cert|ca-bundle|ca-certificates)\\.(pem|crt)$")
    {not_denied}))
(allow file-write-data {devices})
(allow file-ioctl {devices})
(allow sysctl-read)
(allow mach-lookup)
(allow signal (target self))
{network}
"""


def agent_env(
    environ: dict | None = None, *, extra_keep: tuple[str, ...] = (),
) -> dict:
    """``env -i`` plus an allowlist: only :data:`_AGENT_ENV_ALLOW` and
    ``extra_keep`` names that are actually set. Everything else (``GH_TOKEN``,
    API keys, ``OBSERVER_*``) is dropped."""
    src = os.environ if environ is None else environ
    keep = set(_AGENT_ENV_ALLOW) | set(extra_keep)
    return {k: v for k, v in src.items() if k in keep}


def agent_argv(
    argv: list[str], write_paths: list[Path], *, allow_network: bool = True,
) -> list[str]:
    """``sandbox-exec -p <agent profile> <argv...>``. Caller checks
    :func:`is_available` first."""
    return ["sandbox-exec", "-p",
            build_agent_profile(write_paths, allow_network=allow_network), *argv]


def _main(args: list[str]) -> int:
    """``agent_sandbox.py exec --write DIR [--keep-env NAME]... -- CMD...``. Exit 69 when
    sandbox-exec is missing; never runs CMD unfenced."""
    ap = argparse.ArgumentParser(prog="agent_sandbox")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("exec")
    ex.add_argument("--write", action="append", default=[], metavar="DIR")
    ex.add_argument("--keep-env", action="append", default=[], metavar="NAME")
    ex.add_argument("argv", nargs=argparse.REMAINDER)
    sub.add_parser("available")
    ns = ap.parse_args(args)
    if not is_available():
        print("agent_sandbox: sandbox-exec unavailable", file=sys.stderr)
        return 69
    if ns.cmd == "available":
        print("sandbox-exec-ok")
        return 0
    cmd = ns.argv[1:] if ns.argv[:1] == ["--"] else ns.argv
    full = agent_argv(cmd, [Path(w) for w in ns.write])
    os.execvpe(full[0], full, agent_env(extra_keep=tuple(ns.keep_env)))
    return 70


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
