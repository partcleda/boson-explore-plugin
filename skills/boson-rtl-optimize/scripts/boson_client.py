"""Thin zero-dependency Python client for boson's local Unix control socket (protocol v2)."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
MAX_MESSAGE_BYTES = 1024 * 1024


class BosonSessionError(RuntimeError):
    """Raised when the boson control socket or daemon lifecycle fails."""


class BosonCommandError(BosonSessionError):
    """Raised when a steered boson command ends in a non-succeeded state."""

    def __init__(self, record: dict[str, Any]) -> None:
        self.record = record
        state = record.get("state", "failed")
        detail = (record.get("result") or record.get("stderr") or "").strip()
        msg = f"boson request {record.get('id')} ended {state}"
        if detail:
            msg = f"{msg}: {detail}"
        super().__init__(msg)


class BosonSession:
    """Manage or attach to a warm `boson --control <dir> --keep-alive` session."""

    def __init__(
        self,
        boson_bin: str = "boson",
        control_dir: str | os.PathLike[str] | None = None,
        *,
        libs: Sequence[str | os.PathLike[str]] = (),
        extra_args: Sequence[str] = (),
        startup_timeout: float = 30.0,
        command_timeout: float = 600.0,
        stop_timeout: float = 15.0,
        log_file: str | os.PathLike[str] | None = None,
        attach: bool = False,
    ) -> None:
        if attach and control_dir is None:
            raise ValueError("control_dir is required when attach=True")
        self.boson_bin = boson_bin
        self._tempdir: tempfile.TemporaryDirectory[str] | None = None
        if control_dir is None:
            self._tempdir = tempfile.TemporaryDirectory(prefix="boson-session-")
            self.control_dir = Path(self._tempdir.name) / "control"
        else:
            self.control_dir = Path(control_dir)
        self.libs = [str(p) for p in libs]
        self.extra_args = list(extra_args)
        self.startup_timeout = startup_timeout
        self.command_timeout = command_timeout
        self.stop_timeout = stop_timeout
        self.log_file = Path(log_file) if log_file is not None else None
        self.attach = attach
        self._proc: subprocess.Popen[bytes] | None = None
        self._log_handle: Any = None
        self.hello_info: dict[str, Any] | None = None

    @property
    def socket_path(self) -> Path:
        return self.control_dir / "control.sock"

    def __enter__(self) -> BosonSession:
        try:
            if not self.attach:
                self._spawn()
            self.hello_info = self._wait_hello(self.startup_timeout)
            if self.libs:
                self.call("read_liberty", *self.libs)
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _spawn(self) -> None:
        if self.log_file is not None:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            self._log_handle = self.log_file.open("wb")
            sink: Any = self._log_handle
        else:
            sink = subprocess.DEVNULL
        cmd = [
            self.boson_bin,
            "-s",
            "--control",
            str(self.control_dir),
            "--keep-alive",
            *self.extra_args,
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.STDOUT,
        )

    def send(self, payload: dict[str, Any], *, io_timeout: float = 3.0) -> dict[str, Any]:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(raw) > MAX_MESSAGE_BYTES:
            raise BosonSessionError("steering request exceeds 1 MiB protocol limit")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(io_timeout)
            try:
                sock.connect(str(self.socket_path))
                sock.sendall(raw)
                buf = bytearray()
                while not buf.endswith(b"\n"):
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > MAX_MESSAGE_BYTES:
                        raise BosonSessionError("steering response exceeds 1 MiB protocol limit")
            except OSError as exc:
                raise BosonSessionError(f"control socket error at {self.socket_path}: {exc}") from exc
        if not buf.endswith(b"\n"):
            raise BosonSessionError("truncated steering response from boson session")
        reply = json.loads(buf.decode("utf-8"))
        if not reply.get("ok"):
            raise BosonSessionError(str(reply.get("error") or "invalid steering response"))
        return reply["data"]

    def _wait_hello(self, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            try:
                return self.send({"action": "hello", "protocol": 2})
            except BosonSessionError:
                if self._proc is not None and self._proc.poll() is not None:
                    raise BosonSessionError(
                        f"boson exited with code {self._proc.returncode} before accepting steering"
                    ) from None
                if time.monotonic() >= deadline:
                    raise BosonSessionError(
                        f"timed out after {timeout:.1f}s waiting for boson at {self.control_dir}"
                    ) from None
                time.sleep(0.05)

    def _wait_result(self, req_id: int, timeout: float | None) -> dict[str, Any]:
        limit = self.command_timeout if timeout is None else timeout
        deadline = time.monotonic() + limit
        while True:
            record = self._fetch_result(req_id)
            if record is not None and record.get("state") in TERMINAL_STATES:
                return self._resolve_saved_record(record)
            if self._proc is not None and self._proc.poll() is not None:
                saved = self._load_saved_result(req_id)
                if saved is not None and saved.get("state") in TERMINAL_STATES:
                    return saved
                raise BosonSessionError(
                    f"boson exited with code {self._proc.returncode} while running request {req_id}"
                )
            if time.monotonic() >= deadline:
                raise BosonSessionError(
                    f"request {req_id} did not finish within {limit:.1f}s (still running)"
                )
            time.sleep(0.05)

    def _fetch_result(self, req_id: int) -> dict[str, Any] | None:
        try:
            return self.send({"action": "result", "id": req_id})
        except BosonSessionError:
            return self._load_saved_result(req_id)

    def _load_saved_result(self, req_id: int) -> dict[str, Any] | None:
        path = self.control_dir / "results" / f"{req_id}.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _resolve_saved_record(self, record: dict[str, Any]) -> dict[str, Any]:
        if not (
            record.get("result_truncated")
            or record.get("stdout_truncated")
            or record.get("stderr_truncated")
        ):
            return record
        info = record.get("result_file")
        if isinstance(info, dict) and isinstance(info.get("path"), str):
            path = Path(info["path"])
            if path.is_file():
                return json.loads(path.read_text(encoding="utf-8"))
        req_id = record.get("id")
        if isinstance(req_id, int):
            saved = self._load_saved_result(req_id)
            if saved is not None:
                return saved
        return record

    def status(self) -> dict[str, Any]:
        return self.send({"action": "status"})

    def call(
        self,
        command: str,
        *args: Any,
        fmt: str = "json",
        timeout: float | None = None,
    ) -> Any:
        accepted = self.send(
            {
                "action": "call",
                "command": command,
                "args": [str(a) for a in args],
                "format": fmt,
            }
        )
        record = self._wait_result(int(accepted["id"]), timeout)
        if record.get("state") != "succeeded":
            raise BosonCommandError(record)
        if fmt == "json":
            if record.get("envelope") is not None:
                return record["envelope"]
            text = record.get("result")
            if isinstance(text, str) and text:
                return json.loads(text)
        return record.get("result", "")

    def exec(self, tcl: str, *, timeout: float | None = None) -> dict[str, Any]:
        accepted = self.send({"action": "inject", "script": tcl})
        record = self._wait_result(int(accepted["id"]), timeout)
        if record.get("state") != "succeeded":
            raise BosonCommandError(record)
        return record

    def exec_file(
        self, path: str | os.PathLike[str], *, timeout: float | None = None
    ) -> dict[str, Any]:
        return self.exec(Path(path).read_text(encoding="utf-8"), timeout=timeout)

    def stop(self, *, timeout: float | None = None) -> None:
        wait_s = self.stop_timeout if timeout is None else timeout
        try:
            self.send({"action": "stop"})
        except BosonSessionError as exc:
            if "unknown variant" in str(exc):
                try:
                    self.send({"action": "inject", "script": "exit"})
                except BosonSessionError:
                    pass
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.wait(timeout=wait_s)
            except subprocess.TimeoutExpired:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=5.0)

    def close(self) -> None:
        try:
            if not self.attach and self._proc is not None:
                self.stop()
        finally:
            if self._log_handle is not None:
                self._log_handle.close()
                self._log_handle = None
            if self._tempdir is not None:
                self._tempdir.cleanup()
                self._tempdir = None
