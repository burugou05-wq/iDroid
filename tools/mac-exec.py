#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run non-interactive commands inside a booted macOS guest over adb.

This avoids driving Terminal.app over touch/keyboard automation when testing
from a computer or coding agent. It is opt-in and uses no TCP ports: requests
and responses move through /private/var/tmp/idroid-mac-exec inside the guest
root via `adb shell` (with `run-as dev.idroid.panel` for IDROID_TARGET=app).

Subcommands:
  install [--user NAME] [--session TYPE]  Install the opt-in launchd job
  uninstall                               Remove the job and queue directory
  status                                  Show install state and heartbeat
  exec [options] -- CMD [ARG...]          Run a command in the booted guest
"""

import argparse
import os
import plistlib
import shlex
import subprocess
import sys
import tempfile
import time
import uuid

PKG = "dev.idroid.panel"
SHELL_DIR = "/data/local/tmp/idroid"
APP_DIR = f"/data/user/0/{PKG}/files"

JOB_LABEL = "dev.idroid.mac-exec"
JOB_KEY = f"/System/Library/LaunchAgents/{JOB_LABEL}.plist"
DAEMON_JOB_KEY = f"/System/Library/LaunchDaemons/{JOB_LABEL}.plist"
AGENT_PATH = "/usr/local/libexec/idroid-mac-exec"
QUEUE_PATH = "/private/var/tmp/idroid-mac-exec"
CACHE_REL = "System/Library/xpc/launchd.plist"

DEFAULT_USER = "darwin"
DEFAULT_SESSION = "Aqua"
DEFAULT_TIMEOUT = 30.0
POLL_INTERVAL = 0.25


def guest_worker_script(queue_path: str = QUEUE_PATH) -> str:
    """Return the POSIX sh worker that runs inside the macOS guest."""
    q = shlex.quote(queue_path)
    return f"""#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Opt-in non-interactive command runner for tools/mac-exec.py.
set -u
export PATH="/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:${{PATH:-}}"
Q={q}
REQ="$Q/req"
RES="$Q/res"
mkdir -p "$REQ" "$RES"
chmod 777 "$Q" "$REQ" "$RES" 2>/dev/null || true

touch_hb() {{
  date +%s > "$Q/heartbeat.tmp" 2>/dev/null || return 0
  mv -f "$Q/heartbeat.tmp" "$Q/heartbeat" 2>/dev/null || true
}}

touch_hb
while :; do
  found=0
  for f in "$REQ"/*.sh; do
    [ -e "$f" ] || continue
    found=1
    id=$(basename "$f" .sh)
    work="$REQ/$id.work"
    mv "$f" "$work" 2>/dev/null || continue
    out="$RES/$id.out"
    err="$RES/$id.err"
    rcfile="$RES/$id.rc"
    donefile="$RES/$id.done"
    /bin/sh "$work" >"$out" 2>"$err"
    rc=$?
    rm -f "$work"
    printf '%s\\n' "$rc" > "$rcfile.tmp"
    mv -f "$rcfile.tmp" "$rcfile"
    chmod 644 "$out" "$err" "$rcfile" 2>/dev/null || true
    : > "$donefile.tmp"
    chmod 644 "$donefile.tmp" 2>/dev/null || true
    mv -f "$donefile.tmp" "$donefile"
    touch_hb
  done
  if [ "$found" -eq 0 ]; then
    touch_hb
    sleep 0.25
  fi
done
"""


def build_job_plist(user: str, session: str, agent_path: str = AGENT_PATH) -> tuple[str, dict]:
    """Return (launchd cache key, job dictionary) for the mac-exec helper."""
    if session == "daemon":
        key = DAEMON_JOB_KEY
        job = {
            "Label": JOB_LABEL,
            "UserName": user,
            "ProgramArguments": ["/bin/sh", agent_path],
            "RunAtLoad": True,
            "KeepAlive": True,
            "StandardErrorPath": f"{QUEUE_PATH}/agent.log",
        }
    else:
        key = JOB_KEY
        job = {
            "Label": JOB_LABEL,
            "ProgramArguments": ["/bin/sh", agent_path],
            "LimitLoadToSessionType": session,
            "RunAtLoad": True,
            "KeepAlive": True,
            "StandardErrorPath": f"{QUEUE_PATH}/agent.log",
        }
    return key, job


def patch_launchd_cache(raw: bytes, job_key: str | None, job: dict | None) -> tuple[bytes, bool]:
    """Add, update, or remove dev.idroid.mac-exec in a launchd.plist cache.

    Preserves all unrelated entries. Returns (new_bytes, changed).
    """
    cache = plistlib.loads(raw)
    daemons = cache.get("LaunchDaemons")
    if not isinstance(daemons, dict):
        raise ValueError("launchd.plist is missing LaunchDaemons dictionary")

    changed = False
    for k in (JOB_KEY, DAEMON_JOB_KEY):
        if k != job_key and k in daemons:
            del daemons[k]
            changed = True

    if job_key is not None and job is not None:
        if daemons.get(job_key) != job:
            daemons[job_key] = job
            changed = True

    if not changed:
        return raw, False
    return plistlib.dumps(cache, fmt=plistlib.FMT_BINARY), True


def build_request_script(command: list[str], cwd: str | None = None, shell: bool = False,
                         env: list[str] | None = None) -> str:
    """Build the POSIX sh snippet executed for a single request."""
    if not command:
        raise ValueError("command must not be empty")
    lines = ["set -u"]
    if cwd:
        lines.append(f"cd {shlex.quote(cwd)} || exit 126")
    for item in env or []:
        if "=" not in item:
            raise ValueError(f"invalid --env entry (expected KEY=VALUE): {item!r}")
        k, v = item.split("=", 1)
        if not k or not all(ch.isalnum() or ch == "_" for ch in k) or k[0].isdigit():
            raise ValueError(f"invalid environment variable name: {k!r}")
        lines.append(f"export {k}={shlex.quote(v)}")
    if shell:
        lines.append(" ".join(command))
    else:
        lines.append(" ".join(shlex.quote(part) for part in command))
    return "\n".join(lines) + "\n"


def resolve_target(target: str | None = None) -> str:
    value = target or os.environ.get("IDROID_TARGET") or "shell"
    if value not in ("shell", "app", "local"):
        raise ValueError(f"IDROID_TARGET={value}: expected shell, app or local")
    return value


def resolve_root(target: str, root_override: str | None = None) -> str:
    if root_override:
        return root_override.rstrip("/")
    if target == "local":
        base = os.environ.get("IDROID_LOCAL_DIR") or os.path.join(os.getcwd(), "work/local")
        return os.path.abspath(base) + "/root"
    if target == "app":
        return f"{APP_DIR}/mac/root"
    return f"{SHELL_DIR}/root"


class DeviceIO:
    """Thin transport over adb shell (or local sh for IDROID_TARGET=local)."""

    def __init__(self, target: str, serial: str | None = None, root_override: str | None = None):
        self.target = resolve_target(target)
        self.serial = serial or os.environ.get("ANDROID_SERIAL") or "emulator-5554"
        self.root = resolve_root(self.target, root_override)

    def _adb_base(self) -> list[str]:
        return ["adb", "-s", self.serial]

    def shell(self, cmd: str, check: bool = True, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
        if self.target == "local":
            return subprocess.run(
                ["sh", "-c", cmd],
                input=input_bytes,
                capture_output=True,
                check=check,
            )
        adb_cmd = self._adb_base() + ["shell"]
        if self.target == "app":
            adb_cmd += ["run-as", PKG]
        adb_cmd += ["sh"]
        return subprocess.run(
            adb_cmd,
            input=(cmd + "\n").encode("utf-8") if input_bytes is None else input_bytes,
            capture_output=True,
            check=check,
        )

    def read_file(self, guest_rel: str) -> bytes | None:
        path = f"{self.root}/{guest_rel.lstrip('/')}"
        if self.target == "local":
            if not os.path.exists(path):
                return None
            with open(path, "rb") as f:
                return f.read()
        res = self.shell(f"cat {shlex.quote(path)} 2>/dev/null", check=False)
        if res.returncode != 0:
            return None
        return res.stdout

    def write_file_atomic(self, guest_rel: str, data: bytes, mode: str = "644") -> None:
        path = f"{self.root}/{guest_rel.lstrip('/')}"
        parent = os.path.dirname(path)
        if self.target == "local":
            os.makedirs(parent, exist_ok=True)
            tmp = f"{path}.tmp.{os.getpid()}"
            with open(tmp, "wb") as f:
                f.write(data)
            os.chmod(tmp, int(mode, 8))
            os.replace(tmp, path)
            return

        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(data)
            local_tmp = f.name
        remote_stage = f"/data/local/tmp/idroid-mac-exec-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        try:
            subprocess.run(
                self._adb_base() + ["push", "-q", local_tmp, remote_stage],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            tmp_dst = f"{path}.new"
            self.shell(
                f"mkdir -p {shlex.quote(parent)} && "
                f"cp {shlex.quote(remote_stage)} {shlex.quote(tmp_dst)} && "
                f"chmod {mode} {shlex.quote(tmp_dst)} && "
                f"mv -f {shlex.quote(tmp_dst)} {shlex.quote(path)}"
            )
        finally:
            os.unlink(local_tmp)
            subprocess.run(
                self._adb_base() + ["shell", "rm", "-f", remote_stage],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def remove_paths(self, guest_rels: list[str]) -> None:
        paths = [shlex.quote(f"{self.root}/{rel.lstrip('/')}") for rel in guest_rels]
        if self.target == "local":
            for rel in guest_rels:
                full = f"{self.root}/{rel.lstrip('/')}"
                if os.path.isdir(full):
                    import shutil
                    shutil.rmtree(full, ignore_errors=True)
                elif os.path.exists(full):
                    os.unlink(full)
            return
        self.shell("rm -rf " + " ".join(paths), check=False)


def cmd_install(io: DeviceIO, args: argparse.Namespace) -> int:
    raw = io.read_file(CACHE_REL)
    if raw is None:
        print(f"error: {io.root}/{CACHE_REL} not found", file=sys.stderr)
        return 1
    job_key, job = build_job_plist(args.user, args.session)
    new_raw, changed = patch_launchd_cache(raw, job_key, job)

    io.write_file_atomic(AGENT_PATH, guest_worker_script().encode("utf-8"), mode="755")
    io.shell(
        f"mkdir -p {shlex.quote(io.root + QUEUE_PATH + '/req')} "
        f"{shlex.quote(io.root + QUEUE_PATH + '/res')} && "
        f"chmod 777 {shlex.quote(io.root + QUEUE_PATH)} "
        f"{shlex.quote(io.root + QUEUE_PATH + '/req')} "
        f"{shlex.quote(io.root + QUEUE_PATH + '/res')}"
    )
    if changed:
        io.write_file_atomic(CACHE_REL, new_raw, mode="644")
    # Also write the matching on-disk plist (mirrors syncMacInputJob in fwprep),
    # removing the opposite session's plist if switching modes.
    other_key = DAEMON_JOB_KEY if job_key == JOB_KEY else JOB_KEY
    io.remove_paths([other_key])
    io.write_file_atomic(job_key, plistlib.dumps(job, fmt=plistlib.FMT_XML), mode="444")
    state = "installed" if changed else "updated helper (launchd job already registered)"
    print(f"{state}: {job_key} (user={args.user}, session={args.session})")
    print("Restart the macOS guest to start the helper.")
    return 0


def cmd_uninstall(io: DeviceIO, _args: argparse.Namespace) -> int:
    raw = io.read_file(CACHE_REL)
    removed_job = False
    if raw is not None:
        new_raw, removed_job = patch_launchd_cache(raw, None, None)
        if removed_job:
            io.write_file_atomic(CACHE_REL, new_raw, mode="644")
    io.remove_paths([AGENT_PATH, QUEUE_PATH, JOB_KEY, DAEMON_JOB_KEY])
    msg = "removed job and queue" if removed_job else "cleaned helper and queue (job was not registered)"
    print(f"uninstalled: {msg}")
    return 0


def cmd_status(io: DeviceIO, _args: argparse.Namespace) -> int:
    raw = io.read_file(CACHE_REL)
    if raw is None:
        print(f"missing launchd cache: {io.root}/{CACHE_REL}")
        return 1
    cache = plistlib.loads(raw)
    daemons = cache.get("LaunchDaemons") or {}
    installed_key = next((k for k in (JOB_KEY, DAEMON_JOB_KEY) if k in daemons), None)
    hb_raw = io.read_file(f"{QUEUE_PATH}/heartbeat")
    hb_text = hb_raw.decode("utf-8", errors="replace").strip() if hb_raw else None
    print(f"target: {io.target}")
    print(f"root: {io.root}")
    print(f"job: {installed_key or 'not installed'}")
    if hb_text and hb_text.isdigit():
        age = max(0, int(time.time()) - int(hb_text))
        print(f"heartbeat: {hb_text} ({age}s ago)")
    else:
        print("heartbeat: none")
    return 0 if installed_key else 1


def cmd_exec(io: DeviceIO, args: argparse.Namespace) -> int:
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        print("error: no command specified", file=sys.stderr)
        return 2

    req_id = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
    req_rel = f"{QUEUE_PATH}/req/{req_id}.sh"
    res_prefix = f"{QUEUE_PATH}/res/{req_id}"
    done_path = f"{io.root}{res_prefix}.done"

    script = build_request_script(command, cwd=args.cwd, shell=args.shell, env=args.env)
    io.write_file_atomic(req_rel, script.encode("utf-8"), mode="644")

    deadline = time.monotonic() + args.timeout
    try:
        while time.monotonic() < deadline:
            if io.target == "local":
                exists = os.path.exists(done_path)
            else:
                res = io.shell(f"test -e {shlex.quote(done_path)}", check=False)
                exists = res.returncode == 0
            if exists:
                out = io.read_file(f"{res_prefix}.out") or b""
                err = io.read_file(f"{res_prefix}.err") or b""
                rc_raw = io.read_file(f"{res_prefix}.rc") or b"1"
                if out:
                    sys.stdout.buffer.write(out)
                    sys.stdout.buffer.flush()
                if err:
                    sys.stderr.buffer.write(err)
                    sys.stderr.buffer.flush()
                try:
                    return int(rc_raw.decode("utf-8", errors="replace").strip())
                except ValueError:
                    return 1
            time.sleep(POLL_INTERVAL)
        print(
            f"error: timed out after {args.timeout:.1f}s waiting for {JOB_LABEL} "
            "(is it installed and is the macOS guest running?)",
            file=sys.stderr,
        )
        return 124
    finally:
        io.remove_paths([
            req_rel,
            f"{QUEUE_PATH}/req/{req_id}.work",
            f"{res_prefix}.out",
            f"{res_prefix}.err",
            f"{res_prefix}.rc",
            f"{res_prefix}.rc.tmp",
            f"{res_prefix}.done",
            f"{res_prefix}.done.tmp",
        ])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run non-interactive commands inside a booted macOS guest over adb.",
    )
    parser.add_argument(
        "--target",
        choices=("shell", "app", "local"),
        default=None,
        help="Device target (default: $IDROID_TARGET or shell)",
    )
    parser.add_argument(
        "--serial",
        default=None,
        help="adb device serial (default: $ANDROID_SERIAL or emulator-5554)",
    )
    parser.add_argument(
        "--root",
        default=None,
        help="Override guest root path (default: files/mac/root for app, .../root for shell/local)",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_install = sub.add_parser("install", help="Install the opt-in launchd job")
    p_install.add_argument("--user", default=DEFAULT_USER, help=f"User for daemon mode (default: {DEFAULT_USER})")
    p_install.add_argument(
        "--session",
        choices=("Aqua", "daemon"),
        default=DEFAULT_SESSION,
        help="Aqua LaunchAgent (logged-in GUI session) or LaunchDaemon (default: Aqua)",
    )
    p_install.set_defaults(func=cmd_install)

    p_uninstall = sub.add_parser("uninstall", help="Remove the launchd job and queue directory")
    p_uninstall.set_defaults(func=cmd_uninstall)

    p_status = sub.add_parser("status", help="Show install state and heartbeat")
    p_status.set_defaults(func=cmd_status)

    p_exec = sub.add_parser("exec", help="Execute a command in the booted macOS guest")
    p_exec.add_argument("--cwd", default=None, help="Working directory inside the guest")
    p_exec.add_argument("--env", action="append", default=[], metavar="KEY=VALUE", help="Environment variable")
    p_exec.add_argument("--shell", action="store_true", help="Pass arguments as a raw POSIX shell string")
    p_exec.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help=f"Timeout in seconds (default: {DEFAULT_TIMEOUT:g})")
    p_exec.add_argument("command", nargs=argparse.REMAINDER, help="Command to run (prefix with --)")
    p_exec.set_defaults(func=cmd_exec)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    io = DeviceIO(target=args.target, serial=args.serial, root_override=args.root)
    return args.func(io, args)


if __name__ == "__main__":
    raise SystemExit(main())
