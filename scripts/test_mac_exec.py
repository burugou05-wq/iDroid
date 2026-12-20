# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for tools/mac-exec.py."""

import importlib.util
import io
import os
import plistlib
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL_PATH = os.path.join(REPO_ROOT, "tools", "mac-exec.py")

spec = importlib.util.spec_from_file_location("mac_exec", TOOL_PATH)
mac_exec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mac_exec)


def make_launchd_cache(root: str, extra: dict | None = None) -> str:
    path = os.path.join(root, mac_exec.CACHE_REL)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {"LaunchDaemons": dict(extra or {})}
    with open(path, "wb") as f:
        plistlib.dump(data, f, fmt=plistlib.FMT_BINARY)
    return path


class MacExecTests(unittest.TestCase):
    def test_resolve_root_targets_mac_for_app(self):
        self.assertEqual(mac_exec.resolve_root("app"), "/data/user/0/dev.idroid.panel/files/mac/root")
        self.assertEqual(mac_exec.resolve_root("shell"), "/data/local/tmp/idroid/root")
        self.assertEqual(mac_exec.resolve_root("app", "/custom/root/"), "/custom/root")

    def test_patch_launchd_cache_preserves_entries_and_is_idempotent(self):
        raw = plistlib.dumps(
            {"LaunchDaemons": {"/System/Library/LaunchDaemons/keep.plist": {"Label": "keep"}}},
            fmt=plistlib.FMT_BINARY,
        )
        key, job = mac_exec.build_job_plist("darwin", "Aqua")
        patched, changed = mac_exec.patch_launchd_cache(raw, key, job)
        self.assertTrue(changed)

        doc = plistlib.loads(patched)
        self.assertEqual(doc["LaunchDaemons"]["/System/Library/LaunchDaemons/keep.plist"], {"Label": "keep"})
        self.assertEqual(doc["LaunchDaemons"][key]["Label"], mac_exec.JOB_LABEL)
        self.assertEqual(doc["LaunchDaemons"][key]["LimitLoadToSessionType"], "Aqua")

        same, changed_again = mac_exec.patch_launchd_cache(patched, key, job)
        self.assertFalse(changed_again)
        self.assertEqual(same, patched)

        # Switching from Aqua LaunchAgent to LaunchDaemon removes the old key.
        dkey, djob = mac_exec.build_job_plist("root", "daemon")
        switched, switched_changed = mac_exec.patch_launchd_cache(patched, dkey, djob)
        self.assertTrue(switched_changed)
        switched_doc = plistlib.loads(switched)
        self.assertNotIn(key, switched_doc["LaunchDaemons"])
        self.assertEqual(switched_doc["LaunchDaemons"][dkey]["UserName"], "root")

        removed, removed_changed = mac_exec.patch_launchd_cache(switched, None, None)
        self.assertTrue(removed_changed)
        removed_doc = plistlib.loads(removed)
        self.assertNotIn(dkey, removed_doc["LaunchDaemons"])
        self.assertIn("/System/Library/LaunchDaemons/keep.plist", removed_doc["LaunchDaemons"])

    def test_build_request_script_quotes_arguments_and_validates_env(self):
        script = mac_exec.build_request_script(
            ["printf", "%s", "hello; world 'quoted'"],
            cwd="/tmp/a b",
            env=["FOO=bar baz"],
        )
        self.assertIn("cd '/tmp/a b' || exit 126", script)
        self.assertIn("export FOO='bar baz'", script)
        self.assertIn("printf %s 'hello; world '\"'\"'quoted'\"'\"''", script)

        with self.assertRaises(ValueError):
            mac_exec.build_request_script(["true"], env=["MISSING_EQUALS"])
        with self.assertRaises(ValueError):
            mac_exec.build_request_script(["true"], env=["1BAD=x"])
        with self.assertRaises(ValueError):
            mac_exec.build_request_script([])

    def test_install_status_uninstall_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "root")
            cache_path = make_launchd_cache(root, {"keep": {"Label": "keep"}})
            with mock.patch.dict(os.environ, {"IDROID_LOCAL_DIR": tmp}, clear=False):
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(mac_exec.main(["--target", "local", "install"]), 0)
                self.assertTrue(os.path.isfile(root + mac_exec.AGENT_PATH))
                self.assertTrue(os.path.isfile(root + mac_exec.JOB_KEY))
                self.assertTrue(os.path.isdir(root + mac_exec.QUEUE_PATH + "/req"))
                self.assertTrue(os.path.isdir(root + mac_exec.QUEUE_PATH + "/res"))

                status_out = io.StringIO()
                with redirect_stdout(status_out):
                    self.assertEqual(mac_exec.main(["--target", "local", "status"]), 0)
                self.assertIn(mac_exec.JOB_KEY, status_out.getvalue())

                uninstall_out = io.StringIO()
                with redirect_stdout(uninstall_out):
                    self.assertEqual(mac_exec.main(["--target", "local", "uninstall"]), 0)
                self.assertFalse(os.path.exists(root + mac_exec.AGENT_PATH))
                self.assertFalse(os.path.exists(root + mac_exec.JOB_KEY))
                self.assertFalse(os.path.exists(root + mac_exec.QUEUE_PATH))

                with open(cache_path, "rb") as f:
                    doc = plistlib.loads(f.read())
                self.assertEqual(doc["LaunchDaemons"], {"keep": {"Label": "keep"}})

                status_after = io.StringIO()
                with redirect_stdout(status_after):
                    self.assertEqual(mac_exec.main(["--target", "local", "status"]), 1)

    def test_exec_roundtrip_with_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "root")
            queue = os.path.join(root, mac_exec.QUEUE_PATH.lstrip("/"))
            os.makedirs(queue, exist_ok=True)
            worker_path = os.path.join(tmp, "worker.sh")
            with open(worker_path, "w", encoding="utf-8") as f:
                f.write(mac_exec.guest_worker_script(queue_path=queue))

            proc = subprocess.Popen(
                ["/bin/sh", worker_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                with mock.patch.dict(os.environ, {"IDROID_LOCAL_DIR": tmp}, clear=False):
                    # Capture binary stdout/stderr buffers used by cmd_exec.
                    out_buf = io.BytesIO()
                    err_buf = io.BytesIO()
                    fake_out = mock.Mock(buffer=out_buf)
                    fake_err = mock.Mock(buffer=err_buf)
                    with mock.patch.object(mac_exec.sys, "stdout", fake_out), \
                         mock.patch.object(mac_exec.sys, "stderr", fake_err):
                        rc = mac_exec.main([
                            "--target", "local",
                            "exec", "--cwd", tmp, "--env", "MSG=hi there",
                            "--shell", "--timeout", "5",
                            "--", 'printf "%s\\n" "$MSG"; printf "warn\\n" >&2; pwd; exit 7',
                        ])
                    self.assertEqual(rc, 7)
                    self.assertEqual(out_buf.getvalue().decode("utf-8"), f"hi there\n{tmp}\n")
                    self.assertEqual(err_buf.getvalue().decode("utf-8"), "warn\n")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    def test_exec_timeout_returns_124_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "root")
            req_dir = root + mac_exec.QUEUE_PATH + "/req"
            os.makedirs(req_dir, exist_ok=True)
            with mock.patch.dict(os.environ, {"IDROID_LOCAL_DIR": tmp}, clear=False):
                err = io.StringIO()
                with redirect_stderr(err):
                    rc = mac_exec.main([
                        "--target", "local",
                        "exec", "--timeout", "0.3", "--", "echo", "hi",
                    ])
                self.assertEqual(rc, 124)
                self.assertIn("timed out", err.getvalue())
                self.assertEqual(os.listdir(req_dir), [])


if __name__ == "__main__":
    unittest.main()
