import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time


CONSOLE_HOST = "127.0.0.1"
CONSOLE_PORT = 8080
PID_FILE = Path.home() / ".raios" / "console.pid"


def is_console_running(host: str = CONSOLE_HOST, port: int = CONSOLE_PORT) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def start_console_background(
    *,
    host: str = CONSOLE_HOST,
    port: int = CONSOLE_PORT,
    wait_seconds: float = 6.0,
) -> bool:
    """
    Start the RAIOS FastAPI Control Plane & Console UI as a detached background
    process if not already listening on host:port.
    """
    if is_console_running(host=host, port=port):
        return True

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "raioscli.controlplane.app:app",
        "--host",
        host,
        "--port",
        str(port),
    ]

    popen_kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = subprocess.SW_HIDE
        popen_kwargs["startupinfo"] = si
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd, **popen_kwargs)
    except Exception:
        return False

    try:
        PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    except OSError:
        pass

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        if is_console_running(host=host, port=port):
            return True
        time.sleep(0.2)

    return is_console_running(host=host, port=port)


def stop_console_background() -> bool:
    """
    Stop the background RAIOS Console process recorded in .raios/console.pid.
    """
    if not PID_FILE.exists():
        return False

    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        return False

    stopped = False
    try:
        os.kill(pid, signal.SIGTERM)
        stopped = True
    except OSError:
        pass
    finally:
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass

    return stopped
