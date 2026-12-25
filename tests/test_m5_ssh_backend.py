"""Tests for v2.12 M5: HostCatalog (`hosts.toml`) and SSHRemoteBackend."""
from __future__ import annotations

import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from simple_ar.core.artifacts import read_json
from simple_ar.core.budget import BudgetLedger
from simple_ar.core.process import ProcessSpec
from simple_ar.runtime import (
    ExecutionBackend,
    HostCatalog,
    HostProfile,
    SSHRemoteBackend,
)
from simple_ar.runtime.ssh_backend import RemoteExecResult, _extract_tar_gz_safe
from simple_ar.ui import Workspace


class _FakeProbeTransport:
    def __init__(self, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.commands: list[str] = []

    def exec_command(self, command: str, *, stdin_bytes=None, timeout_sec=60.0, on_chunk=None):
        self.commands.append(command)
        return RemoteExecResult(self.returncode, self.stdout, self.stderr)


class _LocalLoopbackSSHTransport:
    """Executes SSHRemoteBackend shell commands in a local temp directory (Linux/POSIX)."""

    def __init__(self) -> None:
        self.commands: list[str] = []

    def exec_command(self, command: str, *, stdin_bytes=None, timeout_sec=60.0, on_chunk=None):
        self.commands.append(command)
        completed = subprocess.run(
            ["/bin/sh", "-c", command],
            input=stdin_bytes,
            capture_output=True,
            timeout=timeout_sec,
            check=False,
        )
        if on_chunk is not None and completed.stdout:
            on_chunk("stdout", completed.stdout.decode("utf-8", errors="replace"))
        return RemoteExecResult(completed.returncode, completed.stdout, completed.stderr)


class TestM5SSHBackend(unittest.TestCase):
    def test_host_catalog_rejects_plaintext_password_and_redacts_public_summary(self) -> None:
        with self.assertRaises(ValueError):
            HostCatalog.from_mapping({
                "version": 1,
                "hosts": {"bad": {"host": "1.2.3.4", "password": "secret"}},
            })

        with patch.dict(os.environ, {"TEST_SSH_PW": "super-secret-value"}):
            catalog = HostCatalog.from_mapping({
                "version": 1,
                "hosts": {
                    "gpu-lab": {
                        "host": "gpu.example.edu",
                        "port": 2222,
                        "user": "researcher",
                        "password_env": "TEST_SSH_PW",
                        "remote_root": "/data/sar_runs",
                        "python": "/opt/venv/bin/python",
                        "read_only_mounts": {"datasets": "/data/public"},
                    }
                },
            })
            profile = catalog.get("gpu-lab")
            self.assertEqual(profile.auth_mode, "password_env")
            self.assertTrue(profile.credential_ready())
            summary = profile.public_summary()
            self.assertEqual(summary["host_id"], "gpu-lab")
            self.assertEqual(summary["read_only_mounts"], {"datasets": "/data/public"})
            self.assertNotIn("super-secret-value", str(summary))

    def test_probe_and_telemetry_parse_nvidia_smi(self) -> None:
        profile = HostProfile(host_id="lab-a100", host="lab.internal", user="alice")
        probe_out = (
            "OS=Linux x86_64\n"
            "PY=/usr/bin/python3\n"
            "UV=yes\n"
            "GPU_BEGIN\n"
            "NVIDIA A100-SXM4-80GB, 74, 40960, 81920\n"
            "NVIDIA A100-SXM4-80GB, 10, 2048, 81920\n"
            "GPU_END\n"
        ).encode("utf-8")
        transport = _FakeProbeTransport(stdout=probe_out)
        backend = SSHRemoteBackend(profile, transport=transport)
        self.assertIsInstance(backend, ExecutionBackend)

        caps = backend.probe()
        self.assertEqual(caps.backend_kind, "ssh")
        self.assertEqual(caps.host_id, "lab-a100")
        self.assertTrue(caps.uv_available)
        self.assertIn("NVIDIA A100-SXM4-80GB", caps.gpu_summary)
        self.assertIn("x2", caps.gpu_summary)

        tel_transport = _FakeProbeTransport(
            stdout=b"NVIDIA RTX 5090, 62, 4096, 8192\n"
        )
        tel = SSHRemoteBackend(profile, transport=tel_transport).telemetry()
        self.assertEqual(tel.status, "online")
        self.assertEqual(len(tel.gpus), 1)
        self.assertEqual(tel.gpus[0].utilization_pct, 62.0)

        offline = SSHRemoteBackend(profile, transport=_FakeProbeTransport(returncode=255, stderr=b"refused")).telemetry()
        self.assertEqual(offline.status, "offline")

    def test_extract_tar_rejects_path_traversal(self) -> None:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(name="../escape.txt")
            data = b"evil"
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                _extract_tar_gz_safe(buf.getvalue(), Path(tmp))

    @unittest.skipIf(os.name == "nt", "POSIX /bin/sh loopback test runs on Linux/Paratera")
    def test_full_sync_run_pull_and_budget_settlement_loopback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_ws = base / "local_task" / "workspace"
            local_ws.mkdir(parents=True)
            out_dir = base / "local_task" / "tools" / "processes" / "inv-1"
            remote_root = base / "remote_root"
            remote_root.mkdir()

            script = local_ws / "train.py"
            script.write_text(
                "import pathlib; print('epoch 1/1 loss=0.123'); "
                "pathlib.Path('metrics.json').write_text('{\"acc\": 0.95}', encoding='utf-8')\n",
                encoding="utf-8",
            )

            profile = HostProfile(
                host_id="loopback-gpu",
                host="127.0.0.1",
                remote_root=str(remote_root),
                python=sys.executable,
            )
            backend = SSHRemoteBackend(
                profile,
                task_id="exp-01",
                local_workspace=local_ws,
                transport=_LocalLoopbackSSHTransport(),
            )
            ledger = BudgetLedger({"process_invocations": 3}, storage_path=base / "budget.json")
            progress_lines: list[str] = []
            spec = ProcessSpec(
                argv=["python", str(script)],
                cwd=local_ws,
                timeout_sec=30.0,
                output_dir=out_dir,
                invocation_id="inv-1",
            )
            result = backend.run(
                spec,
                budget_ledger=ledger,
                progress_callback=lambda elapsed, stream, line: progress_lines.append(f"{stream}:{line}"),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("epoch 1/1 loss=0.123", result.stdout)
            # Remote artifact was synced back to local workspace!
            self.assertTrue((local_ws / "metrics.json").is_file())
            self.assertIn("0.95", (local_ws / "metrics.json").read_text(encoding="utf-8"))
            # Durable local receipt & budget settlement verified.
            receipt = read_json(out_dir / "invocation.json")
            self.assertEqual(receipt["launch_transport"], "ssh_remote.v1")
            self.assertEqual(receipt["execution_host"], "loopback-gpu")
            self.assertEqual(ledger.snapshot()["remaining"]["process_invocations"], 2)
            self.assertTrue(any("syncing workspace" in line for line in progress_lines))

            # Second prepare_workspace skips unchanged files (incremental push).
            second_push = backend.prepare_workspace(local_ws)
            self.assertEqual(second_push.files_transferred, 0)
            self.assertEqual(second_push.note, "up-to-date")

            # Files larger than max_pull_file_mb stay on the remote host without blocking pull.
            small_limit_profile = HostProfile(
                host_id="loopback-gpu",
                host="127.0.0.1",
                remote_root=str(remote_root),
                python=sys.executable,
                max_pull_file_mb=1.0,
            )
            big_backend = SSHRemoteBackend(
                small_limit_profile,
                task_id="exp-01",
                local_workspace=local_ws,
                transport=_LocalLoopbackSSHTransport(),
            )
            remote_ws_path = Path(big_backend.remote_workspace)
            (remote_ws_path / "giant_checkpoint.bin").write_bytes(b"0" * (2 * 1024 * 1024))
            (remote_ws_path / "summary.json").write_text('{"ok": true}', encoding="utf-8")
            pull = big_backend.collect_artifacts(local_ws)
            self.assertTrue((local_ws / "summary.json").is_file())
            self.assertFalse((local_ws / "giant_checkpoint.bin").exists())
            self.assertIn("retained 1 large file(s)", pull.note)

    def test_ui_workspace_lists_hosts_from_hosts_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "hosts.toml"
            cfg.write_text(
                'version = 1\n[hosts.paratera]\nhost = "ssh.zw1.paratera.com"\nport = 2222\n'
                'user = "root"\npassword_env = "PARATERA_PW"\nremote_root = "/tmp/sar"\n',
                encoding="utf-8",
            )
            ws = Workspace(root, [], root / "tasks")
            with patch.dict(os.environ, {"SIMPLE_AR_HOSTS_CONFIG": str(cfg)}):
                listing = ws.hosts()
            self.assertEqual(len(listing["hosts"]), 1)
            self.assertEqual(listing["hosts"][0]["host_id"], "paratera")


if __name__ == "__main__":
    unittest.main()
