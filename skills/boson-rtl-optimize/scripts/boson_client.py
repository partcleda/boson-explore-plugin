"""Thin zero-dependency Python client for boson's local Unix control socket (protocol v2)."""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
MAX_MESSAGE_BYTES = 1024 * 1024


class BosonSessionError(RuntimeError):
    """Raised when the boson control socket or daemon lifecycle fails."""


class _SocketError(BosonSessionError):
    """Transport failures can be transient while the daemon starts or exits."""


class _OwnerError(BosonSessionError):
    """The connected daemon is not the child we launched."""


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
            self.control_dir = Path(control_dir).absolute()
        self.libs = [str(p) for p in libs]
        self.extra_args = list(extra_args)
        self.startup_timeout = startup_timeout
        self.command_timeout = command_timeout
        self.stop_timeout = stop_timeout
        self.log_file = Path(log_file).absolute() if log_file is not None else None
        if self.log_file and self.log_file.resolve().is_relative_to(self.control_dir.resolve()):
            raise ValueError("log_file must be outside control_dir")
        self.attach = attach
        self._proc: subprocess.Popen[bytes] | None = None
        self._log_handle: Any = None
        self.hello_info: dict[str, Any] | None = None

    @property
    def socket_path(self) -> Path:
        return self.control_dir / "control.sock"

    def __enter__(self) -> BosonSession:
        if self._proc is not None:
            raise BosonSessionError("this session is already open")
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

    def _check_peer(self, sock: socket.socket) -> None:
        if self.attach:
            return
        if self._proc is None or self._proc.poll() is not None:
            raise _OwnerError("no live managed boson process")
        # Check each connection, including stop. A reclaimed path can have a new owner.
        if not hasattr(socket, "SO_PEERCRED"):
            raise BosonSessionError("managed sessions require Unix peer credentials on Linux")
        peer = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        if struct.unpack("3i", peer)[0] != self._proc.pid:
            raise _OwnerError(f"{self.socket_path} belongs to a different process")

    def send(self, payload: dict[str, Any], *, io_timeout: float = 3.0) -> dict[str, Any]:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(raw) > MAX_MESSAGE_BYTES:
            raise BosonSessionError("steering request exceeds 1 MiB protocol limit")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            deadline = time.monotonic() + io_timeout
            sock.settimeout(io_timeout)
            try:
                sock.connect(str(self.socket_path))
                self._check_peer(sock)
                sock.sendall(raw)
                buf = bytearray()
                while not buf.endswith(b"\n"):
                    sock.settimeout(_remaining(deadline))
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > MAX_MESSAGE_BYTES:
                        raise BosonSessionError("steering response exceeds 1 MiB protocol limit")
            except OSError as exc:
                raise _SocketError(f"control socket error at {self.socket_path}: {exc}") from exc
        if not buf.endswith(b"\n"):
            raise BosonSessionError("truncated steering response from boson session")
        try:
            reply = json.loads(buf)
        except (ValueError, UnicodeError) as exc:
            raise BosonSessionError("invalid JSON from boson session") from exc
        if not isinstance(reply, dict) or (reply.get("ok") and not isinstance(reply.get("data"), dict)):
            raise BosonSessionError("invalid steering response")
        if not reply.get("ok"):
            raise BosonSessionError(str(reply.get("error") or "invalid steering response"))
        return reply["data"]

    def _wait_hello(self, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            try:
                hello = self.send({"action": "hello", "protocol": 2}, io_timeout=_remaining(deadline))
                if hello.get("protocol") != 2:
                    raise BosonSessionError("boson control protocol v2 required")
                return hello
            except _SocketError:
                if self._proc is not None and self._proc.poll() is not None:
                    raise BosonSessionError(
                        f"boson exited with code {self._proc.returncode} before accepting steering"
                    ) from None
                if time.monotonic() >= deadline:
                    raise BosonSessionError(
                        f"timed out after {timeout:.1f}s waiting for boson at {self.control_dir}"
                    ) from None
                time.sleep(min(0.05, _remaining(deadline)))

    def _wait_result(self, req_id: int, deadline: float) -> dict[str, Any]:
        while True:
            record = self._fetch_result(req_id, deadline)
            _remaining(deadline)
            if record is not None and record.get("state") in TERMINAL_STATES:
                return self._complete_record(req_id, record)
            if self._proc is not None and self._proc.poll() is not None:
                saved = self._saved_result(req_id)
                if saved is not None and saved.get("state") in TERMINAL_STATES:
                    return self._complete_record(req_id, saved)
                raise BosonSessionError(
                    f"boson exited with code {self._proc.returncode} while running request {req_id}"
                )
            time.sleep(min(0.05, _remaining(deadline)))

    def _fetch_result(self, req_id: int, deadline: float) -> dict[str, Any] | None:
        try:
            record = self.send({"action": "result", "id": req_id}, io_timeout=_remaining(deadline))
        except _OwnerError:
            raise
        except BosonSessionError as exc:
            saved = self._saved_result(req_id)
            if saved is not None:
                return saved
            if isinstance(exc, _SocketError):
                return None
            raise
        if record.get("id") != req_id:
            raise BosonSessionError(f"unexpected record for request {req_id}")
        return record

    def _saved_result(self, req_id: int) -> dict[str, Any] | None:
        saved = _read_record(self.control_dir / "results" / f"{req_id}.json")
        status = _read_record(self.control_dir / "status.json")
        if self._proc is not None and status.get("pid") != self._proc.pid:
            raise _OwnerError(f"cannot verify saved data for request {req_id}")
        if saved.get("id") == req_id and saved.get("state") in TERMINAL_STATES:
            return saved
        # Pending requests can be cancelled on shutdown without a result file.
        record = status
        for key in ("control", "requests", str(req_id)):
            record = record.get(key)
            if not isinstance(record, dict):
                return None
        if record.get("id") == req_id and record.get("state") in {"cancelled", "interrupted", "failed"}:
            return record
        return None

    def _complete_record(self, req_id: int, record: dict[str, Any]) -> dict[str, Any]:
        if not _truncated(record):
            return record
        saved = self._saved_result(req_id)
        if saved is None or saved.get("state") != record.get("state") or _truncated(saved):
            raise BosonSessionError(f"full result unavailable for request {req_id}")
        return saved

    def _submit_and_wait(self, payload: dict[str, Any], timeout: float | None) -> dict[str, Any]:
        limit = self.command_timeout if timeout is None else timeout
        deadline = time.monotonic() + limit
        accepted = self.send(payload, io_timeout=_remaining(deadline))
        req_id = accepted.get("id")
        if not isinstance(req_id, int):
            raise BosonSessionError("steering receipt has no request ID")
        record = self._wait_result(req_id, deadline)
        if record.get("state") != "succeeded":
            raise BosonCommandError(record)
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
        record = self._submit_and_wait(
            {"action": "call", "command": command, "args": [str(a) for a in args], "format": fmt},
            timeout,
        )
        if fmt == "json":
            if record.get("envelope") is not None:
                return record["envelope"]
            text = record.get("result")
            if isinstance(text, str) and text:
                try:
                    return json.loads(text)
                except ValueError as exc:
                    raise BosonSessionError(f"invalid JSON result for {command}") from exc
        return record.get("result", "")

    def exec(self, tcl: str, *, timeout: float | None = None) -> dict[str, Any]:
        return self._submit_and_wait({"action": "inject", "script": tcl}, timeout)

    def exec_file(
        self, path: str | os.PathLike[str], *, timeout: float | None = None
    ) -> dict[str, Any]:
        # Tcl source sets [info script] for scripts that load sibling files.
        return self._submit_and_wait(
            {"action": "call", "command": "source", "args": ["-encoding", "utf-8", str(Path(path).absolute())], "format": "text"},
            timeout,
        )

    def _request_stop(self) -> None:
        try:
            self.send({"action": "stop"})
        except BosonSessionError as exc:
            if "unknown variant" not in str(exc):
                raise
            self.send({"action": "inject", "script": "exit"})

    def stop(self, *, timeout: float | None = None) -> None:
        if self.attach:
            self._request_stop()
            return
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            self._request_stop()
        except BosonSessionError:
            # No verified socket, e.g. startup failed. Only signal our own child.
            proc.terminate()
        try:
            proc.wait(timeout=self.stop_timeout if timeout is None else timeout)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)

    def close(self) -> None:
        try:
            if not self.attach and self._proc is not None:
                self.stop()
        finally:
            self._proc = None
            if self._log_handle is not None:
                self._log_handle.close()
                self._log_handle = None
            if self._tempdir is not None:
                self._tempdir.cleanup()
                self._tempdir = None

def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise BosonSessionError("timed out waiting for boson")
    return min(3.0, remaining)


def _read_record(path: Path) -> dict[str, Any]:
    try:
        record = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def _truncated(record: dict[str, Any]) -> bool:
    return any(record.get(key) for key in ("result_truncated", "stdout_truncated", "stderr_truncated"))
