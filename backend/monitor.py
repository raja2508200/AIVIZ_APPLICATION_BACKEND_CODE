#!/usr/bin/env python3
"""Process monitor that restarts the backend if it crashes or uses too much memory."""
import subprocess
import time
import os
import sys

try:
    import psutil
    PSUTIL_AVAILABLE = True
except ImportError:
    PSUTIL_AVAILABLE = False

MEMORY_LIMIT_MB = int(os.environ.get("MEMORY_LIMIT_MB", 3500))
CHECK_INTERVAL = 10   # seconds between health checks
RESTART_DELAY = 5     # seconds to wait before restarting after a crash


def get_memory_usage(pid: int) -> float:
    """Return RSS memory usage in MB for the given PID, or 0 on error."""
    if not PSUTIL_AVAILABLE:
        return 0.0
    try:
        process = psutil.Process(pid)
        return process.memory_info().rss / (1024 * 1024)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0.0


def run_with_monitor() -> None:
    while True:
        print(f"[Monitor] Starting backend process...", flush=True)
        process = subprocess.Popen(
            [sys.executable, os.path.join(os.path.dirname(__file__), "app.py")],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=1,
            universal_newlines=True,
        )

        while True:
            # Forward any output lines that are ready (non-blocking)
            if process.stdout:
                line = process.stdout.readline()
                if line:
                    print(f"[Backend] {line}", end="", flush=True)

            # Check if process has exited
            poll = process.poll()
            if poll is not None:
                # Drain remaining output
                if process.stdout:
                    for line in process.stdout:
                        print(f"[Backend] {line}", end="", flush=True)
                print(f"[Monitor] Process exited with code {poll}", flush=True)
                break

            # Check memory usage
            mem_mb = get_memory_usage(process.pid)
            if mem_mb > MEMORY_LIMIT_MB:
                print(
                    f"[Monitor] Memory limit exceeded: {mem_mb:.0f} MB > {MEMORY_LIMIT_MB} MB",
                    flush=True,
                )
                print("[Monitor] Terminating process...", flush=True)
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                break

            time.sleep(CHECK_INTERVAL)

        print(f"[Monitor] Restarting in {RESTART_DELAY} seconds...", flush=True)
        time.sleep(RESTART_DELAY)


if __name__ == "__main__":
    if not PSUTIL_AVAILABLE:
        print(
            "[Monitor] Warning: psutil not installed — memory monitoring disabled. "
            "Install with: pip install psutil",
            flush=True,
        )
    try:
        run_with_monitor()
    except KeyboardInterrupt:
        print("\n[Monitor] Shutting down...", flush=True)
