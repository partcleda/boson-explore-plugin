import json
import os
import socket
import sys
import tempfile
import threading
import unittest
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
                script_file = Path(tmp) / "step.tcl"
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
                    self.assertEqual(fres["stdout"], "ran: set x 42\n")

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
import json, os, socket, sys
from pathlib import Path

args = sys.argv[1:]
ctrl = Path(args[args.index("--control") + 1])
ctrl.mkdir(parents=True, exist_ok=True)
sock_path = ctrl / "control.sock"
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.bind(str(sock_path))
s.listen(8)
records = {{}}
next_id = 0
running = True
while running:
    conn, _ = s.accept()
    with conn:
        buf = b""
        while not buf.endswith(b"\\n"):
            c = conn.recv(65536)
            if not c:
                break
            buf += c
        req = json.loads(buf.decode("utf-8"))
        act = req["action"]
        if act == "hello":
            reply = {{"ok": True, "data": {{"protocol": 2}}}}
        elif act == "call":
            next_id += 1
            records[next_id] = {{
                "id": next_id,
                "state": "succeeded",
                "envelope": {{"command": req["command"], "args": req.get("args", [])}},
            }}
            reply = {{"ok": True, "data": {{"id": next_id, "state": "queued"}}}}
        elif act == "result":
            reply = {{"ok": True, "data": records[req["id"]]}}
        elif act == "stop":
            running = False
            reply = {{"ok": True, "data": {{"stop_requested": True, "pid": os.getpid()}}}}
        else:
            reply = {{"ok": False, "error": "unsupported"}}
        conn.sendall((json.dumps(reply) + "\\n").encode("utf-8"))
s.close()
sock_path.unlink(missing_ok=True)
""",
                encoding="utf-8",
            )
            fake_bin.chmod(0o755)
            log_path = Path(tmp) / "session.log"

            with self.assertRaises(RuntimeError):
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
