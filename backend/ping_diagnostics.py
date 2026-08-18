"""Continuous camera reachability diagnostics.

Reads cameras from SQL Server and tests reachability only. This does not start
camera streams, write PLC coils, or modify application state.
"""

from __future__ import annotations

import argparse
import csv
import os
import socket
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

try:
    from pythonping import ping as _icmp_ping
    _PING_AVAILABLE = True
except ImportError:
    _icmp_ping = None
    _PING_AVAILABLE = False

from database import get_db, row_to_camera


@dataclass
class CameraTarget:
    camera_id: str
    name: str
    host: str
    port: int
    rtsp_url: str


@dataclass
class CameraState:
    fail_streak: int = 0
    ok_streak: int = 0
    total_checks: int = 0
    total_failures: int = 0
    last_status: str = "INIT"


def _parse_rtsp_target(rtsp_url: str) -> tuple[str, int]:
    parsed = urlparse(rtsp_url or "")
    return parsed.hostname or "", parsed.port or 554


def _load_camera_targets() -> list[CameraTarget]:
    ctx = get_db()
    if ctx is None:
        raise RuntimeError("Database unavailable")

    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT camera_id, name, rtsp_url FROM cameras "
            "WHERE rtsp_url IS NOT NULL AND LTRIM(RTRIM(rtsp_url)) <> '' "
            "ORDER BY name, camera_id"
        )
        rows = cur.fetchall()

    targets: list[CameraTarget] = []
    for row in rows:
        cam = row_to_camera(row) or {}
        host, port = _parse_rtsp_target(cam.get("rtsp_url", ""))
        if not host:
            continue
        targets.append(
            CameraTarget(
                camera_id=str(cam.get("camera_id", "")),
                name=str(cam.get("name", "") or cam.get("camera_id", "")),
                host=host,
                port=port,
                rtsp_url=str(cam.get("rtsp_url", "")),
            )
        )
    return targets


def _icmp_check(host: str, timeout: float) -> tuple[bool | None, str]:
    if not _PING_AVAILABLE or _icmp_ping is None:
        return None, "not-installed"
    try:
        response = _icmp_ping(host, count=1, timeout=timeout, verbose=False)
        return bool(response.success()), "ok" if response.success() else "no-reply"
    except Exception as exc:
        return None, f"error:{type(exc).__name__}:{exc}"


def _tcp_check(host: str, port: int, timeout: float) -> tuple[bool, str, float]:
    started = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            return True, "connected", elapsed_ms
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return False, f"{type(exc).__name__}:{exc}", elapsed_ms


def _combined_status(icmp_ok: bool | None, tcp_ok: bool) -> str:
    if tcp_ok:
        return "OK"
    if icmp_ok is True:
        return "ICMP_ONLY"
    return "FAIL"


def _open_csv(path: str | None):
    if not path:
        return None, None
    log_path = Path(path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    exists = log_path.exists()
    fh = log_path.open("a", newline="", encoding="utf-8")
    writer = csv.writer(fh)
    if not exists:
        writer.writerow(
            [
                "timestamp",
                "camera_id",
                "name",
                "host",
                "port",
                "status",
                "icmp_ok",
                "icmp_detail",
                "tcp_ok",
                "tcp_detail",
                "tcp_ms",
                "fail_streak",
                "ok_streak",
                "total_checks",
                "total_failures",
            ]
        )
    return fh, writer


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Continuously test SQL-configured camera reachability."
    )
    parser.add_argument("--interval", type=float, default=float(os.getenv("PING_DIAG_INTERVAL", "1.0")))
    parser.add_argument("--timeout", type=float, default=float(os.getenv("PING_DIAG_TIMEOUT", "1.0")))
    parser.add_argument("--reload-every", type=int, default=int(os.getenv("PING_DIAG_RELOAD_EVERY", "60")))
    parser.add_argument("--csv", default=os.getenv("PING_DIAG_CSV", ""))
    args = parser.parse_args()

    if args.interval < 0.2:
        args.interval = 0.2
    if args.timeout < 0.2:
        args.timeout = 0.2

    csv_fh, csv_writer = _open_csv(args.csv or None)
    states: dict[str, CameraState] = {}
    loop_count = 0

    print(
        "[PingDiag] Starting. "
        f"interval={args.interval}s timeout={args.timeout}s "
        f"icmp={'enabled' if _PING_AVAILABLE else 'not-installed'}"
    )

    try:
        while True:
            if loop_count % max(1, args.reload_every) == 0:
                targets = _load_camera_targets()
                if not targets:
                    print("[PingDiag] No camera RTSP URLs found in SQL")
                else:
                    print(f"[PingDiag] Loaded {len(targets)} camera(s) from SQL")

            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for target in targets:
                state = states.setdefault(target.camera_id, CameraState())
                icmp_ok, icmp_detail = _icmp_check(target.host, args.timeout)
                tcp_ok, tcp_detail, tcp_ms = _tcp_check(target.host, target.port, args.timeout)
                status = _combined_status(icmp_ok, tcp_ok)

                state.total_checks += 1
                if status == "FAIL":
                    state.fail_streak += 1
                    state.ok_streak = 0
                    state.total_failures += 1
                else:
                    state.ok_streak += 1
                    state.fail_streak = 0

                changed = status != state.last_status
                state.last_status = status
                prefix = "CHANGE" if changed else "CHECK "
                print(
                    f"[{timestamp}] {prefix} {target.name} ({target.camera_id}) "
                    f"{target.host}:{target.port} status={status} "
                    f"icmp={icmp_ok}:{icmp_detail} "
                    f"tcp={tcp_ok}:{tcp_detail} {tcp_ms:.0f}ms "
                    f"fail_streak={state.fail_streak} ok_streak={state.ok_streak} "
                    f"failures={state.total_failures}/{state.total_checks}"
                )

                if csv_writer is not None:
                    csv_writer.writerow(
                        [
                            timestamp,
                            target.camera_id,
                            target.name,
                            target.host,
                            target.port,
                            status,
                            icmp_ok,
                            icmp_detail,
                            tcp_ok,
                            tcp_detail,
                            f"{tcp_ms:.1f}",
                            state.fail_streak,
                            state.ok_streak,
                            state.total_checks,
                            state.total_failures,
                        ]
                    )
                    csv_fh.flush()

            loop_count += 1
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n[PingDiag] Stopped")
        return 0
    finally:
        if csv_fh is not None:
            csv_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())
