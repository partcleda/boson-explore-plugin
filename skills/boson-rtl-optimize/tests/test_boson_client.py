import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import boson_client  # noqa: E402


class _MockControlServer:
    """Minimal protocol v2 Unix-socket mock matching boson's control.sock."""

    def __init__(self, control_dir: Path, *, legacy_no_stop: bool = False) -> None:
        self.control_dir = control_dir
        self.control_dir.mkdir(parents=True, exist_ok=True)
        self.results_dir = control_dir / "results"
        self.results_dir.mkdir(exist_ok=True)
        self.socket_path = control_dir / "control.sock"
        self.legacy_no_stop = legacy_no_stop
        self.requests: list[dict[str, object]] = []
        self.next_id = 0
        self.records: dict[int, dict[str, object]] = {}
        self.stopped = threading.Event()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(str(self.socket_path))
        self._sock.listen(8)
        self._sock.settimeout(0.05)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self.stopped.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                if not data:
                    continue
                req = json.loads(data.decode("utf-8"))
                self.requests.append(req)
                reply = self._handle(req)
                conn.sendall((json.dumps(reply) + "\n").encode("utf-8"))
        self._sock.close()
        if self.socket_path.exists():
            self.socket_path.unlink()

    def _handle(self, req: dict[str, object]) -> dict[str, object]:
        action = req.get("action")
        if action == "hello":
            return {
                "ok": True,
                "data": {
                    "protocol": 2,
                    "protocols": [1, 2],
                    "capabilities": {"call": True, "stop": not self.legacy_no_stop},
                },
            }
        if action == "status":
            return {"ok": True, "data": {"protocol": 2, "pid": os.getpid(), "closed": False}}
        if action == "stop":
            if self.legacy_no_stop:
                return {"ok": False, "error": "unknown variant `stop`"}
            self.stopped.set()
            return {"ok": True, "data": {"stop_requested": True, "pid": os.getpid()}}
        if action == "call":
            self.next_id += 1
            req_id = self.next_id
            cmd = str(req["command"])
            args = list(req.get("args", []))
            fmt = req.get("format", "json")
            if cmd == "fail_cmd":
                rec = {
                    "id": req_id,
                    "state": "failed",
                    "result": "simulated failure",
                    "stdout": "",
                    "stderr": "Error: bad command\n",
                }
            elif cmd == "big_report":
                full = {
                    "id": req_id,
                    "state": "succeeded",
                    "envelope": {"schema": 1, "data": {"wns_ns": -0.05, "items": list(range(100))}},
                    "result": None,
                    "stdout": "full output\n",
                    "stderr": "",
                }
                saved = self.results_dir / f"{req_id}.json"
                saved.write_text(json.dumps(full), encoding="utf-8")
                rec = {
                    "id": req_id,
                    "state": "succeeded",
                    "result": "preview...",
                    "result_truncated": True,
                    "result_file": {"path": str(saved), "bytes": saved.stat().st_size},
                    "stdout": "",
                    "stderr": "",
                }
            elif fmt == "text":
                rec = {
                    "id": req_id,
                    "state": "succeeded",
                    "result": f"{cmd} {' '.join(args)}".strip(),
                    "stdout": "",
                    "stderr": "",
                }
            else:
                rec = {
                    "id": req_id,
                    "state": "succeeded",
                    "envelope": {"schema": 1, "command": cmd, "args": args, "data": {"wns": -0.12}},
                    "result": None,
                    "stdout": "",
                    "stderr": "",
                }
            self.records[req_id] = rec
            return {"ok": True, "data": {"id": req_id, "state": "queued"}}
        if action == "inject":
            self.next_id += 1
            req_id = self.next_id
            script = str(req["script"])
            if script.strip() == "exit":
                self.stopped.set()
            if "error " in script:
                rec = {
                    "id": req_id,
                    "state": "failed",
                    "result": "tcl boom",
                    "stdout": "",
                    "stderr": "",
                }
            else:
                rec = {
                    "id": req_id,
                    "state": "succeeded",
                    "result": "ok",
                    "stdout": f"ran: {script.strip()}\n",
                    "stderr": "",
                }
            self.records[req_id] = rec
            return {"ok": True, "data": {"id": req_id, "state": "queued"}}
        if action == "result":
            req_id = int(req["id"])
            return {"ok": True, "data": self.records[req_id]}
        return {"ok": False, "error": f"unknown action {action}"}

    def close(self) -> None:
        self.stopped.set()
        self._thread.join(timeout=2.0)


class BosonClientTests(unittest.TestCase):
    def test_attach_call_exec_exec_file_status_and_spill_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp) / "ctrl"
            server = _MockControlServer(ctrl)
            try:
                script_file = Path(tmp) / "step [1] $foo.tcl"
                script_file.write_text("set x 42\n", encoding="utf-8")

                with boson_client.BosonSession(control_dir=ctrl, attach=True) as b:
                    self.assertEqual(b.hello_info["protocol"], 2)
                    st = b.status()
                    self.assertFalse(st["closed"])

                    qor = b.call("report_qor", "-summary")
                    self.assertEqual(qor["command"], "report_qor")
                    self.assertEqual(qor["args"], ["-summary"])
                    self.assertEqual(qor["data"]["wns"], -0.12)

                    txt = b.call("report_wns", fmt="text")
                    self.assertEqual(txt, "report_wns")

                    big = b.call("big_report")
                    self.assertEqual(len(big["data"]["items"]), 100)

                    res = b.exec("puts hi")
                    self.assertEqual(res["stdout"], "ran: puts hi\n")

                    fres = b.exec_file(script_file)
                    self.assertEqual(fres["result"], f"source -encoding utf-8 {script_file}")
                    self.assertEqual(server.requests[-2]["args"], ["-encoding", "utf-8", str(script_file)])

                    with self.assertRaises(boson_client.BosonCommandError) as ctx:
                        b.call("fail_cmd")
                    self.assertIn("simulated failure", str(ctx.exception))

                    with self.assertRaises(boson_client.BosonCommandError):
                        b.exec("error boom")

                self.assertFalse(server.stopped.is_set(), "attach=True must not stop daemon")
            finally:
                server.close()

    def test_context_manager_spawns_loads_libs_and_stops_on_exception(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp) / "ctrl"
            fake_bin = Path(tmp) / "fake_boson.py"
            fake_bin.write_text(
                f"""#!{sys.executable}
import sys
from pathlib import Path
sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})
from test_boson_client import _MockControlServer
import json
ctrl = Path(sys.argv[sys.argv.index("--control") + 1])
server = _MockControlServer(ctrl)
server.stopped.wait()
server.close()
(ctrl / "requests.json").write_text(json.dumps(server.requests))
""",
                encoding="utf-8",
            )
            fake_bin.chmod(0o755)
            log_path = Path(tmp) / "session.log"

            with self.assertRaisesRegex(RuntimeError, "abort loop"):
                with boson_client.BosonSession(
                    boson_bin=str(fake_bin),
                    control_dir=ctrl,
                    libs=["libA.lib", "libB.lib"],
                    log_file=log_path,
                ) as b:
                    res = b.call("report_wns")
                    self.assertEqual(res["command"], "report_wns")
                    proc = b._proc
                    raise RuntimeError("abort loop")

            self.assertIsNotNone(proc)
            self.assertEqual(proc.poll(), 0, "daemon must be cleanly stopped on exception")
            self.assertFalse((ctrl / "control.sock").exists())

            requests = json.loads((ctrl / "requests.json").read_text())
            load = next(r for r in requests if r["action"] == "call")
            self.assertEqual((load["command"], load["args"]), ("read_liberty", ["libA.lib", "libB.lib"]))
            replacement = _MockControlServer(ctrl)
            try:
                b.close()
                self.assertFalse(replacement.stopped.is_set())
            finally:
                replacement.close()

    def test_launch_cannot_take_over_another_daemon(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp) / "ctrl"
            server = _MockControlServer(ctrl)
            try:
                client = boson_client.BosonSession(
                    boson_bin="/bin/false", control_dir=ctrl, libs=["other.lib"], startup_timeout=0.2
                )
                with self.assertRaises(boson_client.BosonSessionError):
                    with client:
                        pass
                self.assertEqual(server.requests, [])
            finally:
                server.close()

    def test_missing_or_incomplete_spill_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp)
            client = boson_client.BosonSession(control_dir=ctrl, attach=True)
            preview = {"id": 1, "state": "succeeded", "result": "partial", "result_truncated": True}
            (ctrl / "results").mkdir()
            for saved in (None, preview, dict(preview, id=2, result_truncated=False)):
                if saved:
                    (ctrl / "results" / "1.json").write_text(json.dumps(saved))
                with patch.object(client, "send", side_effect=[{"id": 1}, preview]):
                    with self.assertRaisesRegex(boson_client.BosonSessionError, "request 1"):
                        client.call("big_report", fmt="text")

    def test_closed_daemon_reports_cancellation_and_failed_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp)
            client = boson_client.BosonSession(control_dir=ctrl, attach=True)
            record = {"id": 1, "state": "cancelled"}
            (ctrl / "status.json").write_text(json.dumps({"control": {"requests": {"1": record}}}))
            self.assertEqual(client._wait_result(1, time.monotonic() + 0.1), record)
            with self.assertRaises(boson_client.BosonSessionError):
                client.stop()

    def test_rejected_result_is_not_a_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = boson_client.BosonSession(control_dir=tmp, attach=True)
            with patch.object(client, "send", side_effect=boson_client.BosonSessionError("unknown id")):
                with self.assertRaisesRegex(boson_client.BosonSessionError, "unknown id"):
                    client._wait_result(1, time.monotonic() + 0.1)

    def test_relative_control_dir_survives_chdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = Path.cwd()
            try:
                os.chdir(tmp)
                client = boson_client.BosonSession(control_dir="ctrl", attach=True)
                os.chdir(original)
                self.assertEqual(client.control_dir, Path(tmp) / "ctrl")
            finally:
                os.chdir(original)

    def test_deadline_includes_submission_and_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = boson_client.BosonSession(control_dir=tmp, attach=True)

            def delayed(payload, **kwargs):
                time.sleep(0.03)
                return {"id": 1, "state": "succeeded", "result": "late"}

            with patch.object(client, "send", side_effect=delayed):
                with self.assertRaisesRegex(boson_client.BosonSessionError, "timed out"):
                    client.exec("expr 1", timeout=0.01)

    def test_incompatible_daemon_and_wrong_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = boson_client.BosonSession(control_dir=tmp, attach=True)
            with patch.object(client, "send", return_value={"protocol": 1}):
                with self.assertRaisesRegex(boson_client.BosonSessionError, "protocol"):
                    with client:
                        pass
            with patch.object(client, "send", return_value={"id": 2, "state": "succeeded"}):
                with self.assertRaisesRegex(boson_client.BosonSessionError, "request 1"):
                    client._wait_result(1, time.monotonic() + 1)

    def test_invalid_response_and_explicit_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp) / "ctrl"
            server = _MockControlServer(ctrl)
            try:
                client = boson_client.BosonSession(control_dir=ctrl, attach=True)
                for reply in ({"ok": True}, {"ok": False, "error": "refused"}):
                    with patch.object(server, "_handle", return_value=reply):
                        with self.assertRaises(boson_client.BosonSessionError):
                            client.stop()
            finally:
                server.close()

    def test_unrelated_saved_result_cannot_override_peer_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp)
            server = _MockControlServer(ctrl)
            try:
                record = {"id": 1, "state": "succeeded", "result": "foreign"}
                (ctrl / "results" / "1.json").write_text(json.dumps(record))
                client = boson_client.BosonSession(control_dir=ctrl)
                with patch.object(client, "_proc") as proc:
                    proc.pid = os.getpid() + 1
                    proc.poll.return_value = None
                    with self.assertRaisesRegex(boson_client.BosonSessionError, "different process"):
                        client._wait_result(1, time.monotonic() + 1)
                    with self.assertRaisesRegex(boson_client.BosonSessionError, "cannot verify"):
                        client._saved_result(1)
            finally:
                server.close()

    def test_invalid_saved_status_and_json_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp)
            client = boson_client.BosonSession(control_dir=ctrl, attach=True)
            (ctrl / "status.json").write_text('{"control":{"requests":{"1":null}}}')
            self.assertIsNone(client._saved_result(1))
            malformed = {"id": 1, "state": "succeeded", "result": "not JSON"}
            with patch.object(client, "send", side_effect=[{"id": 1}, malformed]):
                with self.assertRaisesRegex(boson_client.BosonSessionError, "invalid JSON"):
                    client.call("report_qor")

    def test_log_path_must_be_outside_control_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp) / "loop"
            for log in (ctrl, ctrl / "daemon.log", ctrl / "logs" / "daemon.log"):
                with self.assertRaisesRegex(ValueError, "outside"):
                    boson_client.BosonSession(control_dir=ctrl, log_file=log)
                self.assertFalse(ctrl.exists())

    def test_legacy_stop_falls_back_to_inject_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Path(tmp) / "ctrl"
            server = _MockControlServer(ctrl, legacy_no_stop=True)
            try:
                b = boson_client.BosonSession(control_dir=ctrl, attach=True)
                b.stop()
                self.assertTrue(server.stopped.is_set())
                actions = [r["action"] for r in server.requests]
                self.assertEqual(actions, ["stop", "inject"])
            finally:
                server.close()

    def test_startup_crash_fails_fast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_bin = Path(tmp) / "crash.py"
            bad_bin.write_text(f"#!{sys.executable}\nimport sys; sys.exit(2)\n", encoding="utf-8")
            bad_bin.chmod(0o755)
            with self.assertRaises(boson_client.BosonSessionError) as ctx:
                with boson_client.BosonSession(
                    boson_bin=str(bad_bin), startup_timeout=10.0
                ):
                    pass
            self.assertIn("code 2", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
