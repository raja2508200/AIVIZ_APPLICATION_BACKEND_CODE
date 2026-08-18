"""plc_manager.py — Modbus TCP client manager for PLC signaling.

Each unique PLC host:port gets a single persistent ModbusClient.
Clients are created lazily and auto-reconnect on failure.
All operations are thread-safe and non-blocking (failures are logged, not raised).
"""

import os
import re
import threading
import time
from typing import Optional

try:
    from pymodbus.client import ModbusTcpClient
    PYMODBUS_AVAILABLE = True
except ImportError:
    ModbusTcpClient = None  # type: ignore[assignment]
    PYMODBUS_AVAILABLE = False

try:
    from pyModbusTCP.client import ModbusClient
    MODBUS_AVAILABLE = True
except ImportError:
    MODBUS_AVAILABLE = False
    print("[PLC] pyModbusTCP not installed — Modbus signaling disabled")


_VALID_HOST_RE = re.compile(
    r'^'
    r'(?:'
    # IPv4
    r'(?:\d{1,3}\.){3}\d{1,3}'
    r'|'
    # Hostname: at least one dot, or a label longer than 1 char that looks like a name
    r'(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,}'
    r')'
    r'$'
)


def _is_valid_host(host: str) -> bool:
    """Return True if host looks like an IPv4 address or a resolvable hostname."""
    return bool(_VALID_HOST_RE.match(host.strip()))


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_optional_int(name: str) -> Optional[int]:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        print(f"[PLC] Ignoring invalid {name}='{value}'")
        return None


def _env_optional_int_any(*names: str) -> Optional[int]:
    for name in names:
        value = _env_optional_int(name)
        if value is not None:
            return value
    return None


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in ("1", "true", "yes", "on", "high"):
        return True
    if normalized in ("0", "false", "no", "off", "low"):
        return False
    print(f"[PLC] Ignoring invalid {name}='{value}'")
    return default


def _coil_value_label(value: bool) -> str:
    return "HIGH/1" if value else "LOW/0"


class _PlcConnection:
    """Wraps a single ModbusClient for one PLC host:port with auto-reconnect."""

    def __init__(self, host: str, port: int, label: str = "", timeout: float = 0.5):
        self.host = host
        self.port = port
        self._label = label or f"{host}:{port}"
        self._tcp_timeout = timeout
        self._valid = _is_valid_host(host)
        if not self._valid:
            print(f"[PLC] Invalid host address '{host}' — Modbus signaling disabled for this entry")
        self._lock = threading.Lock()
        self._client: Optional["ModbusClient"] = None
        self._last_open: bool = False  # cached state — updated inside write_coil
        # Rate-limit "Cannot connect" log noise: only log at first, 5th, 20th, 40th...
        self._consec_failures: int = 0

    def _new_client(self) -> "ModbusClient":
        return ModbusClient(
            host=self.host,
            port=self.port,
            unit_id=1,
            auto_open=False,
            auto_close=False,
            timeout=self._tcp_timeout,
        )

    def _destroy_client(self):
        """Close and discard the current client so the next call gets a fresh socket."""
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def _should_log_connect_error(self) -> bool:
        """Return True if the current failure count warrants a log line."""
        n = self._consec_failures
        return n == 1 or n == 5 or n == 20 or (n > 20 and n % 20 == 0)

    def write_coil(self, address: int, value: bool) -> bool:
        """Open a fresh connection if needed, write the coil, log any error code."""
        if not MODBUS_AVAILABLE or not self._valid:
            return False
        with self._lock:
            for attempt in range(2):          # 1 normal attempt + 1 retry with fresh socket
                # ── Ensure open ──────────────────────────────────────────────
                if self._client is None:
                    self._client = self._new_client()
                if not self._client.is_open:
                    if not self._client.open():
                        self._last_open = False
                        connect_err = self._client.last_error_as_txt if self._client else "connect error"
                        if attempt == 1 and self._should_log_connect_error():
                            print(
                                f"[PLC] Cannot connect to {self._label} for coil write "
                                f"coil={address} value={_coil_value_label(value)} err='{connect_err}'"
                            )
                        self._destroy_client()
                        self._consec_failures += 1
                        if attempt == 1 and self._should_log_connect_error():
                            err = self._client.last_error_as_txt if self._client else "connect error"
                            print(f"[PLC] Cannot connect to {self._label} — {err} (#{self._consec_failures})")
                        continue           # retry once
                    self._consec_failures = 0
                    self._last_open = True
                    print(f"[PLC] Connected to {self._label}")

                # ── Write ─────────────────────────────────────────────────────
                result = self._client.write_single_coil(address, value)
                if result:
                    try:
                        readback = self._client.read_coils(address, 1)
                    except Exception as exc:
                        readback = None
                        print(
                            f"[PLC] Coil read-back skipped {self._label} coil={address} "
                            f"value={_coil_value_label(value)} err='{exc}'"
                        )
                    if isinstance(readback, list) and readback:
                        actual = bool(readback[0])
                        if actual != bool(value):
                            print(
                                f"[PLC] Coil verify mismatch {self._label} coil={address} "
                                f"requested={_coil_value_label(value)} actual={_coil_value_label(actual)}"
                            )
                            self._destroy_client()
                            continue
                    self._consec_failures = 0
                    self._last_open = True
                    return True

                # Write failed — log the Modbus error code and force fresh socket
                self._last_open = False
                err = self._client.last_error_as_txt
                print(f"[PLC] Write failed {self._label} coil={address} "
                      f"value={value} err='{err}'" +
                      (" — retrying with fresh socket" if attempt == 0 else ""))
                self._destroy_client()
                time.sleep(0.2)            # brief pause so slave can reset

            self._last_open = False
            return False

    def write_register(self, address: int, value: int) -> bool:
        """Open a fresh connection if needed, write a holding register, log any error code."""
        if not MODBUS_AVAILABLE or not self._valid:
            return False
        with self._lock:
            for attempt in range(2):          # 1 normal attempt + 1 retry with fresh socket
                # ── Ensure open ──────────────────────────────────────────────
                if self._client is None:
                    self._client = self._new_client()
                if not self._client.is_open:
                    if not self._client.open():
                        self._last_open = False
                        connect_err = self._client.last_error_as_txt if self._client else "connect error"
                        if attempt == 1 and self._should_log_connect_error():
                            print(
                                f"[PLC] Cannot connect to {self._label} for register write "
                                f"register={address} value={value} err='{connect_err}'"
                            )
                        self._destroy_client()
                        self._consec_failures += 1
                        if attempt == 1 and self._should_log_connect_error():
                            err = self._client.last_error_as_txt if self._client else "connect error"
                            print(f"[PLC] Cannot connect to {self._label} — {err} (#{self._consec_failures})")
                        continue           # retry once
                    self._consec_failures = 0
                    self._last_open = True
                    print(f"[PLC] Connected to {self._label}")

                # ── Write ─────────────────────────────────────────────────────
                result = self._client.write_single_register(address, value)
                if result:
                    self._consec_failures = 0
                    self._last_open = True
                    return True

                # Write failed — log the Modbus error code and force fresh socket
                self._last_open = False
                err = self._client.last_error_as_txt
                print(f"[PLC] Write failed {self._label} register={address} "
                      f"value={value} err='{err}'" +
                      (" — retrying with fresh socket" if attempt == 0 else ""))
                self._destroy_client()
                time.sleep(0.2)            # brief pause so slave can reset

            self._last_open = False
            return False

    def close(self):
        with self._lock:
            self._destroy_client()


class PlcManager:
    """Singleton — manages one ModbusClient per PLC address.

    Usage:
        plc_manager.signal_on("192.168.1.10:502", 3)   # person in ROI
        plc_manager.signal_off("192.168.1.10:502", 3)  # ROI clear
        plc_manager.start_disconnection_monitor("192.168.1.10:502")  # heartbeat monitor
    """

    def __init__(self):
        self._connections: dict[str, _PlcConnection] = {}
        self._lock = threading.Lock()
        self._monitor_threads: dict[str, threading.Thread] = {}
        self._monitor_running: dict[str, bool] = {}
        self._monitor_stop_events: dict[str, threading.Event] = {}
        self._monitor_lock = threading.Lock()

        # Shared-coil aggregation state.
        # _coil_states[(plc_addr, coil)] = {camera_id: bool}
        # True = HIGH (normal/clear), False = LOW (alert)
        # When multiple cameras map to the same coil:
        #   aggregated = all(values)  → LOW if ANY camera is in alert state
        self._coil_states: dict[tuple, dict[str, bool]] = {}
        self._coil_state_lock = threading.Lock()

    @staticmethod
    def _parse_address(plc_address: str):
        """Parse 'host:port' or 'host' into (host, port) tuple."""
        addr = plc_address.strip()
        if ":" in addr:
            host, port_str = addr.rsplit(":", 1)
            try:
                port = int(port_str)
            except ValueError:
                port = 502
        else:
            host = addr
            port = 502
        return host, port

    @staticmethod
    def monitor_address_from_plc_address(plc_address: str) -> str:
        """Return the heartbeat monitor address for a camera PLC config.

        Camera PLC addresses may be stored as either "host" or "host:port".
        Heartbeat monitoring is always done on the PLC Modbus port 502.
        """
        host, _port = PlcManager._parse_address(plc_address)
        return f"{host}:502" if host else ""

    def _get_connection(self, plc_address: str) -> Optional[_PlcConnection]:
        """Return (or create lazily) the _PlcConnection for this address."""
        if not plc_address or not plc_address.strip():
            return None
        host, port = self._parse_address(plc_address)
        key = f"{host}:{port}"
        with self._lock:
            if key not in self._connections:
                print(f"[PLC] Creating Modbus connection {key}")
                self._connections[key] = _PlcConnection(host, port)
            return self._connections[key]

    def is_env_heartbeat_coil(self, plc_address: str, coil_address: int) -> bool:
        heartbeat_coil = _env_optional_int_any("HEARTBEAT_COIL", "HEARTBEAT_COIL_ADDRESS")
        if heartbeat_coil is None or int(coil_address) != heartbeat_coil:
            return False
        env_host = (os.getenv("PLC_IP") or "").strip()
        if not env_host:
            return False
        env_port = _env_int("PLC_PORT", 502)
        host, port = self._parse_address(plc_address)
        return host == env_host and port == env_port

    def write_coil(self, plc_address: str, coil_address: int, value: bool) -> bool:
        """Write a single Modbus coil. Returns True on success."""
        if not MODBUS_AVAILABLE:
            print(f"[PLC] Coil write skipped: pyModbusTCP unavailable coil={coil_address} value={_coil_value_label(value)}")
            return False
        if not plc_address:
            print(f"[PLC] Coil write skipped: empty PLC address coil={coil_address} value={_coil_value_label(value)}")
            return False
        conn = self._get_connection(plc_address)
        if conn is None:
            print(f"[PLC] Coil write skipped: no connection for {plc_address} coil={coil_address}")
            return False
        return conn.write_coil(coil_address, value)

    def write_coil_for_camera(
        self,
        camera_id: str,
        plc_address: str,
        coil_address: int,
        value: bool,
    ) -> bool:
        """Write a coil on behalf of a specific camera, with shared-coil aggregation.

        When multiple cameras share the same (plc_address, coil_address), this
        method tracks each camera's desired value and writes the aggregated result:
          - HIGH (True)  only when ALL cameras sharing the coil are in the HIGH state
          - LOW  (False) as soon as ANY camera is in the LOW/alert state

        This implements the NC "any-alert-wins" rule for both disconnect and HD coils.
        If only one camera uses a given coil the behaviour is identical to write_coil().
        """
        if not MODBUS_AVAILABLE:
            print(
                f"[PLC] Camera {camera_id} coil write skipped: pyModbusTCP unavailable "
                f"coil={coil_address} requested={_coil_value_label(value)}"
            )
            return False
        if not plc_address:
            print(
                f"[PLC] Camera {camera_id} coil write skipped: empty PLC address "
                f"coil={coil_address} requested={_coil_value_label(value)}"
            )
            return False
        if self.is_env_heartbeat_coil(plc_address, coil_address):
            print(
                f"[PLC] Camera {camera_id} coil write skipped: coil {coil_address} "
                "is reserved for env heartbeat"
            )
            return False
        key = (plc_address, coil_address)
        with self._coil_state_lock:
            if key not in self._coil_states:
                self._coil_states[key] = {}
            self._coil_states[key][camera_id] = value
            # Aggregate: LOW wins (any False → False)
            aggregated = all(self._coil_states[key].values())
            shared = len(self._coil_states[key])
        conn = self._get_connection(plc_address)
        if conn is None:
            print(
                f"[PLC] Camera {camera_id} coil write skipped: no connection for {plc_address} "
                f"coil={coil_address} requested={_coil_value_label(value)} aggregated={_coil_value_label(aggregated)}"
            )
            return False
        ok = conn.write_coil(coil_address, aggregated)
        if ok:
            if shared > 1:
                alert_cams = [
                    cid for cid, v in self._coil_states[key].items() if not v
                ]
                print(
                    f"[PLC] Shared coil {coil_address} on {plc_address} → "
                    f"{'HIGH/1' if aggregated else 'LOW/0'} "
                    f"(shared by {shared} cameras"
                    + (f", alerting: {alert_cams}" if alert_cams else ", all clear")
                    + ")"
                )
        else:
            print(
                f"[PLC] Camera {camera_id} coil write FAILED {plc_address} coil={coil_address} "
                f"requested={_coil_value_label(value)} aggregated={_coil_value_label(aggregated)} "
                f"participants={shared}"
            )
        return ok

    def unregister_camera(
        self,
        camera_id: str,
        plc_address: str,
        hd_coil: Optional[int],
        disc_coil: Optional[int],
        tamper_coil: Optional[int] = None,
        alarm_coil: Optional[int] = None,
        empty_coil_values: Optional[dict[int, bool]] = None,
    ):
        """Remove a camera and write the resulting physical coil state.

        Shared coils are recomputed from remaining cameras. If no cameras remain,
        ``empty_coil_values`` provides the final value for that coil.
        """
        empty_coil_values = empty_coil_values or {}
        camera_keys = {
            camera_id,
            f"{camera_id}:hd",
            f"{camera_id}:alarm",
            f"{camera_id}:disconnect",
            f"{camera_id}:tamper",
        }
        for coil in dict.fromkeys((hd_coil, disc_coil, tamper_coil, alarm_coil)):
            if coil is None or not plc_address:
                continue
            key = (plc_address, coil)
            with self._coil_state_lock:
                states = self._coil_states.get(key)
                if states is not None:
                    for cid in camera_keys:
                        states.pop(cid, None)
                if states:
                    aggregated = all(states.values())
                    remaining = len(states)
                else:
                    self._coil_states.pop(key, None)
                    if coil not in empty_coil_values:
                        continue
                    aggregated = empty_coil_values[coil]
                    remaining = 0
            # Re-write outside the lock to avoid holding it during I/O
            conn = self._get_connection(plc_address)
            if conn is not None:
                conn.write_coil(coil, aggregated)
                if remaining:
                    print(
                        f"[PLC] Camera {camera_id} unregistered from coil {coil} on {plc_address} → "
                        f"re-wrote aggregated {'HIGH/1' if aggregated else 'LOW/0'} "
                        f"for remaining {remaining} camera(s)"
                    )
                else:
                    print(
                        f"[PLC] Camera {camera_id} released coil {coil} on {plc_address} → "
                        f"{'HIGH/1' if aggregated else 'LOW/0'}"
                    )

    def write_register(self, plc_address: str, register_address: int, value: int) -> bool:
        """Write a holding register. Returns True on success."""
        if not MODBUS_AVAILABLE:
            print(f"[PLC] Register write skipped: pyModbusTCP unavailable register={register_address} value={value}")
            return False
        if not plc_address:
            print(f"[PLC] Register write skipped: empty PLC address register={register_address} value={value}")
            return False
        conn = self._get_connection(plc_address)
        if conn is None:
            print(f"[PLC] Register write skipped: no connection for {plc_address} register={register_address}")
            return False
        return conn.write_register(register_address, value)

    def signal_on(self, plc_address: str, coil_address: int) -> bool:
        """Assert a coil HIGH — person detected in ROI."""
        return self.write_coil(plc_address, coil_address, False)

    def signal_off(self, plc_address: str, coil_address: int) -> bool:
        """Assert a coil LOW — ROI is clear / no person."""
        return self.write_coil(plc_address, coil_address, True)

    def is_connected(self, plc_address: str) -> bool:
        """Return True if there is an open Modbus connection to this address.

        Non-blocking: if write_coil() currently holds conn._lock (which can take
        up to 1.4 s when PLC is unreachable), we fall back to the cached
        _last_open state rather than waiting.  The value may be 1–2 s stale,
        which is acceptable for a dashboard status indicator.
        """
        if not plc_address or not plc_address.strip():
            return False
        host, port = self._parse_address(plc_address)
        key = f"{host}:{port}"
        with self._lock:
            conn = self._connections.get(key)
        if conn is None or not conn._valid:
            return False
        # Try to acquire the lock without blocking.
        # If write_coil is running (holding the lock), return cached state.
        if not conn._lock.acquire(blocking=False):
            return conn._last_open
        try:
            result = conn._client is not None and conn._client.is_open
            conn._last_open = result
            return result
        finally:
            conn._lock.release()

    @staticmethod
    def _heartbeat_monitor_loop(
        host: str,
        port: int,
        stop_event: threading.Event,
        register: int,
        value: int,
        interval: float,
        coil: Optional[int] = None,
        coil_value: bool = True,
    ):
        """Persistent PLC heartbeat loop with its own dedicated _PlcConnection.

        The heartbeat uses a SEPARATE connection from the one shared by coil writes.
        This avoids lock contention: if the heartbeat is mid-reconnect (holding its
        connection lock for up to 1.4s), camera coil writes proceed immediately on
        their own connection without waiting.  Most PLCs support several concurrent
        Modbus TCP sessions so two connections is fine.
        """
        plc_address = f"{host}:{port}"
        print(
            f"[PLC] Heartbeat monitor started - {plc_address} "
            f"register {register}={value}"
            + (f", coil {coil}={_coil_value_label(coil_value)}" if coil is not None else "")
            + f" interval={interval}s"
        )
        # Shorter TCP timeout (1 s) means each failed attempt blocks for at most
        # 1 s + 0.2 s (retry sleep) + 1 s = 2.2 s instead of 4.2 s, so the
        # backoff schedule actually has time to take effect.
        _HB_TCP_TIMEOUT = 1.0
        _BACKOFF_FACTOR = 1.5   # gentler than 2× so recovery happens faster
        _MAX_BACKOFF    = 10.0  # cap at 10 s; no value in waiting longer
        conn = _PlcConnection(host, port, label=f"{host}:{port}[hb]", timeout=_HB_TCP_TIMEOUT)
        last_success_log = 0.0
        consecutive_failures = 0
        backoff = interval

        # Wall-clock scheduling: next_attempt_at is set to (cycle_start + backoff)
        # AFTER each attempt, so the window is counted from when the attempt began
        # rather than from when it finished.  This makes the backoff meaningful even
        # when write_register blocks longer than the nominal interval.
        next_attempt_at = time.monotonic()

        while not stop_event.is_set():
            # Wait until it is time for the next attempt.
            wait_secs = next_attempt_at - time.monotonic()
            if wait_secs > 0:
                if stop_event.wait(timeout=wait_secs):
                    break  # stop requested during sleep

            cycle_start = time.monotonic()
            try:
                register_ok = conn.write_register(register, value)
                coil_ok = True
                if coil is not None:
                    coil_ok = conn.write_coil(coil, coil_value)
                if register_ok and coil_ok:
                    consecutive_failures = 0
                    backoff = interval          # reset on success
                    now = time.time()
                    if now - last_success_log >= 30.0:
                        print(
                            f"[PLC] Heartbeat -> Register {register} = {value}"
                            + (f", Coil {coil} = {_coil_value_label(coil_value)}" if coil is not None else "")
                        )
                        last_success_log = now
                else:
                    consecutive_failures += 1
                    backoff = min(backoff * _BACKOFF_FACTOR, _MAX_BACKOFF)
                    if consecutive_failures in (1, 5) or consecutive_failures % 20 == 0:
                        print(
                            f"[PLC] Heartbeat failed {plc_address} count={consecutive_failures} "
                            f"(next retry in {backoff:.1f}s)"
                        )
            except Exception as exc:
                consecutive_failures += 1
                backoff = min(backoff * _BACKOFF_FACTOR, _MAX_BACKOFF)
                print(f"[PLC] Heartbeat exception {plc_address}: {exc}")

            # Schedule next attempt relative to when this one started so the
            # total wall-clock gap between attempts is always >= backoff.
            next_attempt_at = cycle_start + backoff

        conn.close()
        print(f"[PLC] Heartbeat monitor stopped - {plc_address}")

    @staticmethod
    def _disconnection_monitor_loop(host: str, port: int, stop_event: threading.Event):
        """Kept for backwards-compatibility — delegates to write_register on shared connection."""
        plc_address = f"{host}:{port}"
        print(f"[PLC] Disconnection monitor started - {plc_address}")
        last_success_log = 0.0
        consecutive_failures = 0
        while not stop_event.is_set():
            try:
                if plc_manager.write_register(plc_address, 4608, 2):
                    consecutive_failures = 0
                    now = time.time()
                    if now - last_success_log >= 30.0:
                        print(f"[PLC] Disconnection monitor heartbeat OK {plc_address} register 4608=2")
                        last_success_log = now
                else:
                    consecutive_failures += 1
                    if consecutive_failures in (1, 5) or consecutive_failures % 20 == 0:
                        print(f"[PLC] Disconnection monitor heartbeat failed {plc_address} count={consecutive_failures}")
            except Exception as exc:
                print(f"[PLC] Disconnection monitor exception {plc_address} - {exc}")
            stop_event.wait(timeout=0.5)
        print(f"[PLC] Disconnection monitor stopped - {plc_address}")

    def start_disconnection_monitor(self, plc_address: str):
        """Start an isolated daemon thread that writes heartbeat register 4608 = 2 every 0.5 s.

        The thread owns its own ModbusClient and never contends with coil-write
        operations on the shared _PlcConnection.  It runs as a daemon so it
        does not prevent process exit.

        Args:
            plc_address: 'host:port' or bare 'host' (uses 502).

        Example:
            plc_manager.start_disconnection_monitor("192.168.1.5:502")
        """
        if not (MODBUS_AVAILABLE or PYMODBUS_AVAILABLE) or not plc_address or not plc_address.strip():
            return
        host, port = self._parse_address(plc_address)
        if not _is_valid_host(host):
            print(f"[PLC] Disconnection monitor — invalid host '{host}'")
            return

        monitor_address = f"{host}:{port}"
        register = _env_int("HEARTBEAT_REGISTER", 4608)
        value = _env_int("HEARTBEAT_VALUE", 2)
        interval = max(0.1, _env_float("HEARTBEAT_INTERVAL", 0.5))
        env_host = (os.getenv("PLC_IP") or "").strip()
        env_port = _env_int("PLC_PORT", 502)
        if host == env_host and port == env_port:
            coil = _env_optional_int_any("HEARTBEAT_COIL", "HEARTBEAT_COIL_ADDRESS")
            coil_value = _env_bool("HEARTBEAT_COIL_VALUE", True)
        else:
            coil = None
            coil_value = True

        with self._monitor_lock:
            if monitor_address in self._monitor_running and self._monitor_running[monitor_address]:
                print(f"[PLC] Heartbeat monitor already running for {monitor_address}")
                return
            stop_event = threading.Event()
            self._monitor_running[monitor_address] = True
            self._monitor_stop_events[monitor_address] = stop_event
            thread = threading.Thread(
                target=PlcManager._heartbeat_monitor_loop,
                args=(host, port, stop_event, register, value, interval, coil, coil_value),
                daemon=True,   # dies automatically when main process exits
                name=f"plc-heartbeat-{host}:{port}",
            )
            thread.start()
            self._monitor_threads[monitor_address] = thread

    def start_env_heartbeat_monitor(self):
        """Start the heartbeat monitor configured by PLC_IP and PLC_PORT."""
        host = (os.getenv("PLC_IP") or "").strip()
        if not host:
            return
        port = _env_int("PLC_PORT", 502)
        self.start_disconnection_monitor(f"{host}:{port}")

    def stop_disconnection_monitor(self, plc_address: str):
        """Stop the disconnection monitor for a given PLC address."""
        if not plc_address or not plc_address.strip():
            return
        host, port = self._parse_address(plc_address)
        monitor_address = f"{host}:{port}"
        with self._monitor_lock:
            stop_event = self._monitor_stop_events.pop(monitor_address, None)
            self._monitor_running.pop(monitor_address, None)
            self._monitor_threads.pop(monitor_address, None)
        if stop_event is not None:
            stop_event.set()  # wake the sleep, thread exits on next loop iteration

    def stop_all_disconnection_monitors(self):
        """Stop all running disconnection monitor threads."""
        with self._monitor_lock:
            addresses = list(self._monitor_running.keys())
        for plc_address in addresses:
            self.stop_disconnection_monitor(plc_address)

    def shutdown(self):
        """Close all Modbus connections cleanly."""
        # Stop all disconnection monitors
        self.stop_all_disconnection_monitors()
        
        with self._lock:
            connections = list(self._connections.values())
            self._connections.clear()
        for conn in connections:
            try:
                conn.close()
            except Exception:
                pass
        print("[PLC] All Modbus connections closed")

    def write_all_coils_low(self):
        """Drive every tracked camera coil LOW (0/False) on application shutdown.

        Iterates _coil_states (populated by write_coil_for_camera) and writes
        False to every (plc_address, coil) pair.  This ensures the PLC sees an
        alert/disconnected state when the PC application closes, rather than the
        coils freezing at whatever value was last written.
        """
        with self._coil_state_lock:
            coil_keys = list(self._coil_states.keys())
        if not coil_keys:
            print("[PLC] Shutdown LOW: no coils registered — nothing to write")
            return
        print(f"[PLC] Shutdown LOW: driving {len(coil_keys)} coil(s) LOW...")
        for plc_address, coil in coil_keys:
            conn = self._get_connection(plc_address)
            if conn is not None:
                ok = conn.write_coil(coil, False)
                print(
                    f"[PLC] Shutdown LOW: coil {coil} on {plc_address} → "
                    + ("LOW/0 OK" if ok else "FAILED")
                )
        print("[PLC] Shutdown LOW: done")


# Module-level singleton
plc_manager = PlcManager()
