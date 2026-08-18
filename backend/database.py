"""database.py — MSSQL (SQL Server) client for Human Detection System.

Tables:
  users           — user accounts
  cameras         — camera configurations
  detections      — detection event log
  detection_stats — daily aggregated stats

Uses pyodbc with a MySQL-compatible wrapper layer so all existing app.py /
camera_manager.py code continues to work with %s placeholders and
cursor(dictionary=True) semantics.

get_db() returns a context-managed connection; callers must use it as:

    with get_db() as conn:
        cur = conn.cursor(dictionary=True)
        ...
        conn.commit()    # for writes
"""

import json
import queue
import threading

import pyodbc

from config import Config

_pool_lock = threading.Lock()

# ---------------------------------------------------------------------------
# Connection pool
# ---------------------------------------------------------------------------
# Opening a new pyodbc/MSSQL connection creates a TCP socket + auth handshake
# that typically takes 0.5–2 seconds.  Doing that on every HTTP request (and
# especially on the dashboard’s 5-second polling loop) stalls the event loop
# long enough for other requests — including ROI saves — to time out.
#
# The pool keeps up to _POOL_SIZE connections alive and reuses them.  The TCP
# handshake is paid only once (or after an idle-timeout reconnect).
_POOL_SIZE = 4
_conn_pool: queue.Queue = queue.Queue(maxsize=_POOL_SIZE)
_pool_initialized = False


def _pool_init():
    """Eagerly fill the pool.  Called once from init_db()."""
    global _pool_initialized
    with _pool_lock:
        if _pool_initialized:
            return
        _pool_initialized = True
    filled = 0
    for _ in range(_POOL_SIZE):
        try:
            _conn_pool.put_nowait(_make_connection())
            filled += 1
        except Exception as e:
            print(f"[DB] Pool init: could not pre-open connection: {e}")
    if filled:
        print(f"[DB] Connection pool ready ({filled}/{_POOL_SIZE} connections)")


def _pool_checkout() -> pyodbc.Connection:
    """Get a live connection from the pool, discarding any stale ones.

    Stale connections (SQL Server dropped them after idle timeout or restart)
    raise 08S01 / error 233 on first use.  We probe with SELECT 1 before
    returning so callers never receive a dead socket.
    """
    while True:
        try:
            raw = _conn_pool.get_nowait()
        except queue.Empty:
            break
        # Validate: a SELECT 1 that fails means the connection is dead.
        try:
            raw.cursor().execute("SELECT 1")
            return raw
        except Exception:
            try:
                raw.close()
            except Exception:
                pass
            # Discard and try next pooled connection
    # Pool exhausted (or all stale) — open a fresh connection
    return _make_connection()


def _pool_checkin(raw: pyodbc.Connection):
    """Return a healthy connection to the pool, closing it if the pool is full."""
    try:
        _conn_pool.put_nowait(raw)
    except queue.Full:
        try:
            raw.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# RowDict — supports both dict-style and integer-index access
# ---------------------------------------------------------------------------

class RowDict(dict):
    """Dict subclass that also allows row[0] integer indexing (MySQL compat)."""
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


# ---------------------------------------------------------------------------
# MSSQL Cursor / Connection wrappers
# ---------------------------------------------------------------------------

class MSSQLCursor:
    """Wraps a pyodbc cursor to provide MySQL-compatible interface.

    Key differences handled:
    - %s placeholders  ->  ? (pyodbc uses ?)
    - fetchone/fetchall return RowDict objects (support both name and index access)
    """

    def __init__(self, raw_cursor):
        self._cur = raw_cursor

    def execute(self, sql: str, params=None):
        converted_sql = sql.replace('%s', '?')
        if params is not None:
            self._cur.execute(converted_sql, list(params) if isinstance(params, list) else params)
        else:
            self._cur.execute(converted_sql)
        return self

    def fetchone(self):
        row = self._cur.fetchone()
        if row is None:
            return None
        cols = [d[0] for d in self._cur.description]
        return RowDict(zip(cols, row))

    def fetchall(self) -> list:
        if self._cur.description is None:
            return []
        cols = [d[0] for d in self._cur.description]
        return [RowDict(zip(cols, row)) for row in self._cur.fetchall()]

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    def close(self):
        self._cur.close()


class MSSQLConnection:
    """Wraps a pyodbc connection to provide MySQL-compatible interface."""

    def __init__(self, raw_conn):
        self._conn = raw_conn

    def cursor(self, dictionary=False):
        """Return an MSSQLCursor (dictionary param accepted but ignored — always dict)."""
        return MSSQLCursor(self._conn.cursor())

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


# ---------------------------------------------------------------------------
# Connection factory
# ---------------------------------------------------------------------------

def _get_odbc_driver() -> str:
    """Return the best available MSSQL ODBC driver."""
    available = pyodbc.drivers()
    for preferred in [
        'ODBC Driver 18 for SQL Server',
        'ODBC Driver 17 for SQL Server',
        'ODBC Driver 13 for SQL Server',
        'SQL Server Native Client 11.0',
        'SQL Server',
    ]:
        if preferred in available:
            return preferred
    if available:
        return available[0]
    return 'SQL Server'


def _make_connection() -> pyodbc.Connection:
    """Create a new pyodbc connection to SQL Server."""
    driver = _get_odbc_driver()
    conn_str = (
        f"DRIVER={{{driver}}};"
        f"SERVER={Config.MSSQL_SERVER};"
        f"DATABASE={Config.MSSQL_DB};"
        f"UID={Config.MSSQL_USER};"
        f"PWD={Config.MSSQL_PASSWORD};"
        f"TrustServerCertificate=yes;"
        f"Encrypt=no;"
    )
    conn = pyodbc.connect(conn_str, autocommit=False, timeout=10)
    # Cap per-operation time so a stale or dead connection fails fast.
    try:
        conn.timeout = 5
    except Exception:
        pass
    return conn


def _ensure_database_exists():
    """Connect to master and create the application database if it does not exist."""
    try:
        driver = _get_odbc_driver()
        conn_str = (
            f"DRIVER={{{driver}}};"
            f"SERVER={Config.MSSQL_SERVER};"
            f"DATABASE=master;"
            f"UID={Config.MSSQL_USER};"
            f"PWD={Config.MSSQL_PASSWORD};"
            f"TrustServerCertificate=yes;"
            f"Encrypt=no;"
        )
        conn = pyodbc.connect(conn_str, autocommit=True, timeout=10)
        cur = conn.cursor()
        cur.execute("SELECT name FROM sys.databases WHERE name = ?", (Config.MSSQL_DB,))
        if not cur.fetchone():
            cur.execute(f"CREATE DATABASE [{Config.MSSQL_DB}]")
            print(f"[DB] Created database [{Config.MSSQL_DB}]")
        conn.close()
        print(f"[DB] Database [{Config.MSSQL_DB}] ready")
    except Exception as e:
        print(f"[DB] Could not ensure database: {e}")


# ---------------------------------------------------------------------------
# Context manager returned by get_db()
# ---------------------------------------------------------------------------

class _DBContext:
    """Context manager that checks out a pooled connection and returns it on exit."""

    def __init__(self):
        try:
            self._raw = _pool_checkout()
        except Exception as e:
            raise RuntimeError(f"Database connection failed: {e}")

    def __enter__(self) -> MSSQLConnection:
        return MSSQLConnection(self._raw)

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            # Do NOT call rollback() here — on a dead/stale TCP connection,
            # rollback() waits for a server response and can hang for the OS TCP
            # timeout (minutes).  MSSQL auto-rollbacks any open transaction when
            # the connection is physically closed, so this is safe.
            try:
                self._raw.close()
            except Exception:
                pass
        else:
            _pool_checkin(self._raw)
        return False  # do not suppress exceptions


def get_db():
    """Return a context-managed pooled MSSQL connection.

    Returns None if the database is unavailable (callers check before using with).
    """
    try:
        return _DBContext()
    except RuntimeError as e:
        print(f"[DB] get_db failed: {e}")
        return None


def close_db():
    """Drain and close all pooled connections (called on server shutdown)."""
    drained = 0
    while True:
        try:
            raw = _conn_pool.get_nowait()
            raw.close()
            drained += 1
        except (queue.Empty, Exception):
            break
    if drained:
        print(f"[DB] Closed {drained} pooled connection(s)")


def init_db():
    """Create tables and indexes if they don't exist. Safe to call on every startup."""
    _ensure_database_exists()
    ctx = get_db()
    if ctx is None:
        print("[DB] Cannot initialize — no MSSQL connection")
        return
    try:
        with ctx as conn:
            cur = conn.cursor()

            # ── users ─────────────────────────────────────────────────────────
            cur.execute("""
                IF OBJECT_ID('users', 'U') IS NULL
                CREATE TABLE users (
                    id          INT IDENTITY(1,1) PRIMARY KEY,
                    username    NVARCHAR(120) NOT NULL,
                    password    NVARCHAR(255) NOT NULL,
                    emp_name    NVARCHAR(200) DEFAULT '',
                    emp_id      NVARCHAR(100) DEFAULT '',
                    designation NVARCHAR(200) DEFAULT '',
                    access_type NVARCHAR(10)  NOT NULL DEFAULT 'user',
                    CONSTRAINT uq_users_username UNIQUE (username)
                )
            """)

            # ── cameras ───────────────────────────────────────────────────────
            cur.execute("""
                IF OBJECT_ID('cameras', 'U') IS NULL
                CREATE TABLE cameras (
                    id                         INT IDENTITY(1,1) PRIMARY KEY,
                    camera_id                  NVARCHAR(50)  NOT NULL,
                    name                       NVARCHAR(200) NOT NULL,
                    ip_address                 NVARCHAR(100) DEFAULT '',
                    port                       NVARCHAR(20)  DEFAULT '',
                    cam_username               NVARCHAR(100) DEFAULT 'admin',
                    cam_password               NVARCHAR(255) DEFAULT '',
                    stream                     NVARCHAR(10)  DEFAULT '1',
                    camera_type                NVARCHAR(50)  DEFAULT 'IP',
                    camera_model               NVARCHAR(50)  DEFAULT 'generic',
                    bay_name                   NVARCHAR(200) DEFAULT '',
                    plc_address                NVARCHAR(100) DEFAULT '',
                    hd_alert_address           NVARCHAR(50)  DEFAULT '',
                    alarm_alert_address        NVARCHAR(50)  DEFAULT '',
                    camera_disconnection_alert NVARCHAR(50)  DEFAULT '',
                    tamper_alert_address       NVARCHAR(50)  DEFAULT '',
                    rtsp_url                   NVARCHAR(MAX),
                    roi_polygon                NVARCHAR(MAX) DEFAULT NULL,
                    roi_zones                  NVARCHAR(MAX) DEFAULT NULL,
                    roi_detection_point        NVARCHAR(10)  NOT NULL DEFAULT 'top',
                    detection_enabled          BIT           NOT NULL DEFAULT 1,
                    tamper_detection_enabled   BIT           NOT NULL DEFAULT 0,
                    tamper_manual_points       NVARCHAR(MAX) DEFAULT NULL,
                    tamper_settings            NVARCHAR(MAX) DEFAULT NULL,
                    CONSTRAINT uq_cameras_camera_id UNIQUE (camera_id)
                )
            """)

            cur.execute("""
                IF COL_LENGTH('cameras', 'roi_detection_point') IS NULL
                ALTER TABLE cameras ADD roi_detection_point NVARCHAR(10) NOT NULL DEFAULT 'top'
            """)
            cur.execute("""
                IF COL_LENGTH('cameras', 'tamper_detection_enabled') IS NULL
                ALTER TABLE cameras ADD tamper_detection_enabled BIT NOT NULL DEFAULT 0
            """)
            cur.execute("""
                IF COL_LENGTH('cameras', 'tamper_manual_points') IS NULL
                ALTER TABLE cameras ADD tamper_manual_points NVARCHAR(MAX) DEFAULT NULL
            """)
            cur.execute("""
                IF COL_LENGTH('cameras', 'tamper_settings') IS NULL
                ALTER TABLE cameras ADD tamper_settings NVARCHAR(MAX) DEFAULT NULL
            """)
            cur.execute("""
                IF COL_LENGTH('cameras', 'tamper_alert_address') IS NULL
                ALTER TABLE cameras ADD tamper_alert_address NVARCHAR(50) DEFAULT ''
            """)
            cur.execute("""
                IF COL_LENGTH('cameras', 'alarm_alert_address') IS NULL
                ALTER TABLE cameras ADD alarm_alert_address NVARCHAR(50) DEFAULT ''
            """)

            # ── detections ────────────────────────────────────────────────────
            cur.execute("""
                IF OBJECT_ID('detections', 'U') IS NULL
                CREATE TABLE detections (
                    id           BIGINT IDENTITY(1,1) PRIMARY KEY,
                    camera_id    NVARCHAR(50)   NOT NULL,
                    camera_name  NVARCHAR(200)  DEFAULT '',
                    bay_name     NVARCHAR(200)  DEFAULT '',
                    roi_id       NVARCHAR(100)  DEFAULT '',
                    roi_name     NVARCHAR(200)  DEFAULT '',
                    alert_label  NVARCHAR(500)  DEFAULT '',
                    timestamp    DATETIME2(3)   NOT NULL,
                    human_count  INT            DEFAULT 0,
                    threshold    INT            DEFAULT 1,
                    detections   NVARCHAR(MAX)  DEFAULT NULL,
                    reason       NVARCHAR(200)  DEFAULT '',
                    snapshot     NVARCHAR(500)  DEFAULT '',
                    detection_id NVARCHAR(100)  DEFAULT ''
                )
            """)

            cur.execute("""
                IF NOT EXISTS (
                    SELECT 1 FROM sys.indexes
                    WHERE name = 'idx_cam_ts' AND object_id = OBJECT_ID('detections')
                )
                CREATE INDEX idx_cam_ts ON detections (camera_id, timestamp)
            """)

            cur.execute("""
                IF NOT EXISTS (
                    SELECT 1 FROM sys.indexes
                    WHERE name = 'idx_roi_ts' AND object_id = OBJECT_ID('detections')
                )
                CREATE INDEX idx_roi_ts ON detections (roi_id, timestamp)
            """)

            cur.execute("""
                IF NOT EXISTS (
                    SELECT 1 FROM sys.indexes
                    WHERE name = 'idx_ts' AND object_id = OBJECT_ID('detections')
                )
                CREATE INDEX idx_ts ON detections (timestamp)
            """)

            # ── detection_stats ───────────────────────────────────────────────
            cur.execute("""
                IF OBJECT_ID('detection_stats', 'U') IS NULL
                CREATE TABLE detection_stats (
                    id              INT IDENTITY(1,1) PRIMARY KEY,
                    date            DATE          NOT NULL,
                    camera_id       NVARCHAR(50)  NOT NULL,
                    roi_id          NVARCHAR(100) NOT NULL DEFAULT '',
                    camera_name     NVARCHAR(200) DEFAULT '',
                    bay_name        NVARCHAR(200) DEFAULT '',
                    roi_name        NVARCHAR(200) DEFAULT '',
                    detection_count INT           NOT NULL DEFAULT 0,
                    human_count     INT           NOT NULL DEFAULT 0,
                    CONSTRAINT uq_date_cam_roi UNIQUE (date, camera_id, roi_id)
                )
            """)

            cur.execute("""
                IF NOT EXISTS (
                    SELECT 1 FROM sys.indexes
                    WHERE name = 'idx_date' AND object_id = OBJECT_ID('detection_stats')
                )
                CREATE INDEX idx_date ON detection_stats (date)
            """)

            conn.commit()
            print("[DB] MSSQL tables ready")
    except Exception as e:
        print(f"[DB] Table creation error: {e}")
    # Pre-warm connection pool so the first few HTTP requests don't pay the
    # TCP handshake cost.  Runs in a background thread so startup isn't delayed.
    import threading as _t
    _t.Thread(target=_pool_init, daemon=True, name="db-pool-init").start()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def row_to_camera(row: dict | None) -> dict | None:
    """Normalise an MSSQL camera row for the application layer."""
    if row is None:
        return None
    cam = dict(row)
    cam.pop("id", None)

    for field in ("roi_zones", "roi_polygon", "tamper_manual_points", "tamper_settings"):
        val = cam.get(field)
        if isinstance(val, str) and val:
            try:
                cam[field] = json.loads(val)
            except Exception:
                cam[field] = [] if field in ("roi_zones", "tamper_manual_points") else ({} if field == "tamper_settings" else None)
        elif val is None:
            cam[field] = [] if field in ("roi_zones", "tamper_manual_points") else ({} if field == "tamper_settings" else None)

    # MSSQL BIT columns return Python bool; ensure consistent bool type
    cam["detection_enabled"] = bool(cam.get("detection_enabled", True))
    cam["tamper_detection_enabled"] = bool(cam.get("tamper_detection_enabled", False))
    point = str(cam.get("roi_detection_point") or "top").strip().lower()
    cam["roi_detection_point"] = point if point in {"top", "center", "bottom"} else "top"
    return cam


def row_to_dict(cursor, row):
    """Compatibility shim — kept so imports don't break."""
    return row
