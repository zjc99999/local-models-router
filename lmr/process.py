"""Cross-platform process management for backend engines.

Single-engine-at-a-time model: switching stops the current process before
starting the next one. Processes are tracked by exact PID (never by
``pkill -f`` patterns, which can kill the caller itself).
"""
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

IS_WINDOWS = os.name == "nt"


@dataclass
class ManagedProcess:
    pid: int
    name: str
    log_path: Optional[str] = None
    started_at: float = field(default_factory=time.time)
    popen: Optional[subprocess.Popen] = None


class ProcessManager:
    """Start, track, and stop backend processes reliably across platforms."""

    def __init__(self, log_dir: Optional[str] = None):
        self.log_dir = log_dir
        self._processes: Dict[str, ManagedProcess] = {}

    def start(
        self,
        name: str,
        command: List[str],
        env: Optional[Dict[str, str]] = None,
        cwd: Optional[str] = None,
        log_file: Optional[str] = None,
    ) -> ManagedProcess:
        """Start a command detached and register it under ``name``."""
        if name in self._processes and self.is_running(name):
            raise RuntimeError(f"process '{name}' is already running")

        full_env = os.environ.copy()
        if env:
            full_env.update(env)

        log_handle = None
        if log_file and self.log_dir:
            os.makedirs(self.log_dir, exist_ok=True)
            log_path = os.path.join(self.log_dir, log_file)
            log_handle = open(log_path, "ab", buffering=0)
        elif log_file:
            log_path = log_file
            log_handle = open(log_path, "ab", buffering=0)
        else:
            log_path = None

        kwargs = dict(
            stdout=log_handle if log_handle else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if log_handle else subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            cwd=cwd,
            env=full_env,
        )
        if IS_WINDOWS:
            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            )
        else:
            kwargs["start_new_session"] = True

        proc = subprocess.Popen(command, **kwargs)
        managed = ManagedProcess(
            pid=proc.pid,
            name=name,
            log_path=str(log_path) if log_path else None,
            popen=proc,
        )
        self._processes[name] = managed
        return managed

    def is_running(self, name: str) -> bool:
        proc = self._processes.get(name)
        if not proc:
            return False
        if proc.popen is not None:
            return proc.popen.poll() is None
        return _pid_alive(proc.pid)

    def pid(self, name: str) -> Optional[int]:
        proc = self._processes.get(name)
        return proc.pid if proc else None

    def adopt(self, name: str, pid: int, log_path: Optional[str] = None) -> ManagedProcess:
        """Adopt an already-running engine process (e.g. after gateway restart).

        The process keeps running detached; we only remember its PID so it can
        be tracked and stopped later. A missing PID is recorded as dead.
        """
        if name in self._processes and self.is_running(name):
            return self._processes[name]
        managed = ManagedProcess(
            pid=pid, name=name, log_path=log_path,
            started_at=time.time(), popen=None,
        )
        self._processes[name] = managed
        return managed

    def stop(self, name: str, timeout: float = 10.0) -> bool:
        """Stop process gently, then force-kill if needed."""
        proc = self._processes.get(name)
        if not proc:
            return False
        stopped = _terminate_pid(proc.pid, proc.popen, timeout)
        self._processes.pop(name, None)
        return stopped

    def stop_all(self, timeout: float = 10.0) -> None:
        for name in list(self._processes):
            self.stop(name, timeout)

    def info(self, name: str) -> Optional[dict]:
        proc = self._processes.get(name)
        if not proc:
            return None
        return {
            "name": proc.name,
            "pid": proc.pid,
            "running": self.is_running(name),
            "started_at": proc.started_at,
            "log_path": proc.log_path,
        }

    def all_info(self) -> List[dict]:
        return [self.info(n) for n in self._processes]


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if IS_WINDOWS:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _terminate_pid(pid: int, popen: Optional[subprocess.Popen], timeout: float) -> bool:
    if not _pid_alive(pid):
        return False
    if IS_WINDOWS:
        # taskkill /T also terminates children. Engine launchers (seppia,
        # strata, llama router) spawn workers; without /T the child keeps the
        # port bound and VRAM allocated after LMR considers the engine stopped.
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=15, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        # Kill the whole process group started with start_new_session=True.
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
    deadline = time.time() + timeout
    while time.time() < deadline and _pid_alive(pid):
        time.sleep(0.1)
    if _pid_alive(pid) and not IS_WINDOWS:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except OSError:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
    if popen is not None:
        try:
            popen.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
    return not _pid_alive(pid)
