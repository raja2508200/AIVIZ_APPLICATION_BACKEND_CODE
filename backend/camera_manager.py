
import asyncio
import gc
import queue as _queue
import json
import os
import socket
import threading
import time
import uuid
import cv2
import numpy as np
from datetime import datetime
from urllib.parse import unquote
from vidgear.gears import CamGear
from concurrent.futures import ThreadPoolExecutor
import re
from config import Config
from database import get_db
from detector import detect_humans
from plc_manager import plc_manager
from tamper import TamperSettings, create_tamper_detection_pipeline, normalize_settings, points_for_frontend

# ---------------------------------------------------------------------------
# Fast JPEG encoder — PyTurboJPEG (libjpeg-turbo) when available, else OpenCV.
# ---------------------------------------------------------------------------
try:
    from turbojpeg import TurboJPEG, TJSAMP_420  # type: ignore
    _tj = TurboJPEG()
    _TURBOJPEG = True
    print("[CameraManager] Using TurboJPEG for accelerated JPEG encoding")
except Exception:
    _tj = None
    _TURBOJPEG = False


def jpeg_encode(frame: np.ndarray, quality: int = 70) -> bytes | None:
    """Encode BGR ndarray to JPEG bytes. Uses libjpeg-turbo when installed."""
    if frame is None or frame.size == 0:
        return None
    try:
        if _TURBOJPEG:
            return _tj.encode(frame, quality=quality, jpeg_subsample=TJSAMP_420)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
        return buf.tobytes() if ok else None
    except Exception as e:
        print(f"[CameraManager] JPEG encode error: {e}")
        return None


def _make_message_frame_bytes(message: str, quality: int = 70) -> bytes:
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    font = cv2.FONT_HERSHEY_SIMPLEX
    font_scale = 0.9
    thickness = 2
    (tw, th), _ = cv2.getTextSize(message, font, font_scale, thickness)
    x = max(20, (frame.shape[1] - tw) // 2)
    y = (frame.shape[0] + th) // 2
    cv2.putText(frame, message, (x, y), font, font_scale, (255, 255, 255), thickness, cv2.LINE_AA)
    return jpeg_encode(frame, quality=quality) or b""


_TAMPER_FRAME_BYTES = _make_message_frame_bytes("Camera tamper detected", quality=70)
_RECONNECTING_FRAME_BYTES = _make_message_frame_bytes("Camera reconnecting", quality=70)

# ---------------------------------------------------------------------------
# FFmpeg / OpenCV capture tuning
# ---------------------------------------------------------------------------
# 1. Force TCP transport for RTSP.
#    UDP is the default and suffers packet loss on busy LANs → "PPS id out of
#    range", "error while decoding MB", "Could not find ref with POC" decoder
#    errors and the resulting grey / coloured glitch frames in the MJPEG stream.
#    TCP adds no meaningful latency on a LAN and eliminates nearly all of them.
# 2. Silence FFmpeg's AV_LOG_ERROR messages so the console isn't flooded with
#    decode-error noise.  Level 0 = AV_LOG_PANIC — only truly fatal messages
#    are kept; everything below panic (errors, warnings, info) is hidden.
# Both env vars are also set at the very top of launcher.py (before any
# cv2 import) as the primary mechanism.  These setdefault calls are a
# belt-and-suspenders fallback for when camera_manager is imported without
# going through launcher.py.
_FFMPEG_CAP_OPTIONS = (
    "rtsp_transport;tcp"      # TCP: no UDP packet loss
    "|fflags;+discardcorrupt" # drop corrupt packets → decoder never sees them
    "|stimeout;10000000"      # 10 s socket timeout (µs) for fast dead-cam detect
)
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", _FFMPEG_CAP_OPTIONS)
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL",         "-8")


# Module-level reference — keeps the ctypes callback alive so it is never GC'd
# while cameras are running (ctypes CFUNCTYPE callbacks are garbage-collected
# the moment no Python object holds a reference).
_FFMPEG_SILENT_CB = None


def _try_silence_ffmpeg() -> None:
    """Suppress all FFmpeg log output by installing a no-op av_log callback.

    Why av_log_set_callback, not av_log_set_level
    ---------------------------------------------
    OpenCV's VideoCapture backend installs its OWN av_log callback which
    ignores the global log level and prints all AV_LOG_ERROR (and above)
    messages directly to stderr.  Setting av_log_set_level(-8) therefore
    has no effect — the callback never checks the level.

    Replacing the callback with a Python no-op completely silences FFmpeg
    output regardless of what log level is set.  The replacement survives
    VideoCapture open/close cycles because neither OpenCV nor FFmpeg resets
    an externally-installed callback.

    The module-level ``_FFMPEG_SILENT_CB`` reference prevents the ctypes
    function object from being garbage-collected.
    """
    global _FFMPEG_SILENT_CB
    import ctypes
    import pathlib

    # av_log callback signature:
    #   void cb(void *avcl, int level, const char *fmt, va_list vl)
    # va_list on Windows x64 is pointer-sized — c_void_p works.
    _CB_T = ctypes.CFUNCTYPE(
        None,
        ctypes.c_void_p,   # void *avcl
        ctypes.c_int,      # int level
        ctypes.c_char_p,   # const char *fmt
        ctypes.c_void_p,   # va_list vl
    )

    @_CB_T
    def _silent(avcl, level, fmt, vl):   # noqa: ANN001
        pass   # discard everything

    def _apply(path_or_name: str) -> bool:
        try:
            lib = ctypes.CDLL(path_or_name)
            # Install no-op callback — overrides any callback OpenCV set.
            cb_fn = lib.av_log_set_callback
            cb_fn.restype  = None
            cb_fn.argtypes = [ctypes.c_void_p]
            cb_fn(_silent)
            # Belt-and-suspenders: also set level to AV_LOG_QUIET.
            lv_fn = lib.av_log_set_level
            lv_fn.restype  = None
            lv_fn.argtypes = [ctypes.c_int]
            lv_fn(-8)
            return True
        except Exception:
            return False

    # ── Search order ──────────────────────────────────────────────────────
    # 1. pip opencv-python: all FFmpeg bundled in opencv_videoio_ffmpeg*.dll
    # 2. conda / system:    separate avutil*.dll
    # 3. Bare names on PATH as last resort
    try:
        import cv2 as _cv2_l
        cv2_dir = pathlib.Path(_cv2_l.__file__).parent
        for pattern in ("opencv_videoio_ffmpeg*.dll", "avutil*.dll"):
            for search_dir in (cv2_dir, cv2_dir.parent):
                for dll in sorted(search_dir.glob(pattern)):
                    if _apply(str(dll)):
                        _FFMPEG_SILENT_CB = _silent   # keep alive
                        print(f"[CameraManager] FFmpeg log silenced via {dll.name}")
                        return
    except Exception:
        pass

    for name in [
        "opencv_videoio_ffmpeg4100_64", "opencv_videoio_ffmpeg490_64",
        "opencv_videoio_ffmpeg480_64",  "opencv_videoio_ffmpeg470_64",
        "avutil-59", "avutil-58", "avutil-57", "avutil-56", "avutil",
    ]:
        if _apply(name + ".dll"):
            _FFMPEG_SILENT_CB = _silent
            print(f"[CameraManager] FFmpeg log silenced via {name}.dll")
            return

    print("[CameraManager] Could not silence FFmpeg log (DLL not found — expect decoder noise)")

# ---------------------------------------------------------------------------
# Event-loop reference — set by app.py on startup so StreamBroadcaster can
# bridge camera threads → async MJPEG consumers without extra threads.
# ---------------------------------------------------------------------------
_main_loop: asyncio.AbstractEventLoop | None = None


def set_event_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Register the running asyncio event loop so async MJPEG consumers work."""
    global _main_loop
    _main_loop = loop

# ---------------------------------------------------------------------------
# Ping utility — fast IP reachability check using pythonping (ICMP)
# Falls back to TCP socket if pythonping is unavailable or needs root
# ---------------------------------------------------------------------------
try:
    from pythonping import ping as _icmp_ping
    _PING_AVAILABLE = True
except ImportError:
    _PING_AVAILABLE = False
    print("[CameraManager] pythonping not installed — using TCP fallback for ping")

# pythonping is NOT thread-safe: it uses shared global state for ICMP transaction
# IDs, so concurrent calls from multiple watchdog threads produce
# "request ask for transaction_id=X but got id=Y, Skipping" errors and
# spurious failures.  Serialise all ICMP calls through this lock.
_icmp_ping_lock = threading.Lock()


def _ping_host(host: str, timeout: float = 1.0, port: int = 554) -> bool:
    """Return True if host is reachable.

    Strategy:
    1. TCP connect to the camera's RTSP port — fast, thread-safe, always
       available.  This is the primary check.
    2. ICMP ping via pythonping as a secondary confirmation when TCP fails,
       serialised through a global lock to avoid transaction-ID collisions
       from concurrent watchdog threads.
    """
    if not host:
        return False

    # --- Primary check: TCP connect to RTSP port ----------------------------
    # We use a shorter timeout here so ICMP (below) still has time within the
    # caller's overall timeout budget.
    tcp_timeout = min(timeout, 1.0)
    try:
        with socket.create_connection((host, port), timeout=tcp_timeout):
            return True
    except Exception:
        pass  # fall through to ICMP

    # --- Secondary check: ICMP ping (serialised) ----------------------------
    if _PING_AVAILABLE:
        try:
            with _icmp_ping_lock:
                resp = _icmp_ping(host, count=1, timeout=timeout, verbose=False)
            if resp.success():
                return True
        except Exception:
            pass

    return False

# ---------------------------------------------------------------------------
# Image-log global toggle
# ---------------------------------------------------------------------------
_image_log_enabled: bool = True
_image_log_lock = threading.Lock()


def set_image_log(enabled: bool):
    """Enable or disable saving snapshot images on detection events."""
    global _image_log_enabled
    with _image_log_lock:
        _image_log_enabled = enabled
    print(f"[CameraManager] Image log {'enabled' if enabled else 'disabled'}")


# ── Memory monitoring ─────────────────────────────────────────────────────────
try:
    import psutil
    _PSUTIL_AVAILABLE = True
except ImportError:
    _PSUTIL_AVAILABLE = False
    #print("[CameraManager] psutil not installed — memory monitoring disabled")


def _get_memory_usage_mb():
    """Return current process memory usage in MB."""
    if not _PSUTIL_AVAILABLE:
        return 0
    try:
        process = psutil.Process(os.getpid())
        return process.memory_info().rss / (1024 * 1024)
    except Exception:
        return 0


def _get_system_memory_percent():
    """Return system memory usage percentage."""
    if not _PSUTIL_AVAILABLE:
        return 0
    try:
        return psutil.virtual_memory().percent
    except Exception:
        return 0


# ── Memory limits ─────────────────────────────────────────────────────────────
# Kill threshold: if process exceeds this, start aggressive cleanup
MEMORY_SOFT_LIMIT_MB = int(os.environ.get("MEMORY_SOFT_LIMIT_MB", 2048))  # 2 GB default
MEMORY_HARD_LIMIT_MB = int(os.environ.get("MEMORY_HARD_LIMIT_MB", 3072))  # 3 GB hard limit
SYSTEM_MEMORY_THRESHOLD = int(os.environ.get("SYSTEM_MEMORY_THRESHOLD", 85))  # 85 % system RAM

#print(f"[CameraManager] Memory limits — soft: {MEMORY_SOFT_LIMIT_MB}MB, hard: {MEMORY_HARD_LIMIT_MB}MB")

# ── Thread pools ─────────────────────────────────────────────────────────────
# Each camera runs its own capture / detect / plc-result pipeline threads
# connected by bounded _queue.Queue instances (maxsize=1). Thread pools below
# serve only fire-and-forget I/O tasks that must not block pipeline threads.
_cpu_count = os.cpu_count() or 4

# Logging workers: cv2.imwrite() + MongoDB inserts. The plc-result thread
# submits here and returns immediately — disk/DB latency never stalls the pipeline.
_log_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="log")

# PLC workers: fire-and-forget Modbus TCP writes (max 0.3 s timeout each).
_plc_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="plc")

#print(f"[CameraManager] Thread pools — log:2  plc:4  (CPU cores: {_cpu_count})")

# ── Pending log task counter ───────────────────────────────────────────────────
_pending_log_count = 0
_pending_log_lock = threading.Lock()
MAX_PENDING_LOGS = 10        # max concurrent log I/O tasks


def _can_submit_log():
    with _pending_log_lock:
        return _pending_log_count < MAX_PENDING_LOGS


def _increment_pending_log():
    global _pending_log_count
    with _pending_log_lock:
        _pending_log_count += 1


def _decrement_pending_log():
    global _pending_log_count
    with _pending_log_lock:
        _pending_log_count = max(0, _pending_log_count - 1)


# ── Frame quality thresholds ───────────────────────────────────────
# Frames below these dimensions or brightness are tagged "low" quality.
# "ok" requires _FRAME_OK_STREAK consecutive passing frames so a single
# good frame after a broken stream doesn’t prematurely clear the overlay.
_FRAME_MIN_W       = 160   # pixels
_FRAME_MIN_H       = 120   # pixels
_FRAME_MIN_BRIGHTNESS = 3.0  # mean 0–255; below this = all-black / broken
_FRAME_OK_STREAK   = 2     # consecutive good frames to declare quality “ok”
_FRAME_MIN_VARIATION = 1.5  # thumbnail stddev; below this = blank/corrupt/stuck-looking
_FROZEN_FRAME_RECONNECT_SECONDS = float(os.getenv("FROZEN_FRAME_RECONNECT_SECONDS", "0"))
_FROZEN_FRAME_MIN_IDENTICAL = int(os.getenv("FROZEN_FRAME_MIN_IDENTICAL", "5"))
_STALE_FRAME_RECONNECT_SECONDS = float(
    os.getenv("STALE_FRAME_RECONNECT_SECONDS", str(_FROZEN_FRAME_RECONNECT_SECONDS))
)
_PING_INTERVAL_SECONDS = float(os.getenv("CAMERA_PING_INTERVAL_SECONDS", "1.0"))
_PING_RETRY_INTERVAL_SECONDS = float(os.getenv("CAMERA_PING_RETRY_INTERVAL_SECONDS", "0.5"))
_PING_TIMEOUT_SECONDS = float(os.getenv("CAMERA_PING_TIMEOUT_SECONDS", "1.0"))
_PING_FAIL_THRESHOLD = max(1, int(os.getenv("CAMERA_PING_FAIL_THRESHOLD", "1")))
_PING_RECOVERY_THRESHOLD = max(1, int(os.getenv("CAMERA_PING_RECOVERY_THRESHOLD", "2")))
_PING_TRIGGER_RECONNECT = os.getenv("CAMERA_PING_TRIGGER_RECONNECT", "false").strip().lower() == "true"

class StreamBroadcaster:
    """Zero-queue, event-swap broadcaster.

    Design
    ------
    - ``_latest``      : the most recently encoded JPEG bytes (shared by all clients).
    - ``_frame_ready`` : an asyncio.Event that acts as a one-shot pulse.

    On every new frame (called from camera thread via call_soon_threadsafe):
      1. Store new bytes in ``_latest``.
      2. Swap in a fresh Event as ``_frame_ready``.
      3. Set the *old* Event — every coroutine awaiting it wakes immediately.

    Each MJPEG client coroutine:
      - Holds a reference to the current ``_frame_ready`` event.
      - ``await event.wait()`` — wakes as soon as that frame fires.
      - Reads ``_latest`` (same object, zero copy for the bytes themselves).
      - Moves on to the next event reference.

    Result: zero queue, zero backlog.  Slow clients *skip* frames rather than
    buffering them — latency stays at one frame (≤ 1/fps seconds) regardless
    of how many clients are connected or how fast they consume.
    """

    def __init__(self, camera_id: str, max_fps: int = 15):
        self.camera_id = camera_id
        self._interval: float = 1.0 / max(1, max_fps)
        self._last_ts: float = 0.0
        self._latest: bytes | None = None
        self._gen: int = 0
        self._cond = threading.Condition()          # sync consumers (backward-compat)
        self._frame_ready: asyncio.Event = asyncio.Event()   # current pulse event

    def should_broadcast(self) -> bool:
        return (time.time() - self._last_ts) >= self._interval

    def publish(self, frame_bytes: bytes, *, force: bool = False) -> None:
        """Rate-limited publish. Thread-safe — called from camera thread."""
        if not frame_bytes:
            return
        now = time.time()
        if not force and now - self._last_ts < self._interval:
            return
        self._last_ts = now
        # 1. Update shared state + wake sync consumers.
        with self._cond:
            self._latest = frame_bytes
            self._gen += 1
            self._cond.notify_all()
        # 2. Pulse all async MJPEG clients on the event loop — zero copies.
        loop = _main_loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._pulse, frame_bytes)

    # Back-compat alias
    broadcast = publish

    def get_latest(self) -> bytes | None:
        with self._cond:
            return self._latest

    def wait_for_next(self, last_gen: int, timeout: float = 1.0):
        """Sync wait for legacy/non-async consumers."""
        with self._cond:
            if self._gen == last_gen:
                self._cond.wait(timeout=timeout)
            return self._latest, self._gen

    def wake_all(self) -> None:
        """Signal shutdown to all waiting async consumers."""
        with self._cond:
            self._cond.notify_all()
        loop = _main_loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._pulse_shutdown)

    # ── Event-loop-thread methods ──────────────────────────────────────────

    def _pulse(self, frame_bytes: bytes) -> None:
        """Swap in a fresh Event and fire the old one. Runs on event loop thread.
        All coroutines waiting on the old event wake simultaneously; each reads
        ``_latest`` directly — no queues, no per-client copies.
        """
        self._latest = frame_bytes          # update shared reference
        old = self._frame_ready
        self._frame_ready = asyncio.Event() # next clients wait on this new event
        old.set()                           # wake everyone waiting on the old one

    def _pulse_shutdown(self) -> None:
        """Fire the current event on shutdown so generators exit cleanly."""
        self._frame_ready.set()



class CameraThread:
    """Manages a single camera's capture, detection, and streaming."""

    def __init__(self, camera_doc, on_status_change=None):
        self.camera_id = camera_doc["camera_id"]
        self._on_status_change = on_status_change  # Callback for status changes
       
        self.rtsp_url = camera_doc.get("rtsp_url", "")
        self.name = camera_doc.get("name", self.camera_id)
        self.bay_name: str = camera_doc.get("bay_name", "") or ""

        self.roi_zones = self._load_roi_zones(camera_doc)
        self.roi_detection_point = self._normalize_roi_detection_point(
            camera_doc.get("roi_detection_point", Config.ROI_DETECTION_POINT)
        )
        # print(self.roi_zones)
        self.detection_enabled = camera_doc.get("detection_enabled", True)
        self.tamper_detection_enabled = bool(
            camera_doc.get("tamper_detection_enabled", Config.TAMPER_DETECTION_ENABLED)
        )
        self.tamper_manual_points = self._load_tamper_manual_points(camera_doc)
        self.tamper_settings = self._load_tamper_settings(camera_doc)
        self.detection_paused: bool = False  # Temporary pause (e.g. ROI editor open)

        # PLC / Modbus fields
        self.plc_address: str = camera_doc.get("plc_address", "") or ""
        self.hd_alert_address: int | None = self._parse_coil_addr(
            camera_doc.get("hd_alert_address", "")
        )
        self.alarm_alert_address: int | None = self._parse_coil_addr(
            camera_doc.get("alarm_alert_address", "")
        )
        self.camera_disconnection_alert: int | None = self._parse_coil_addr(
            camera_doc.get("camera_disconnection_alert", "")
        )
        self.tamper_alert_address: int | None = self._parse_coil_addr(
            camera_doc.get("tamper_alert_address", "")
        )
        self._plc_hd_active = CameraThread._PLC_HD_UNSET     # forces first write regardless of state
        self._plc_hd_inflight: bool = False                   # True while a write is in-flight on the executor
        self._plc_alarm_active = CameraThread._PLC_ALARM_UNSET
        self._plc_alarm_inflight: bool = False
        self._plc_alarm_generation: int = 0
        self._plc_disc_active = CameraThread._PLC_DISC_UNSET  # forces first disconnect-coil write
        self._plc_disc_generation: int = 0
        self._plc_tamper_active = CameraThread._PLC_TAMPER_UNSET
        self._plc_tamper_inflight: bool = False
        self._plc_tamper_generation: int = 0
        self._last_plc_tamper_hold_time: float = 0.0
        self._plc_disc_write_lock = threading.Lock()
        self._deleted: bool = False

        self._lock = threading.Lock()
        self._frame = None
        self._tamper_frozen_frame = None
        self._tamper_frozen_frame_bytes: bytes | None = None
        self._annotated_frame = None
        self._running = False
        self._run_generation: int = 0
        self._restart_inflight: bool = False
        self._threads: list[threading.Thread] = []  # [capture, detect, plc_result]
        self._cap = None
        self._frame_count = 0
        self._last_detections = []
        self._last_detection_update_time = 0.0
        self._human_count = 0
        self._status = "stopped"
        self._error = None
        self._fps = 0
        self._last_fps_time = time.time()
        self._fps_counter = 0
        self._detection_runs = 0  # detection cycles completed (diagnostic)
        self._annotated_frame_bytes = None  # Pre-encoded JPEG bytes (kept for snapshot / logging)
        self._raw_frame_bytes: bytes | None = None  # Per-frame JPEG cache for streaming — invalidated on every new raw frame or new detection result
        # Per-camera MJPEG broadcaster (shared: one JPEG encode feeds N consumers).
        self.broadcaster = StreamBroadcaster(camera_id=self.camera_id, max_fps=Config.MAX_STREAM_FPS)
        self._roi_states: dict = {}   # roi_id → stability tracking state
        self._roi_counts: dict = {}   # roi_id → current confirmed count per ROI
        self._prev_roi_detections: dict = {}  # roi_id → list of bboxes from last processed frame
        self._last_frame_time: float = 0.0  # epoch of last valid frame — used by watchdog
        self._restart_count: int = 0        # total supervised auto-restarts (diagnostic)
        # Frozen frame detection
        self._last_frame_hash: int | None = None   # hash of previous frame for freeze detection
        self._frozen_frame_count: int = 0          # consecutive identical frames
        self._frozen_frame_started_at: float | None = None
        # ── Per-camera pipeline queues ─────────────────────────────────────────────────
        # maxsize=1: producer evicts stale item and inserts newest — memory stays
        # bounded regardless of throughput imbalance between pipeline stages.
        self._frame_q: _queue.Queue = _queue.Queue(maxsize=1)   # capture → detect
        self._result_q: _queue.Queue = _queue.Queue(maxsize=1)  # detect → plc/log
        # Frame quality tracking — exposed to API so frontend shows loading until stable
        self._frame_quality: str = "initializing"  # "initializing" | "low" | "ok"
        self._frame_good_streak: int = 0           # consecutive frames that passed quality checks
        # Memory management
        self._last_cleanup_time: float = 0.0
        self._cleanup_interval: float = 30.0  # cleanup every 30 seconds
        self._frame_buffer_size: int = 0       # approximate frame memory (diagnostic)
        # Ping / fast-disconnect
        self._ping_thread: threading.Thread | None = None
        self._ping_failed: bool = False        # set by ping thread to request reconnect
        self._ping_recovered: threading.Event = threading.Event()  # set when camera comes back online
        self._ip_address: str = self._extract_ip(self.rtsp_url)
        self._rtsp_port: int = self._extract_port(self.rtsp_url)
        self._tamper = create_tamper_detection_pipeline(
            self.camera_id,
            self.roi_zones,
            self.tamper_manual_points,
            "manual",
            self._tamper_settings(),
            self._handle_camera_tamper,
        )
        self._tamper_check_every_frames = (
            self._tamper.check_every_frames if self._tamper is not None else 0
        )

    @staticmethod
    def _extract_ip(rtsp_url: str) -> str:
        """Pull the host/IP from an rtsp:// URL."""
        try:
            from urllib.parse import urlparse
            return urlparse(rtsp_url).hostname or ""
        except Exception:
            return ""

    @staticmethod
    def _extract_port(rtsp_url: str, default: int = 554) -> int:
        """Pull the port from an rtsp:// URL, defaulting to 554."""
        try:
            from urllib.parse import urlparse
            port = urlparse(rtsp_url).port
            return port if port else default
        except Exception:
            return default

    @property
    def status(self):
        with self._lock:
            return self._status

    @property
    def error(self):
        with self._lock:
            return self._error

    @property
    def human_count(self):
        with self._lock:
            return self._human_count

    def _check_memory_pressure(self) -> bool:
        """Check if process/system is under memory pressure; trigger cleanup when needed.
        Rate-limited to once every _cleanup_interval seconds to avoid per-frame overhead.
        Returns True if memory pressure is detected.
        """
        current_time = time.time()
        if current_time - self._last_cleanup_time < self._cleanup_interval:
            return False
        self._last_cleanup_time = current_time

        process_mem = _get_memory_usage_mb()
        system_mem = _get_system_memory_percent()
        under_pressure = False

        if process_mem > MEMORY_SOFT_LIMIT_MB:
            #print(f"[Camera {self.camera_id}] Memory soft limit reached: {process_mem:.0f}MB")
            under_pressure = True

        if system_mem > SYSTEM_MEMORY_THRESHOLD:
            #print(f"[Camera {self.camera_id}] System memory high: {system_mem:.0f}%")
            under_pressure = True

        if process_mem > MEMORY_HARD_LIMIT_MB:
            #print(f"[Camera {self.camera_id}] CRITICAL: Memory hard limit reached: {process_mem:.0f}MB")
            self._aggressive_cleanup()
            gc.collect()

        return under_pressure

    def _aggressive_cleanup(self):
        """Aggressively free cached memory when under hard pressure."""
        with self._lock:
            self._annotated_frame = None
            self._annotated_frame_bytes = None
            self._raw_frame_bytes = None
            self._last_detections = []
            self._last_detection_update_time = 0.0
            self._roi_states.clear()
        gc.collect()
        #print(f"[Camera {self.camera_id}] Aggressive cleanup completed")

    def _safe_frame_copy(self, frame):
        """Copy a frame, skipping the copy if memory pressure is critical.
        NOTE: Must be called *outside* self._lock to avoid deadlock with _aggressive_cleanup.
        """
        if frame is None:
            return None
        try:
            if self._check_memory_pressure():
                # Soft pressure only — still copy; hard pressure already cleaned up inside
                pass
            return frame.copy()
        except MemoryError:
            #print(f"[Camera {self.camera_id}] MemoryError during frame copy")
            self._aggressive_cleanup()
            return None

    def _reset_tamper_state(self):
        if self._tamper is not None:
            self._tamper.reset()
        with self._lock:
            self._error = None if self._error == "Camera tamper detected" else self._error
            self._tamper_frozen_frame = None
            self._tamper_frozen_frame_bytes = None
            self._annotated_frame = None
            self._annotated_frame_bytes = None
            self._raw_frame_bytes = None
        self._write_plc_tamper_signal(False)

    def _freeze_tamper_frame(self, frame) -> None:
        if frame is None:
            return
        try:
            frozen = frame.copy()
        except Exception:
            return
        frozen = self._draw_tamper_overlay_on_frame(frozen, detected=True)
        frozen_bytes = jpeg_encode(frozen, quality=70)
        with self._lock:
            self._tamper_frozen_frame = frozen
            self._tamper_frozen_frame_bytes = frozen_bytes
            self._annotated_frame = None
            self._annotated_frame_bytes = None
            self._raw_frame_bytes = None
        if frozen_bytes:
            self.broadcaster.broadcast(frozen_bytes, force=True)

    def _check_camera_tamper(self, frame, frame_id: int) -> bool:
        tamper_detected = False
        should_reassert = False
        with self._lock:
            if self._is_tamper_detected():
                tamper_detected = True
                now = time.time()
                should_reassert = now - self._last_plc_tamper_hold_time >= 1.0
        if should_reassert:
            self._write_plc_tamper_signal(True, force=True)
        if tamper_detected:
            return True
        if self._tamper is None or not self.tamper_detection_enabled:
            return False
        if self._tamper.process_frame(frame, frame_id):
            self._freeze_tamper_frame(frame)
            return True
        return False

    def _is_tamper_detected(self) -> bool:
        return bool(self.tamper_detection_enabled and self._tamper and self._tamper.detected)

    def _tamper_settings(self) -> TamperSettings:
        return TamperSettings(**self.tamper_settings)

    def _handle_camera_tamper(self, reason: str) -> None:
        frozen_source = None
        with self._lock:
            self._error = "Camera tamper detected"
            self._frame_quality = "ok"
            if self._tamper_frozen_frame is None and self._frame is not None:
                frozen_source = self._frame
            self._annotated_frame = None
            self._annotated_frame_bytes = None
            self._raw_frame_bytes = None
            self._last_detections = []
            self._last_detection_update_time = 0.0
            self._human_count = 0
            self._roi_counts = {}
            self._roi_states.clear()
            self._prev_roi_detections.clear()
        if frozen_source is not None:
            self._freeze_tamper_frame(frozen_source)
        self._write_plc_hd_signal(False)
        self._write_plc_alarm_signal(False)
        self._write_plc_tamper_signal(True, force=True)
        print(f"[Camera {self.camera_id}] Tamper detected: {reason}")

    def start(self):
        with self._lock:
            if self._running:
                return
            self._run_generation += 1
            generation = self._run_generation
            self._running = True
            self._status = "starting"
        self._reset_tamper_state()
        # Drain stale data left from any previous run cycle.
        for q in (self._frame_q, self._result_q):
            while not q.empty():
                try:
                    q.get_nowait()
                except _queue.Empty:
                    break
        # Three dedicated threads — one per pipeline stage.
        # Detect and PLC threads start first so they are ready when the first frame arrives.
        t_cap = threading.Thread(
            target=self._capture_thread, args=(generation,), daemon=True, name=f"cap-{self.camera_id}"
        )
        t_det = threading.Thread(
            target=self._detect_thread, args=(generation,), daemon=True, name=f"det-{self.camera_id}"
        )
        t_plc = threading.Thread(
            target=self._plc_result_thread, args=(generation,), daemon=True, name=f"plc-{self.camera_id}"
        )
        self._threads = [t_cap, t_det, t_plc]
        t_det.start()
        t_plc.start()
        t_cap.start()
        # Start ping watchdog thread
        self._ping_failed = False
        self._ping_recovered.clear()
        self._ip_address = self._extract_ip(self.rtsp_url)
        self._rtsp_port = self._extract_port(self.rtsp_url)
        if self._ip_address:
            self._ping_thread = threading.Thread(
                target=self._ping_watchdog, args=(generation,), daemon=True,
                name=f"ping-{self.camera_id}"
            )
            self._ping_thread.start()
        # Immediately assert safe defaults on PLC with zero latency.
        # HD coil:         False (active=False) → writes TRUE (HIGH) — no human yet.
        # Disconnect coil: True  (is_disconnected=True) → writes LOW/0 — camera not yet connected.
        # The capture thread will overwrite the disconnect coil once the stream opens.
        self._write_plc_hd_signal(False)
        self._write_plc_alarm_signal(False)
        self._write_plc_disconnect_signal(True)
        self._write_plc_tamper_signal(False)

    def stop(self, *, deleted: bool = False):
        with self._lock:
            if deleted:
                # RTSP open/read calls can remain blocked after stop begins. Mark
                # deletion first so those old threads cannot issue late PLC writes.
                self._deleted = True
            self._run_generation += 1
            self._running = False
        # Wake any HTTP clients waiting on the broadcaster condition so the
        # MJPEG generator can exit promptly instead of hanging on stop().
        try:
            self.broadcaster.wake_all()
        except Exception:
            pass
        # Unblock threads blocked on queue.get() by sending poison-pill None values.
        for _ in range(3):
            for q in (self._frame_q, self._result_q):
                try:
                    q.put_nowait(None)
                except _queue.Full:
                    pass
        for t in self._threads:
            t.join(timeout=5)
        self._threads = []
        # Ping thread exits because _running is False — just let it die
        if self._ping_thread and self._ping_thread.is_alive():
            self._ping_thread.join(timeout=3)
        self._ping_thread = None
        self._release_capture()
        # Clear HD HIGH. Restart/shutdown keeps disconnect LOW; permanent deletion
        # releases the disconnect coil HIGH because the camera is no longer monitored.
        with self._lock:
            _stop_plc_addr  = self.plc_address
            _stop_hd_coil   = self.hd_alert_address
            _stop_alarm_coil = self.alarm_alert_address
            _stop_disc_coil = self.camera_disconnection_alert
            _stop_tamper_coil = self.tamper_alert_address
            self._plc_disc_generation += 1
            self._plc_tamper_generation += 1
            self._plc_alarm_generation += 1
        empty_values = {}
        if _stop_hd_coil is not None:
            empty_values[_stop_hd_coil] = True
        if _stop_alarm_coil is not None:
            empty_values[_stop_alarm_coil] = True
        if _stop_disc_coil is not None:
            empty_values[_stop_disc_coil] = deleted
        if _stop_tamper_coil is not None:
            empty_values[_stop_tamper_coil] = True
        # Serialize with any in-flight disconnect write. Shared coils are
        # recomputed; a deleted camera releases its final coil to HIGH.
        with self._plc_disc_write_lock:
            plc_manager.unregister_camera(
                self.camera_id, _stop_plc_addr or "",
                _stop_hd_coil, _stop_disc_coil, _stop_tamper_coil, _stop_alarm_coil,
                empty_coil_values=empty_values,
            )
        with self._lock:
            self._status = "stopped"
            self._frame = None
            self._annotated_frame = None
            self._annotated_frame_bytes = None
            self._raw_frame_bytes = None
            self._last_detections = []
            self._last_detection_update_time = 0.0
            self._human_count = 0
            self._roi_counts = {}
            self._roi_states = {}
            self._prev_roi_detections = {}
            self._plc_hd_active   = CameraThread._PLC_HD_UNSET
            self._plc_hd_inflight = False
            self._plc_alarm_active = CameraThread._PLC_ALARM_UNSET
            self._plc_alarm_inflight = False
            self._plc_disc_active = CameraThread._PLC_DISC_UNSET  # force re-write on next start
            self._plc_tamper_active = CameraThread._PLC_TAMPER_UNSET
            self._plc_tamper_inflight = False
            self._frame_quality   = "initializing"
        gc.collect()

    def reset_detection_state(self):
        """Clear in-memory detection-state tracking so the next detection is treated
        as a fresh first-seen event and gets logged to the database.
        Safe to call from any thread — takes the lock internally.
        """
        with self._lock:
            self._roi_states.clear()
            self._prev_roi_detections.clear()

    def _mark_stream_unhealthy(self, reason: str, *, disconnect_alert: bool = True) -> None:
        """Drop stale live-frame state so clients stop seeing the last good frame."""
        with self._lock:
            self._status = "error"
            self._error = reason
            self._frame_quality = "initializing"
            self._frame_good_streak = 0
            self._frame = None
            self._annotated_frame = None
            self._annotated_frame_bytes = None
            self._raw_frame_bytes = None
            self._last_detections = []
            self._last_detection_update_time = 0.0
            self._human_count = 0
            self._roi_counts = {}
            self._last_frame_hash = None
            self._frozen_frame_count = 0
            self._frozen_frame_started_at = None
        self.broadcaster.broadcast(_RECONNECTING_FRAME_BYTES, force=True)
        self._write_plc_hd_signal(False)
        self._write_plc_alarm_signal(False)
        if disconnect_alert:
            self._write_plc_disconnect_signal(True)

    def restart(self) -> bool:
        """Non-blocking restart — spawns a daemon thread and returns immediately.
        The camera captures/detection continue until the new stream is ready.
        Callers see frame_quality = "initializing" during the transition period.
        """
        with self._lock:
            if self._is_tamper_detected():
                print(f"[Camera {self.camera_id}] Restart blocked until tamper points are replotted")
                return False
            if self._deleted:
                return False
            if self._restart_inflight:
                print(f"[Camera {self.camera_id}] Restart already in progress - ignoring duplicate request")
                return True
            self._restart_inflight = True
            self._run_generation += 1
            self._running = False
        self._mark_stream_unhealthy("Camera restarting")
        t = threading.Thread(
            target=self._do_restart, daemon=True, name=f"restart-{self.camera_id}"
        )
        t.start()
        return True

    def capture_tamper_replot_reference_frame(self, timeout: float = 20.0):
        """Return the next live frame after this call without restarting the stream."""
        start_time = time.time()
        deadline = start_time + max(1.0, timeout)
        while time.time() < deadline:
            with self._lock:
                frame = self._frame
                frame_time = self._last_frame_time
                status = self._status
            if frame is not None and frame_time >= start_time and status == "running":
                try:
                    return frame.copy()
                except Exception:
                    return None
            time.sleep(0.05)
        return None

    def _do_restart(self):
        """Blocking restart implementation — runs on its own daemon thread."""
        try:
            self.stop()
            time.sleep(0.5)
            self.start()
        finally:
            with self._lock:
                self._restart_inflight = False

    def _ping_watchdog(self, generation: int):
        """Continuously pings the camera IP. On consecutive failures triggers an
        immediate reconnect rather than waiting for the RTSP read-loop to time out.
        Runs as a daemon thread; exits when self._running is False.
        """
        PING_INTERVAL = max(0.2, _PING_INTERVAL_SECONDS)
        PING_FAST_INTERVAL = max(0.2, _PING_RETRY_INTERVAL_SECONDS)
        PING_TIMEOUT = max(0.2, _PING_TIMEOUT_SECONDS)
        FAIL_THRESHOLD = _PING_FAIL_THRESHOLD
        RECOVERY_THRESHOLD = _PING_RECOVERY_THRESHOLD

        print(
            f"[Ping {self.camera_id}] Watchdog started for "
            f"{self._ip_address}:{self._rtsp_port} "
            f"(interval={PING_INTERVAL}s, retry={PING_FAST_INTERVAL}s, "
            f"timeout={PING_TIMEOUT}s, fail_threshold={FAIL_THRESHOLD}, "
            f"recovery_threshold={RECOVERY_THRESHOLD})"
        )
        consecutive_fails = 0
        consecutive_successes = 0
        disconnect_reported = False
        time.sleep((sum(ord(ch) for ch in self.camera_id) % 1000) / 1000.0)
        while self._is_generation_current(generation):
            ip = self._ip_address
            if not ip:
                time.sleep(PING_INTERVAL)
                continue

            reachable = _ping_host(ip, timeout=PING_TIMEOUT, port=self._rtsp_port)

            if reachable:
                consecutive_successes += 1
                if consecutive_fails > 0 and not disconnect_reported:
                    print(
                        f"[Ping {self.camera_id}] {ip} transient miss recovered "
                        f"after {consecutive_fails} failure(s)"
                    )
                if disconnect_reported and consecutive_successes >= RECOVERY_THRESHOLD:
                    print(f"[Ping {self.camera_id}] {ip} reachable again after {consecutive_fails} failure(s)")
                    # Signal the capture thread to interrupt its backoff and reconnect
                    # immediately. We do NOT call self.restart() here because that would
                    # stop() the camera (sets _running=False, joins this very ping thread
                    # with a 3-s timeout) then start() (new ping thread) — leaving this
                    # old thread running with _running=True again → duplicate ping threads.
                    self._ping_recovered.set()
                    # Notify listeners (e.g. frontend via socket.io)
                    if self._on_status_change:
                        try:
                            self._on_status_change(self.camera_id, 'reachable_again')
                        except Exception as e:
                            print(f"[Ping {self.camera_id}] Error in status change callback: {e}")
                    disconnect_reported = False
                    self._ping_failed = False
                elif not disconnect_reported:
                    self._ping_failed = False
                if consecutive_successes >= RECOVERY_THRESHOLD:
                    consecutive_fails = 0
                    consecutive_successes = 0
                time.sleep(PING_INTERVAL)
            else:
                consecutive_fails += 1
                consecutive_successes = 0
                # Log on first failure, at the threshold, and every 10 after
                # the threshold so the console stays readable without losing
                # visibility into a prolonged outage.
                if (
                    consecutive_fails == 1
                    or consecutive_fails == FAIL_THRESHOLD
                    or (consecutive_fails > FAIL_THRESHOLD and (consecutive_fails - FAIL_THRESHOLD) % 10 == 0)
                ):
                    print(f"[Ping {self.camera_id}] {ip} unreachable (fail #{consecutive_fails}/{FAIL_THRESHOLD})")
                if consecutive_fails >= FAIL_THRESHOLD:
                    if not disconnect_reported:
                        print(f"[Ping {self.camera_id}] Triggering reconnect and PLC disconnect alert")
                        self._ping_failed = True
                        disconnect_reported = True
                        with self._lock:
                            self._status = "error"
                            self._error = f"Ping failed: {ip} unreachable"
                            self._frame_quality = "low"
                            self._frame = None
                            self._annotated_frame = None
                            self._annotated_frame_bytes = None
                            self._raw_frame_bytes = None
                        self._write_plc_disconnect_signal(True)
                    time.sleep(PING_FAST_INTERVAL)
                else:
                    time.sleep(PING_FAST_INTERVAL)

    def update_config(self, camera_doc):
        with self._lock:
            new_url = camera_doc.get("rtsp_url", "")
            url_changed = new_url != self.rtsp_url
            self.rtsp_url = new_url
            self.name = camera_doc.get("name", self.camera_id)
            self.bay_name = camera_doc.get("bay_name", "") or ""
            self.roi_zones = self._load_roi_zones(camera_doc)
            self.roi_detection_point = self._normalize_roi_detection_point(
                camera_doc.get("roi_detection_point", self.roi_detection_point)
            )
            self.detection_enabled = camera_doc.get("detection_enabled", True)
            self.tamper_detection_enabled = bool(
                camera_doc.get("tamper_detection_enabled", self.tamper_detection_enabled)
            )
            self.tamper_manual_points = self._load_tamper_manual_points(camera_doc)
            self.tamper_settings = self._load_tamper_settings(camera_doc)

            # Capture old addresses before overwriting so we can release them if removed/changed
            old_plc_addr = self.plc_address
            old_disc_coil = self.camera_disconnection_alert
            old_hd_coil = self.hd_alert_address
            old_alarm_coil = self.alarm_alert_address
            old_tamper_coil = self.tamper_alert_address

            self.plc_address = camera_doc.get("plc_address", "") or ""
            self.hd_alert_address = self._parse_coil_addr(
                camera_doc.get("hd_alert_address", "")
            )
            self.alarm_alert_address = self._parse_coil_addr(
                camera_doc.get("alarm_alert_address", "")
            )
            self.camera_disconnection_alert = self._parse_coil_addr(
                camera_doc.get("camera_disconnection_alert", "")
            )
            self.tamper_alert_address = self._parse_coil_addr(
                camera_doc.get("tamper_alert_address", "")
            )
            current_status = self._status

        # If the disconnect coil was removed or changed to a different address,
        # write 0 to the OLD coil so it doesn't stay latched at 1.
        if old_disc_coil is not None and old_disc_coil != self.camera_disconnection_alert:
            if old_plc_addr:
                plc_manager.write_coil(old_plc_addr, old_disc_coil, False)
                print(f"[PLC] Camera {self.camera_id} releasing old disconnect coil {old_disc_coil} → LOW/0")

        # If the HD coil was removed or changed, write 0 (clear) to the old coil.
        if old_hd_coil is not None and old_hd_coil != self.hd_alert_address:
            if old_plc_addr:
                plc_manager.write_coil(old_plc_addr, old_hd_coil, True)  # NC: True = no alert
                print(f"[PLC] Camera {self.camera_id} releasing old HD coil {old_hd_coil} → HIGH/1 (clear)")

        if old_alarm_coil is not None and old_alarm_coil != self.alarm_alert_address:
            if old_plc_addr:
                plc_manager.write_coil(old_plc_addr, old_alarm_coil, True)
                print(f"[PLC] Camera {self.camera_id} releasing old alarm coil {old_alarm_coil} -> HIGH/1 (clear)")

        if old_tamper_coil is not None and old_tamper_coil != self.tamper_alert_address:
            if old_plc_addr:
                plc_manager.write_coil(old_plc_addr, old_tamper_coil, True)
                print(f"[PLC] Camera {self.camera_id} releasing old tamper coil {old_tamper_coil} -> HIGH/1 (clear)")

        # If a NEW HD coil was assigned (or the address changed), write safe initial
        # state (no alert = NC HIGH = 1) to the new coil immediately.
        new_plc_addr = self.plc_address
        if self.hd_alert_address is not None and self.hd_alert_address != old_hd_coil:
            if new_plc_addr:
                plc_manager.write_coil(new_plc_addr, self.hd_alert_address, True)  # NC: True = no alert
                print(f"[PLC] Camera {self.camera_id} initialising new HD coil {self.hd_alert_address} → HIGH/1 (no alert)")

        if self.alarm_alert_address is not None and self.alarm_alert_address != old_alarm_coil:
            if new_plc_addr:
                plc_manager.write_coil(new_plc_addr, self.alarm_alert_address, True)
                print(f"[PLC] Camera {self.camera_id} initialising new alarm coil {self.alarm_alert_address} -> HIGH/1 (clear)")

        if self.tamper_alert_address is not None and self.tamper_alert_address != old_tamper_coil:
            if new_plc_addr:
                plc_manager.write_coil(new_plc_addr, self.tamper_alert_address, True)
                print(f"[PLC] Camera {self.camera_id} initialising new tamper coil {self.tamper_alert_address} -> HIGH/1 (clear)")

        # Immediately assert the disconnect coil to reflect current state.
        # If camera is running (stream open) → 1 (connected); otherwise → 0.
        self._write_plc_alarm_signal(False)
        self._write_plc_disconnect_signal(current_status != "running")
        self._write_plc_tamper_signal(self._is_tamper_detected())
        if self._tamper is not None:
            self._tamper.update_manual_points(self.tamper_manual_points)
            self._tamper.update_settings(self._tamper_settings())
            self._tamper_check_every_frames = self._tamper.check_every_frames
            if not self.tamper_detection_enabled:
                self._tamper.reset()
                self._write_plc_tamper_signal(False)
        if url_changed and self._running:
            self.restart()

    def set_roi_zones(self, zones):
        """Set multiple ROI zones. Clears tracking state and stale detection cache for removed zones
        so the live feed stops showing boxes for deleted zones immediately."""
        with self._lock:
            old_ids = {z["roi_id"] for z in self.roi_zones}
            self.roi_zones = list(zones)
            valid_ids = {z["roi_id"] for z in zones}
            removed_ids = old_ids - valid_ids
            self.detection_paused = False

            for rid in list(self._roi_states.keys()):
                if rid not in valid_ids:
                    del self._roi_states[rid]
                    self._roi_counts.pop(rid, None)
                    self._prev_roi_detections.pop(rid, None)

            for rid in valid_ids:
                self._roi_counts[rid] = 0
            self._roi_states.clear()
            self._prev_roi_detections.clear()

            # When zones are removed, immediately filter cached detections so the
            # MJPEG stream stops rendering stale boxes in the deleted zone area.
            if removed_ids:
                remaining = list(zones)
                if remaining:
                    _fh = self._frame.shape[0] if self._frame is not None else 0
                    _fw = self._frame.shape[1] if self._frame is not None else 0
                    self._last_detections = [
                        d for d in self._last_detections
                        if any(self._is_in_roi(d, z.get("polygon", []), _fh, _fw) for z in remaining)
                    ]
                else:
                    self._last_detections = []
                    self._last_detection_update_time = 0.0
                    self._human_count = 0
                    self._roi_counts = {}
            else:
                self._last_detections = []
                self._last_detection_update_time = 0.0
                self._human_count = 0

            # Invalidate encoded-frame caches so next stream fetch re-renders.
            self._annotated_frame = None
            self._annotated_frame_bytes = None
            self._raw_frame_bytes = None

        # If all zones removed, turn PLC HD signal OFF immediately
        if not zones:
            self._write_plc_hd_signal(False)
            self._write_plc_alarm_signal(False)

    def set_roi(self, polygon):
        """Backward-compatible single-ROI setter."""
        with self._lock:
            self.detection_paused = False
            self._roi_states.clear()
            self._prev_roi_detections.clear()
            self._roi_counts = {}
            self._last_detections = []
            self._last_detection_update_time = 0.0
            self._human_count = 0
            self._annotated_frame = None
            self._annotated_frame_bytes = None
            self._raw_frame_bytes = None
            if polygon and len(polygon) >= 3:
                self.roi_zones = [{
                    "roi_id": "roi_1",
                    "name": f"{self.name}_ROI_1",
                    "polygon": polygon,
                    "threshold": 1,
                }]
            else:
                self.roi_zones = []

    def set_detection(self, enabled):
        with self._lock:
            was_enabled = self.detection_enabled
            self.detection_enabled = enabled
        if not enabled and was_enabled:
            # Turn off PLC human-detection signal when detection is disabled
            self._write_plc_hd_signal(False)
            self._write_plc_alarm_signal(False)

    def set_tamper_config(self, enabled=None, manual_points=None, settings=None):
        with self._lock:
            if enabled is not None:
                self.tamper_detection_enabled = bool(enabled)
            if manual_points is not None:
                self.tamper_manual_points = manual_points if isinstance(manual_points, dict) else {}
            if settings is not None:
                self.tamper_settings = self._normalize_tamper_settings(settings)
            points_snap = dict(self.tamper_manual_points)
            settings_snap = dict(self.tamper_settings)
        if self._tamper is not None:
            self._tamper.update_manual_points(points_snap)
            self._tamper.update_settings(TamperSettings(**settings_snap))
            self._tamper_check_every_frames = self._tamper.check_every_frames
            if enabled is False or manual_points is not None:
                self._tamper.reset()
                with self._lock:
                    if self._error == "Camera tamper detected":
                        self._error = None
                    self._tamper_frozen_frame = None
                    self._tamper_frozen_frame_bytes = None
                    self._annotated_frame = None
                    self._annotated_frame_bytes = None
                    self._raw_frame_bytes = None
                    self._plc_hd_active = CameraThread._PLC_HD_UNSET
                    self._plc_alarm_active = CameraThread._PLC_ALARM_UNSET
                    self._plc_disc_active = CameraThread._PLC_DISC_UNSET
                    self._plc_tamper_active = CameraThread._PLC_TAMPER_UNSET
                self._write_plc_tamper_signal(False)

    def set_tamper_manual_points(self, points_document, settings=None):
        self.set_tamper_config(manual_points=points_document, settings=settings)

    def get_frame(self):
       
        with self._lock:
            tamper_frozen = self._tamper_frozen_frame
            annotated = self._annotated_frame
            raw = self._frame
            roi_zones = list(self.roi_zones)
            roi_counts = dict(self._roi_counts)

        if tamper_frozen is not None:
            return tamper_frozen.copy()
        if annotated is not None:
            return annotated.copy()
        elif raw is not None:
            try:
                frame = raw.copy()
            except Exception:
                return None
            if roi_zones:
                frame = self._draw_roi_zones_on_frame(frame, roi_zones, roi_counts)
            frame = self._draw_tamper_overlay_on_frame(frame)
            return frame
        return None





#old file
    # def get_frame_bytes(self):

    #     with self._lock:
    #         cached = self._raw_frame_bytes
    #         raw = self._frame
    #         last_dets = list(self._last_detections)
    #         last_ppe = list(self._last_ppe_detections)
    #         roi_zones = list(self.roi_zones)
    #         roi_counts = dict(self._roi_counts)

    #     # Fast path: return cached bytes for this raw frame
    #     if cached is not None:
    #         return cached

    #     if raw is None:
    #         return None

    #     # Render: draw last-known detections + PPE + ROI zones on the current raw frame,
    #     # then encode once.  Drawing bboxes is O(n_dets) and very fast (~1 ms).
    #     try:
    #         frame = raw.copy()
    #     except Exception:
    #         return None

    #     for det in last_dets:
    #         x1, y1, x2, y2 = det["x1"], det["y1"], det["x2"], det["y2"]
    #         cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 3)
    #         label = "Person"
    #         (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
    #         cv2.rectangle(frame, (x1, y1 - th - 10), (x1 + tw + 10, y1), (0, 255, 0), -1)
    #         cv2.putText(frame, label, (x1 + 5, y1 - 5),
    #                     cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2)

    #     if last_ppe:
    #         frame = self._annotate_ppe_on_frame(frame, last_ppe)

    #     if roi_zones:
    #         frame = self._draw_roi_zones_on_frame(frame, roi_zones, roi_counts)

    #     try:
    #         _, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
    #         result = jpeg.tobytes()
    #     except Exception as e:
    #         #print(f"[Camera {self.camera_id}] JPEG encode error in get_frame_bytes: {e}")
    #         return None
    #     finally:
    #         del frame

    #     # Store in cache only if neither a new raw frame nor new detections arrived
    #     # while we were encoding (race-free: both invalidate _raw_frame_bytes under lock)
    #     with self._lock:
    #         if self._raw_frame_bytes is None:
    #             self._raw_frame_bytes = result
    #     return result


    def get_frame_bytes(self):
        with self._lock:
            tamper_frozen_bytes = self._tamper_frozen_frame_bytes
            annotated_bytes = self._annotated_frame_bytes
            cached = self._raw_frame_bytes
            raw = self._frame
            roi_zones = list(self.roi_zones)
            roi_counts = dict(self._roi_counts)

        if tamper_frozen_bytes is not None:
            return tamper_frozen_bytes
        if annotated_bytes is not None:
            return annotated_bytes

        # Fast path: return cached bytes for this raw frame
        if cached is not None:
            return cached

        if raw is None:
            return None

        try:
            frame = raw.copy()
        except Exception:
            return None

        # Draw ROI zones
        if roi_zones:
            frame = self._draw_roi_zones_on_frame(frame, roi_zones, roi_counts)
        frame = self._draw_tamper_overlay_on_frame(frame)

        try:
            result = jpeg_encode(frame, quality=70)
            if result is None:
                return None
        finally:
            del frame

        with self._lock:
            if self._raw_frame_bytes is None:
                self._raw_frame_bytes = result

        return result

    def get_raw_frame(self):
        with self._lock:
            return self._frame.copy() if self._frame is not None else None

    def get_info(self):
        with self._lock:
            plc_addr = self.plc_address
            hd_coil = self.hd_alert_address
            disc_coil = self.camera_disconnection_alert
            tamper_coil = self.tamper_alert_address
            alarm_coil = self.alarm_alert_address
            # Sentinel (_PLC_HD_UNSET) means "not yet written" — treat as False for JSON
            hd_active = self._plc_hd_active
            if hd_active is CameraThread._PLC_HD_UNSET:
                hd_active = False
            disc_active = self._plc_disc_active
            if disc_active is CameraThread._PLC_DISC_UNSET:
                disc_active = False
            alarm_active = self._plc_alarm_active
            if alarm_active is CameraThread._PLC_ALARM_UNSET:
                alarm_active = False
            tamper_active = self._plc_tamper_active
            if tamper_active is CameraThread._PLC_TAMPER_UNSET:
                tamper_active = False
            info = {
                "camera_id": self.camera_id,
                "name": self.name,
                "status": self._status,
                "error": self._error,
                "detection_enabled": self.detection_enabled,
                "tamper_detection_enabled": self.tamper_detection_enabled,
                "tamper_manual_points": points_for_frontend(self.tamper_manual_points),
                "tamper_settings": dict(self.tamper_settings),
                "tamper_status": self._tamper.status if self._tamper is not None else {},
                "human_count": self._human_count,
                "roi_zones": list(self.roi_zones),
                "roi_detection_point": self.roi_detection_point,
                "roi_counts": dict(self._roi_counts),
                "fps": round(self._fps, 1),
                "restart_count": self._restart_count,
                "frame_quality": self._frame_quality,  # "initializing" | "low" | "ok"
                "tamper_detected": self._is_tamper_detected(),
                "plc_hd_active": hd_active,
                "plc_alarm_active": alarm_active,
                "plc_disc_active": disc_active,
                "plc_tamper_active": tamper_active,
                "plc_hd_coil": hd_coil,
                "plc_alarm_coil": alarm_coil,
                "plc_disc_coil": disc_coil,
                "plc_tamper_coil": tamper_coil,
            }
        # plc_manager.is_connected() acquires conn._lock which may be held for up to
        # 0.5 s (TCP connect timeout) when the PLC is unreachable.  Call it OUTSIDE
        # self._lock to avoid stalling anyone else waiting on the camera lock.
        info["plc_connected"] = plc_manager.is_connected(plc_addr) if plc_addr else False
        return info

    @staticmethod
    def _parse_coil_addr(value) -> "int | None":
        """Parse a coil/register address string to int, or None if empty/invalid."""
        if value is None:
            return None
        try:
            addr = int(str(value).strip())
            return addr if addr >= 0 else None
        except (ValueError, TypeError):
            return None

    # Sentinels so we can detect "never written yet" vs "written OFF/ON"
    _PLC_HD_UNSET   = object()
    _PLC_ALARM_UNSET = object()
    _PLC_DISC_UNSET = object()
    _PLC_TAMPER_UNSET = object()

    def _is_generation_current(self, generation: int) -> bool:
        with self._lock:
            return self._running and generation == self._run_generation

    def _write_plc_hd_signal(self, active: bool):
        """Write the human-detection coil asynchronously.

        Single-slot queuing: if a write is already in-flight, update the
        desired state so the in-flight worker sends the latest value when
        it finishes — no queue build-up, no lag.
        """
        with self._lock:
            if self._deleted or (active and self._is_tamper_detected()):
                return
            plc_addr = self.plc_address
            coil = self.hd_alert_address
            if not plc_addr or coil is None:
                return
            # _plc_hd_active starts as _PLC_HD_UNSET so the first call always writes
            if active == self._plc_hd_active and not self._plc_hd_inflight:
                return  # No state change and nothing pending — skip
            # Always record the desired state immediately
            self._plc_hd_active = active
            if self._plc_hd_inflight:
                # A worker is already running; it will re-check _plc_hd_active
                # when it finishes and send a follow-up write if needed.
                return
            self._plc_hd_inflight = True

        camera_id = self.camera_id
        signal_id = f"{camera_id}:hd"

        def _do_write():
            try:
                while True:
                    with self._plc_disc_write_lock:
                        with self._lock:
                            if self._deleted:
                                return
                            target = self._plc_hd_active
                            if target and self._is_tamper_detected():
                                return

                        value = False if target else True  # NC: True=HIGH=clear, False=LOW=alert
                        success = plc_manager.write_coil_for_camera(
                            signal_id, plc_addr, coil, value
                        )
                    if success:
                        print(f"[PLC] Camera {camera_id} HD coil {coil} → {'ON' if target else 'OFF'}")

                    with self._lock:
                        if self._plc_hd_active == target:
                            # State unchanged while we were writing — done
                            if not success:
                                # Revert so next detection retries (use bool to avoid sentinel issues)
                                self._plc_hd_active = CameraThread._PLC_HD_UNSET
                            return
                        # State changed during write — loop with new value
            finally:
                # Always release the inflight flag, even on exception
                with self._lock:
                    self._plc_hd_inflight = False

        try:
            _plc_executor.submit(_do_write)
        except RuntimeError:
            with self._lock:
                self._plc_hd_inflight = False

    def _write_plc_alarm_signal(self, active: bool):
        """Write the general alarm coil asynchronously using shared-coil aggregation."""
        with self._lock:
            if self._deleted or (active and self._is_tamper_detected()):
                return
            plc_addr = self.plc_address
            coil = self.alarm_alert_address
            if not plc_addr or coil is None:
                return
            if active == self._plc_alarm_active and not self._plc_alarm_inflight:
                return
            self._plc_alarm_active = active
            if self._plc_alarm_inflight:
                return
            generation = self._plc_alarm_generation
            self._plc_alarm_inflight = True

        camera_id = self.camera_id
        signal_id = f"{camera_id}:alarm"

        def _do_write():
            try:
                while True:
                    with self._plc_disc_write_lock:
                        with self._lock:
                            if self._deleted or generation != self._plc_alarm_generation:
                                return
                            target = self._plc_alarm_active
                            if target and self._is_tamper_detected():
                                return

                        value = False if target else True
                        success = plc_manager.write_coil_for_camera(
                            signal_id, plc_addr, coil, value
                        )
                    if success:
                        print(f"[PLC] Camera {camera_id} alarm coil {coil} -> {'LOW/0 (alarm)' if target else 'HIGH/1 (clear)'}")

                    with self._lock:
                        if self._plc_alarm_active == target:
                            if not success:
                                self._plc_alarm_active = CameraThread._PLC_ALARM_UNSET
                            return
            finally:
                with self._lock:
                    self._plc_alarm_inflight = False

        try:
            _plc_executor.submit(_do_write)
        except RuntimeError:
            with self._lock:
                self._plc_alarm_inflight = False

    def _write_plc_disconnect_signal(self, is_disconnected: bool):
        """Write the camera-disconnection-alert coil asynchronously.

        Tracks the last successfully written state in ``_plc_disc_active``.
        On failure the sentinel ``_PLC_DISC_UNSET`` is stored so the capture-thread
        retry loop re-submits the write on the next 100-frame heartbeat.
        """
        with self._lock:
            if self._deleted or (is_disconnected and self._is_tamper_detected()):
                return
            plc_addr = self.plc_address
            coil = self.camera_disconnection_alert
            self._plc_disc_generation += 1
            generation = self._plc_disc_generation
        if not plc_addr or coil is None:
            return
        # NC logic: HIGH (1) = connected/normal, LOW (0) = disconnected/alert
        value = not is_disconnected
        camera_id = self.camera_id
        signal_id = f"{camera_id}:disconnect"

        def _do_write():
            # A stale reconnect HIGH must never overtake a newer disconnect LOW.
            with self._plc_disc_write_lock:
                with self._lock:
                    if self._deleted or generation != self._plc_disc_generation:
                        return
                    if self._plc_disc_active and self._is_tamper_detected():
                        return
                success = plc_manager.write_coil_for_camera(
                    signal_id, plc_addr, coil, value
                )
            if success:
                with self._lock:
                    if generation == self._plc_disc_generation:
                        self._plc_disc_active = is_disconnected
                print(f"[PLC] Camera {camera_id} disconnect coil {coil} → {'HIGH/1 (connected)' if value else 'LOW/0 (disconnected)'}")
            else:
                # Write failed — reset to UNSET so the capture-loop retries
                with self._lock:
                    if generation == self._plc_disc_generation:
                        self._plc_disc_active = CameraThread._PLC_DISC_UNSET

        try:
            _plc_executor.submit(_do_write)
        except RuntimeError:
            # Executor shut down — mark as unset so it's retried if camera continues
            with self._lock:
                if generation == self._plc_disc_generation:
                    self._plc_disc_active = CameraThread._PLC_DISC_UNSET

    def _write_plc_tamper_signal(self, active: bool, force: bool = False):
        """Write the tamper-alert coil asynchronously using the shared-coil aggregator."""
        with self._lock:
            if self._deleted:
                return
            plc_addr = self.plc_address
            coil = self.tamper_alert_address
            if not plc_addr or coil is None:
                return
            if not force and active == self._plc_tamper_active and not self._plc_tamper_inflight:
                return
            self._plc_tamper_active = active
            if active:
                self._last_plc_tamper_hold_time = time.time()
            if self._plc_tamper_inflight:
                return
            generation = self._plc_tamper_generation
            self._plc_tamper_inflight = True

        camera_id = self.camera_id
        signal_id = f"{camera_id}:tamper"

        def _do_write():
            try:
                while True:
                    with self._plc_disc_write_lock:
                        with self._lock:
                            if self._deleted or generation != self._plc_tamper_generation:
                                return
                            target = self._plc_tamper_active

                        value = False if target else True  # NC: True=HIGH=clear, False=LOW=alert
                        success = plc_manager.write_coil_for_camera(
                            signal_id, plc_addr, coil, value
                        )
                    if success:
                        print(f"[PLC] Camera {camera_id} tamper coil {coil} -> {'LOW/0 (tamper)' if target else 'HIGH/1 (clear)'}")

                    with self._lock:
                        if self._plc_tamper_active == target:
                            if not success:
                                self._plc_tamper_active = CameraThread._PLC_TAMPER_UNSET
                                if target:
                                    self._last_plc_tamper_hold_time = 0.0
                            return
            finally:
                with self._lock:
                    self._plc_tamper_inflight = False

        try:
            _plc_executor.submit(_do_write)
        except RuntimeError:
            with self._lock:
                self._plc_tamper_inflight = False

    @staticmethod
    def _load_roi_zones(camera_doc):
        """Return roi_zones list, auto-migrating legacy single roi_polygon if needed."""
        zones = camera_doc.get("roi_zones")
        if zones:
            return list(zones)
        # Backward compat: convert old single roi_polygon to a zone list
        poly = camera_doc.get("roi_polygon")
        if poly and len(poly) >= 3:
            cam_name = camera_doc.get("name", camera_doc.get("camera_id", "cam"))
            return [{
                "roi_id": "roi_1",
                "name": f"{cam_name}_ROI_1",
                "polygon": poly,
                "threshold": 1,
            }]
        return []

    @staticmethod
    def _normalize_points(points):
        normalized = []
        for point in points or []:
            try:
                x, y = point[:2]
                normalized.append([float(x), float(y)])
            except Exception:
                continue
        return normalized

    @staticmethod
    def _load_tamper_manual_points(camera_doc):
        points = camera_doc.get("tamper_manual_points") or {}
        return points if isinstance(points, dict) else {}

    @staticmethod
    def _normalize_tamper_settings(settings):
        base = dict(Config.TAMPER_DEFAULT_SETTINGS)
        if isinstance(settings, dict):
            base.update(settings)
        return normalize_settings(base).to_dict()

    @staticmethod
    def _load_tamper_settings(camera_doc):
        return CameraThread._normalize_tamper_settings(camera_doc.get("tamper_settings") or {})

    @staticmethod
    def _draw_roi_zones_on_frame(frame, roi_zones, roi_counts=None):
        """Draw all ROI zone borders with name labels on frame."""
        frame_h, frame_w = frame.shape[:2]
        colors = [
            (0, 255, 255), (0, 165, 255), (147, 20, 255),
            (0, 255, 0),   (255, 0, 255), (186, 85, 211),
        ]
        for i, zone in enumerate(roi_zones):
            polygon = zone.get("polygon", [])
            if not polygon or len(polygon) < 3:
                continue
            # Scale normalized [0,1] coords to frame pixel space (legacy pixel coords pass through)
            polygon = CameraThread._scale_polygon_to_frame(polygon, frame_h, frame_w)
            color = colors[i % len(colors)]
            pts = np.array(polygon, np.int32).reshape((-1, 1, 2))
            cv2.polylines(frame, [pts], True, color, 2)

            # Draw zone name above the topmost polygon point
            zone_name = zone.get("name", "")
            if zone_name:
                top_pt = min(polygon, key=lambda p: p[1])
                tx, ty = int(top_pt[0]), int(top_pt[1])
                font = cv2.FONT_HERSHEY_SIMPLEX
                font_scale = 0.55
                thickness = 1
                (tw, th), _ = cv2.getTextSize(zone_name, font, font_scale, thickness)
                pad = 4
                by2 = max(th + 2 * pad, ty - 6)
                by1 = max(0, by2 - th - 2 * pad)
                bx1 = max(0, tx)
                bx2 = bx1 + tw + 2 * pad
                cv2.rectangle(frame, (bx1, by1), (bx2, by2), color, -1)
                cv2.putText(frame, zone_name, (bx1 + pad, by2 - pad),
                            font, font_scale, (0, 0, 0), thickness, cv2.LINE_AA)
        return frame

    def _draw_tamper_overlay_on_frame(self, frame, detected: bool | None = None):
        """Draw tamper reference points and live match arrows on a BGR frame."""
        if self._tamper is None or frame is None:
            return frame
        try:
            viz = self._tamper.visualization
        except Exception:
            return frame
        points = viz.get("point_results") or []
        if not points:
            return frame

        frame_h, frame_w = frame.shape[:2]
        for item in points:
            try:
                rx, ry = item.get("reference", [0, 0])[:2]
                cx, cy = item.get("current", [rx, ry])[:2]
                rx, ry = int(round(float(rx))), int(round(float(ry)))
                cx, cy = int(round(float(cx))), int(round(float(cy)))
            except Exception:
                continue
            rx = max(0, min(frame_w - 1, rx))
            ry = max(0, min(frame_h - 1, ry))
            cx = max(0, min(frame_w - 1, cx))
            cy = max(0, min(frame_h - 1, cy))
            disturbed = bool(item.get("disturbed"))
            color = (0, 0, 255) if disturbed else (0, 255, 0)
            label = f"P{item.get('id', '')}"

            end_x, end_y = cx, cy
            if end_x == rx and end_y == ry:
                end_x = min(frame_w - 1, rx + 1)
            cv2.arrowedLine(frame, (rx, ry), (end_x, end_y), color, 2, cv2.LINE_AA, tipLength=0.35)
            cv2.circle(frame, (rx, ry), 6, color, 2, cv2.LINE_AA)
            cv2.rectangle(frame, (cx - 5, cy - 5), (cx + 5, cy + 5), color, 2, cv2.LINE_AA)
            cv2.putText(frame, label, (rx + 8, max(12, ry - 8)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.42, color, 1, cv2.LINE_AA)

        is_detected = viz.get("detected") if detected is None else detected
        if is_detected:
            text = "Tamper Detected"
            font = cv2.FONT_HERSHEY_SIMPLEX
            scale = 0.7
            thickness = 2
            (tw, th), _ = cv2.getTextSize(text, font, scale, thickness)
            pad_x, pad_y = 12, 8
            x1 = max(8, (frame_w - tw - 2 * pad_x) // 2)
            y2 = frame_h - 12
            y1 = max(0, y2 - th - 2 * pad_y)
            overlay = frame.copy()
            cv2.rectangle(overlay, (x1, y1), (x1 + tw + 2 * pad_x, y2), (0, 0, 0), -1)
            cv2.addWeighted(overlay, 0.55, frame, 0.45, 0, frame)
            cv2.putText(frame, text, (x1 + pad_x, y2 - pad_y),
                        font, scale, (255, 255, 255), thickness, cv2.LINE_AA)
        return frame

    @staticmethod
    def _iou(a, b):
        """Compute IoU between two detection dicts with x1/y1/x2/y2 keys."""
        ix1 = max(a["x1"], b["x1"])
        iy1 = max(a["y1"], b["y1"])
        ix2 = min(a["x2"], b["x2"])
        iy2 = min(a["y2"], b["y2"])
        inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
        if inter == 0:
            return 0.0
        area_a = (a["x2"] - a["x1"]) * (a["y2"] - a["y1"])
        area_b = (b["x2"] - b["x1"]) * (b["y2"] - b["y1"])
        union = area_a + area_b - inter
        return inter / union if union > 0 else 0.0

    def _has_new_entrant(self, roi_id: str, current_dets: list) -> bool:
        """Return True if any detection in current_dets is a new person not seen last frame.
        Uses IoU >= 0.3 to match persons across frames. Also initialises state on first call
        (returns True so the initial presence is always logged).
        Updates self._prev_roi_detections[roi_id] for the next call.
        """
        IOU_THRESHOLD = 0.3
        is_first_call = roi_id not in self._prev_roi_detections
        prev_dets = self._prev_roi_detections.get(roi_id, [])
        self._prev_roi_detections[roi_id] = current_dets

        if is_first_call:
            # Fresh start — treat all current detections as new entrants
            return len(current_dets) > 0

        if not current_dets:
            return False

        for det in current_dets:
            matched = any(self._iou(det, p) >= IOU_THRESHOLD for p in prev_dets)
            if not matched:
                return True
        return False

    @staticmethod
    def _scale_polygon_to_frame(polygon: list, frame_h: int, frame_w: int) -> list:
        """Convert ROI polygon to frame pixel coordinates.

        New ROIs are saved as normalized [0, 1] fractions (frontend divides by
        the stream image size before POSTing).  Legacy ROIs kept their pixel
        coordinates from when the stream was full-resolution.

        Detection rule:
          - all x,y values are in [0, 1] → normalized → scale by (frame_w, frame_h)
          - any value > 1 → already pixel coordinates → return as-is
        """
        if not polygon or not frame_h or not frame_w:
            return polygon
        if all(0.0 <= float(x) <= 1.0 and 0.0 <= float(y) <= 1.0 for x, y in polygon):
            return [[float(x) * frame_w, float(y) * frame_h] for x, y in polygon]
        return polygon

    @staticmethod
    def _normalize_roi_detection_point(value) -> str:
        point = str(value or "top").strip().lower()
        return point if point in {"top", "center", "bottom"} else "top"

    def _count_in_roi(self, detections, polygon, frame_h: int = 0, frame_w: int = 0):
        """Count detections whose configured bounding-box point is in the ROI."""
        if not polygon or len(polygon) < 3:
            return len(detections)
        if frame_h and frame_w:
            polygon = CameraThread._scale_polygon_to_frame(polygon, frame_h, frame_w)
        count = 0
        for det in detections:
            if self._is_in_roi(det, polygon):
                count += 1
        return count

    def _is_in_roi(self, det, polygon, frame_h: int = 0, frame_w: int = 0):
        """Test the configured top, center, or bottom box point against the ROI."""
        if not polygon or len(polygon) < 3:
            return True
        if frame_h and frame_w:
            polygon = self._scale_polygon_to_frame(polygon, frame_h, frame_w)
        pts = np.array(polygon, np.float32).reshape((-1, 1, 2))
        x1 = float(det["x1"])
        y1 = float(det["y1"])
        x2 = float(det["x2"])
        y2 = float(det["y2"])
        if x2 <= x1 or y2 <= y1:
            return False

        center_x = (x1 + x2) / 2.0
        anchor_points = {
            "top": (center_x, y1),
            "center": (center_x, (y1 + y2) / 2.0),
            "bottom": (center_x, y2),
        }
        return cv2.pointPolygonTest(
            pts, anchor_points[self.roi_detection_point], False
        ) >= 0
    
    def _draw_detections(self, frame, detections):
        """Draw detection boxes on frame for continuous annotation display."""
        for det in detections:
            # Detection format: {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "confidence": conf}
            x1, y1, x2, y2 = det["x1"], det["y1"], det["x2"], det["y2"]
            conf = det["confidence"]
            
            # Draw bounding box
            cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 3)
            
            # Draw label with background
            label = f"Person {conf:.2f}"
            (label_w, label_h), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
            cv2.rectangle(frame, (x1, y1 - label_h - 10), 
                         (x1 + label_w + 10, y1), (0, 255, 0), -1)
            cv2.putText(frame, label, (x1 + 5, y1 - 5),
                       cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2)
        return frame
    
    def _log_roi_detection_safe(self, frame, detections, count, zone, reason, detection_id=None):

        """Safe wrapper for _log_roi_detection — ensures frame is released on any error."""
        try:
            self._log_roi_detection(frame, detections, count, zone, reason, detection_id)
        except Exception as e:
            print(f"[Camera {self.camera_id}] Log error (suppressed): {e}")
        finally:
            del frame  # ensure frame is freed after disk write

    def _release_capture(self):
        if self._cap is not None:
            try:
                self._cap.stop()  # CamGear uses stop()
            except Exception as e:
                print(f"[Camera {self.camera_id}] Error stopping stream: {e}")
            self._cap = None

    def _open_capture(self):
        self._release_capture()
        if not self.rtsp_url:
            raise ValueError("No RTSP URL configured")
        self._last_frame_hash = None
        self._frozen_frame_count = 0
        self._frozen_frame_started_at = None

        # Use the stored URL directly — credentials are percent-encoded by _build_rtsp_url
        # (e.g. '@' in password → '%40'). FFmpeg/libavformat handles percent-encoded
        # credentials natively per RFC 3986. Calling unquote() here would decode '%40' back
        # to '@', producing two '@' characters in the URL authority and breaking the parse.
        stream_url = self.rtsp_url
        #print(f"[Camera {self.camera_id}] Attempting to connect to: {stream_url}")
        
        # CamGear options for RTSP streams with low latency.
        # Buffer of 1 means CamGear holds at most 1 decoded frame before our read();
        # higher values add N/FPS seconds of hidden latency (3 → ~100 ms at 30 fps).
        options = {
            # NOTE: OPENCV_FFMPEG_CAPTURE_OPTIONS is NOT a cv2 enum constant.
            # CamGear's capPropId() would call getattr(cv2, key) on it and fail.
            # The correct mechanism is os.environ, which is already set in
            # launcher.py (_FFMPEG_CAP_OPTIONS) before any imports.
            # Only put real cv2 enum names here:
            "CAP_PROP_BUFFERSIZE": 1,  # 1-frame OpenCV internal buffer (newest frame only)
        }
        
        try:
            # Force CAP_FFMPEG so OpenCV never falls back to CAP_IMAGES or other
            # backends that can't parse RTSP URLs (especially ones with percent-encoded
            # credentials like %40 in passwords).
            try:
                self._cap = CamGear(
                    source=stream_url,
                    backend=cv2.CAP_FFMPEG,
                    logging=False,
                    **options
                ).start()
            except TypeError:
                # Older CamGear versions don't support the backend kwarg
                self._cap = CamGear(
                    source=stream_url,
                    logging=False,
                    **options
                ).start()
            
            # Poll for first frame — exit as soon as the camera delivers a valid
            # frame (max 5 s before declaring failure).
            test_frame = None
            _poll_deadline = time.time() + 5.0
            while time.time() < _poll_deadline:
                test_frame = self._cap.read()
                if test_frame is not None and test_frame.shape[0] >= 10:
                    break
                time.sleep(0.05)
            if test_frame is None:
                raise ConnectionError(f"Cannot read frame from stream")

            # Publish the first valid frame immediately so the MJPEG broadcaster
            # has something to send, using the same quality gate as the main loop.
            if self._frame_passes_quality_checks(test_frame):
                _sh, _sw = test_frame.shape[:2]
                _max_w = Config.STREAM_WIDTH
                if _max_w > 0 and _sw > _max_w:
                    _scale_h = max(1, int(_sh * _max_w / _sw))
                    _stream_f = cv2.resize(test_frame, (_max_w, _scale_h),
                                           interpolation=cv2.INTER_LINEAR)
                else:
                    _stream_f = test_frame
                _first_bytes = jpeg_encode(_stream_f, quality=Config.STREAM_JPEG_QUALITY)
                if _stream_f is not test_frame:
                    del _stream_f
                if _first_bytes:
                    self.broadcaster.broadcast(_first_bytes)

            print(f"[Camera {self.camera_id}] Stream opened — first frame received")
                
        except Exception as e:
            self._release_capture()
            error_text = str(e)
            if "401" in error_text or "unauthorized" in error_text.lower():
                error_msg = (
                    f"Cannot open stream for {self.name} ({self.camera_id}): "
                    "RTSP authorization failed. Check the saved camera username, "
                    "password, camera model, and stream number."
                )
            else:
                error_msg = f"Cannot open stream: {stream_url} - {e}"
            print(f"[Camera {self.camera_id}] {error_msg}")
            raise ConnectionError(error_msg)

    @staticmethod
    def _frame_passes_quality_checks(frame) -> bool:
        if frame is None or frame.size == 0:
            return False
        _fh, _fw = frame.shape[:2]
        if _fw < _FRAME_MIN_W or _fh < _FRAME_MIN_H:
            return False
        if float(cv2.mean(frame)[0]) < _FRAME_MIN_BRIGHTNESS:
            return False
        try:
            _tiny = cv2.resize(frame, (16, 16), interpolation=cv2.INTER_NEAREST)
            return float(np.std(_tiny)) >= _FRAME_MIN_VARIATION
        except Exception:
            return False

    def _capture_thread(self, generation: int):
        """Dedicated RTSP capture loop — one thread per camera.

        Opens the stream, reads frames, updates self._frame for the MJPEG streaming
        path, and pushes the latest frame into self._frame_q (maxsize=1).  If the
        detect thread hasn't consumed the previous frame yet the stale one is evicted
        so the detect thread always works on the most recent data.

        Reconnects with exponential back-off on any stream failure; exits only when
        self._running is set to False by stop().
        """
        backoff = 1.0  # seconds — doubles each failure, capped at 10 s
        while self._is_generation_current(generation):
            # ── Open stream ──────────────────────────────────────────────────────
            try:
                self._open_capture()
                with self._lock:
                    self._status = "running"
                    self._error = None
                self._reset_tamper_state()
                self._write_plc_disconnect_signal(False)
            except Exception as e:
                with self._lock:
                    self._status = "error"
                    self._error = str(e)
                self._write_plc_disconnect_signal(True)
                if not self._is_generation_current(generation):
                    break
                self._restart_count += 1
                #print(
                #     f"[Camera {self.camera_id}] Auto-restart #{self._restart_count} "
                #     f"in {backoff}s (status: error)..."
                # )
                for _ in range(max(1, int(backoff * 10))):
                    if not self._is_generation_current(generation):
                        return
                    if self._ping_recovered.is_set():
                        self._ping_recovered.clear()
                        print(f"[Camera {self.camera_id}] Ping recovered — interrupting backoff, reconnecting now")
                        break
                    time.sleep(0.1)
                backoff = min(backoff * 2, 10)
                continue

            # ── Read-frame inner loop ─────────────────────────────────────────────
            null_count = 0
            consecutive_errors = 0
            memory_check_counter = 0

            while self._is_generation_current(generation):
                try:
                    if self._ping_failed:
                        with self._lock:
                            self._status = "error"
                            self._error = f"Ping failed: {self._ip_address} unreachable"
                        break  # exit inner loop -> reconnect/backoff

                    frame = self._cap.read()
                except Exception as e:
                    consecutive_errors += 1
                    if consecutive_errors > 30:
                        with self._lock:
                            self._status = "error"
                            self._error = str(e)
                        #print(f"[Camera {self.camera_id}] Capture error: {e}")
                        break  # exit inner loop → reconnect
                    time.sleep(0.05)
                    continue

                if frame is None:
                    null_count += 1
                    if null_count > 15:
                        #print(f"[Camera {self.camera_id}] Too many null frames — reconnecting")
                        break  # exit inner loop → reconnect
                    time.sleep(0.05)
                    continue

                if frame.shape[0] < 10 or frame.shape[1] < 10:
                    consecutive_errors += 1
                    time.sleep(0.01)
                    continue

                # ── Valid frame ───────────────────────────────────────────────────
                null_count = 0
                consecutive_errors = 0
                self._frame_count += 1
                memory_check_counter += 1

                # ── Frozen frame detection ────────────────────────────────────────
                # Compare a downsampled hash of the frame to detect freeze
                try:
                    _small = cv2.resize(frame, (32, 32), interpolation=cv2.INTER_NEAREST)
                    _fhash = hash(_small.tobytes())
                except Exception:
                    _fhash = None
                if _fhash is not None:
                    if _fhash == self._last_frame_hash:
                        self._frozen_frame_count += 1
                        if self._frozen_frame_started_at is None:
                            self._frozen_frame_started_at = time.time()
                        _frozen_for = time.time() - self._frozen_frame_started_at
                        if (
                            self._frozen_frame_count >= _FROZEN_FRAME_MIN_IDENTICAL
                            and _frozen_for >= _FROZEN_FRAME_RECONNECT_SECONDS
                        ):
                            print(f"[Camera {self.camera_id}] Stream frozen for {self._frozen_frame_count} frames — triggering disconnect")
                            self._mark_stream_unhealthy("Stream frozen (identical frames)")
                            break
                    else:
                        self._frozen_frame_count = 1
                        self._frozen_frame_started_at = None
                    self._last_frame_hash = _fhash

                if memory_check_counter >= 100:
                    memory_check_counter = 0
                    self._check_memory_pressure()
                    # Retry disconnect coil if a previous write attempt failed.
                    # Camera is in the running frame loop → it's connected → coil should be HIGH.
                    with self._lock:
                        _disc_unset = self._plc_disc_active is CameraThread._PLC_DISC_UNSET
                    if _disc_unset:
                        self._write_plc_disconnect_signal(False)  # connected → HIGH

                # Frame quality assessment
                _is_good = self._frame_passes_quality_checks(frame)
                with self._lock:
                    if _is_good:
                        self._frame_good_streak += 1
                        if self._frame_good_streak >= _FRAME_OK_STREAK:
                            self._frame_quality = "ok"
                    else:
                        self._frame_good_streak = 0
                        self._frame_quality = "low"
                if not _is_good:
                    continue

                self._last_frame_time = time.time()

                # FPS calculation
                self._fps_counter += 1
                _now = time.time()
                _elapsed = _now - self._last_fps_time
                if _elapsed >= 1.0:
                    with self._lock:
                        self._fps = self._fps_counter / _elapsed
                    self._fps_counter = 0
                    self._last_fps_time = _now

                # Store raw frame for streaming; invalidate JPEG cache
                with self._lock:
                    _old = self._frame
                    self._frame = frame
                    self._raw_frame_bytes = None
                    del _old

                # Broadcast current frame to all MJPEG clients (rate-limited).
                # ─────────────────────────────────────────────────────────────────
                # ROI cameras publish only frames that were detected and annotated
                # from this same captured frame. Non-ROI cameras keep the raw fast path.
                with self._lock:
                    _tamper_active = self._is_tamper_detected()
                    _roi_detection_active = (
                        self.detection_enabled
                        and not self.detection_paused
                        and bool(self.roi_zones)
                    )
                    _tamper_detection_active = (
                        self._tamper is not None
                        and self.tamper_detection_enabled
                        and not self.detection_paused
                        and self._tamper.has_tracking_region()
                    )

                if _tamper_active:
                    with self._lock:
                        _reassert_tamper_low = time.time() - self._last_plc_tamper_hold_time >= 1.0
                    if _reassert_tamper_low:
                        self._write_plc_tamper_signal(True, force=True)
                    if self.broadcaster.should_broadcast():
                        _fb = self.get_frame_bytes()
                        if _fb:
                            self.broadcaster.broadcast(_fb)
                    time.sleep(0.001)
                    continue

                if (not _roi_detection_active) and self.broadcaster.should_broadcast():
                    _bgr = self.get_frame()
                    if _bgr is not None:
                        _tiny = cv2.resize(_bgr, (16, 16),
                                           interpolation=cv2.INTER_NEAREST)
                        # Threshold: 1.5 filters only purely solid/blank frames (std ≈ 0),
                        # which are either corrupt or stuck.  The old 8.0 threshold was
                        # too aggressive — it blocked valid footage from dark or
                        # low-contrast scenes (e.g. IR cameras, night-vision, blank walls),
                        # preventing those cameras from ever appearing in the stream.
                        if np.std(_tiny) >= 1.5:
                            # Downscale to stream width (keeps full-res in _frame for detection)
                            _sh, _sw = _bgr.shape[:2]
                            _max_w = Config.STREAM_WIDTH
                            if _max_w > 0 and _sw > _max_w:
                                _scale_h = max(1, int(_sh * _max_w / _sw))
                                _stream = cv2.resize(_bgr, (_max_w, _scale_h),
                                                     interpolation=cv2.INTER_LINEAR)
                            else:
                                _stream = _bgr
                            _fb = jpeg_encode(_stream, quality=Config.STREAM_JPEG_QUALITY)
                            if _stream is not _bgr:
                                del _stream
                            if _fb:
                                self.broadcaster.broadcast(_fb)
                        del _bgr

                # ROI cameras keep capture draining and pass only the newest frame
                # to detection. The detector streams the annotated result for that
                # same frame, avoiding both stale overlays and RTSP buffer buildup.
                if (
                    _roi_detection_active
                    or (
                        _tamper_detection_active
                        and self._frame_count % self._tamper_check_every_frames == 0
                    )
                ):
                    try:
                        self._frame_q.get_nowait()
                    except _queue.Empty:
                        pass
                    try:
                        self._frame_q.put_nowait((self._frame_count, frame))
                    except _queue.Full:
                        pass

                time.sleep(0.001)

            # ── Inner loop exited (stream failure or stop requested) ──────────────
            self._release_capture()
            if not self._is_generation_current(generation):
                break
            self._write_plc_disconnect_signal(True)

            self._restart_count += 1
            with self._lock:
                self._status = "error"
            # If ping already confirmed the host is down, wait for ping recovery
            # to interrupt the backoff instead of spinning reconnect attempts.
            waited = 0.0
            while self._is_generation_current(generation) and waited < backoff:
                if self._ping_recovered.is_set():
                    self._ping_recovered.clear()
                    print(f"[Camera {self.camera_id}] Ping recovered - reconnecting now")
                    break
                time.sleep(0.5)
                waited += 0.5
                # Abort wait early if ping says host is back, but give the
                # ping thread a short window to observe transient failures.
                if self._ping_failed is False and waited >= 2.0:
                    break
            backoff = min(backoff * 2, 10)

        self._release_capture()
        with self._lock:
            if generation == self._run_generation and self._status != "error":
                self._status = "stopped"

    def _detect_thread(self, generation: int):
        last_submit = 0.0
        while self._is_generation_current(generation):
            try:
                item = self._frame_q.get(timeout=1.0)
            except _queue.Empty:
                continue

            if item is None:  # poison pill sent by stop(), or stale reconnect marker
                if not self._is_generation_current(generation):
                    break
                continue
            if isinstance(item, tuple) and len(item) == 2:
                frame_id, frame = item
            else:
                frame_id, frame = 0, item

            with self._lock:
                tamper_enabled = (
                    self.tamper_detection_enabled
                    and self._tamper is not None
                    and self._tamper.has_tracking_region()
                )
                if self.detection_paused or (not self.detection_enabled and not tamper_enabled):
                    continue
                roi_zones_snap = list(self.roi_zones)

            if self._check_camera_tamper(frame, frame_id):
                continue

            # Skip detection entirely if no ROI zones are configured
            if not self.detection_enabled or not roi_zones_snap:
                # If startup PLC write failed (_PLC_HD_UNSET), retry now that PLC may be up
                with self._lock:
                    hd_unset = self._plc_hd_active is CameraThread._PLC_HD_UNSET
                if hd_unset:
                    self._write_plc_hd_signal(False)  # re-assert HIGH (no alert)
                    self._write_plc_alarm_signal(False)
                continue

            # Rate-limit: skip frame if not enough time has passed since last inference
            now = time.time()
            if now - last_submit < Config.DETECTION_INTERVAL:
                continue

            # Copy frame so the capture thread can safely overwrite self._frame
            frame_copy = self._safe_frame_copy(frame)
            if frame_copy is None:
                continue

            last_submit = time.time()
            try:
                detections, annotated, count = detect_humans(frame_copy, roi_polygon=None)
            except MemoryError:
                self._aggressive_cleanup()
                gc.collect()
                continue
            except Exception as e:
                print(f"[Camera {self.camera_id}] Human detection error: {e}")
                continue

            try:
                frame_bytes = self._handle_detection_result(
                    (frame_copy, detections, annotated, count, roi_zones_snap)
                )
                if frame_bytes:
                    self.broadcaster.broadcast(frame_bytes)
                self._detection_runs += 1
            except Exception as e:
                print(f"[Camera {self.camera_id}] Result processing error: {e}")

















            

    def _plc_result_thread(self, generation: int):
        """Result processing and PLC signaling thread — one dedicated thread per camera.

        Reads detection results from self._result_q, updates shared state, sends
        Modbus coil signals via _plc_executor (fire-and-forget), and submits log
        tasks to _log_executor.  Running on its own thread keeps Modbus TCP latency
        completely decoupled from capture and detection.
        """
        while self._is_generation_current(generation):
            try:
                result = self._result_q.get(timeout=1.0)
            except _queue.Empty:
                continue

            if result is None:  # poison pill sent by stop(), or stale reconnect marker
                if not self._is_generation_current(generation):
                    break
                continue

            try:
                self._handle_detection_result(result)
            except Exception as e:
                print(f"[Camera {self.camera_id}] Result processing error: {e}")

    def _handle_detection_result(self, result):
        """Process one detection result: filter to ROI, update state, signal PLC, log."""
        frame_for_log, detections, _annotated_raw, _raw_count, roi_zones_snapshot = result
        if self._is_tamper_detected():
            with self._lock:
                self._annotated_frame = None
                self._annotated_frame_bytes = None
                self._raw_frame_bytes = None
                self._last_detections = []
                self._last_detection_update_time = 0.0
                self._human_count = 0
                self._roi_counts = {}
                self._roi_states.clear()
                self._prev_roi_detections.clear()
            self._write_plc_hd_signal(False)
            self._write_plc_alarm_signal(False)
            return None

        # ── Filter detections to ROI zones ───────────────────────────────────────
        _fh, _fw = frame_for_log.shape[0], frame_for_log.shape[1]
        if roi_zones_snapshot:
            in_zone = [
                d for d in detections
                if any(self._is_in_roi(d, z.get("polygon", []), _fh, _fw) for z in roi_zones_snapshot)
            ]
        else:
            in_zone = []  # no zones → no detection

        total_count = len(in_zone)

        # ── Per-ROI counts ────────────────────────────────────────────────────────
        roi_counts: dict = {}
        if roi_zones_snapshot:
            for zone in roi_zones_snapshot:
                roi_counts[zone["roi_id"]] = self._count_in_roi(in_zone, zone.get("polygon", []), _fh, _fw)

        # ── Re-annotate: draw only in-zone boxes on a clean raw-frame copy ───────
        annotated = frame_for_log.copy()
        for det in in_zone:
            x1, y1, x2, y2 = det["x1"], det["y1"], det["x2"], det["y2"]
            cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 255, 0), 3)
            label = "Person"
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
            cv2.rectangle(annotated, (x1, y1 - th - 10), (x1 + tw + 10, y1), (0, 255, 0), -1)
            cv2.putText(annotated, label, (x1 + 5, y1 - 5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2)

        if roi_zones_snapshot:
            annotated = self._draw_roi_zones_on_frame(annotated, roi_zones_snapshot, roi_counts)
        annotated = self._draw_tamper_overlay_on_frame(annotated)

        # ── Encode JPEG (TurboJPEG when available) ───────────────────────────────
        jpeg_bytes = jpeg_encode(annotated, quality=70)

        # ── Update shared state ───────────────────────────────────────────────────
        with self._lock:
            # Read CURRENT zones first — they may differ from roi_zones_snapshot if a
            # zone was deleted between frame-capture time and result-processing time.
            current_roi_zones = list(self.roi_zones)

            # Cross-filter detections to CURRENT zones only.
            # Without this, a stale queued result (captured before zone deletion) will
            # overwrite _last_detections with boxes for the deleted zone.  When the
            # detect thread subsequently skips (no zones left), _last_detections is
            # never cleared again — causing detection boxes to persist on the live feed
            # until the page is refreshed.
            if current_roi_zones:
                _live_dets = [
                    d for d in in_zone
                    if any(self._is_in_roi(d, z.get("polygon", []), _fh, _fw) for z in current_roi_zones)
                ]
                _live_counts = {
                    z["roi_id"]: self._count_in_roi(_live_dets, z.get("polygon", []), _fh, _fw)
                    for z in current_roi_zones
                }
            else:
                _live_dets = []
                _live_counts = {}

            self._annotated_frame = None
            self._annotated_frame_bytes = None
            self._annotated_frame = annotated
            self._annotated_frame_bytes = jpeg_bytes
            self._last_detections = _live_dets
            self._last_detection_update_time = time.time() if _live_dets else 0.0
            self._human_count = len(_live_dets)
            self._roi_counts = _live_counts
            self._raw_frame_bytes = None  # invalidate stream cache

        # Do not broadcast here. Publishing from both capture and detection gives
        # ROI cameras an irregular cadence because inference completes at variable
        # intervals. The capture thread will draw this updated detection state on
        # the next normal stream tick.

        # ── PLC signal — use current-zone state, not the stale snapshot ──────────
        # active=True → human detected → coil LOW (alert)
        # active=False → clear (no human, no ROI) → coil HIGH (NC default)
        if current_roi_zones:
            _alert_active = len(_live_dets) > 0
            self._write_plc_hd_signal(_alert_active)
            self._write_plc_alarm_signal(_alert_active)
        else:
            self._write_plc_hd_signal(False)  # no ROI → always clear → HIGH
            self._write_plc_alarm_signal(False)

        if current_roi_zones and _can_submit_log():
            for zone in current_roi_zones:
                roi_id = zone["roi_id"]
                zone_count = _live_counts.get(roi_id, 0)
                roi_dets = [d for d in _live_dets if self._is_in_roi(d, zone.get("polygon", []), _fh, _fw)]

                # Deduplication: check if a new person entered this frame.
                # IMPORTANT: _has_new_entrant must always be called (every frame) to keep
                # _prev_roi_detections updated.  Its result is stored as a flag so that
                # it isn't lost when the stability check requires a second confirmation frame.
                new_entrant_this_frame = self._has_new_entrant(roi_id, roi_dets)
                if new_entrant_this_frame and zone_count > 0:
                    # Remember that a new person was seen — even if stability isn't confirmed yet
                    state = self._roi_states.setdefault(roi_id, {})
                    state["pending_new_entrant"] = True

                # Always call _check_roi_state so its internal counters (absent_cycles,
                # stable_frames, etc.) stay up-to-date — but only write a log record
                # when both conditions hold: state machine says log AND a new entrant exists.
                should_log, reason = self._check_roi_state(roi_id, zone_count, 1)
                if should_log:
                    # Consume the pending flag so it doesn't re-fire on the next cycle
                    pending = self._roi_states.get(roi_id, {}).pop("pending_new_entrant", False)
                    if not (new_entrant_this_frame or pending):
                        continue  # no new entrant seen in this or previous frame — skip
                    # Read the detection_id assigned by _check_roi_state for this session
                    detection_id = self._roi_states.get(roi_id, {}).get("detection_id")
                    snap = frame_for_log.copy()
                    for det in roi_dets:
                        _x1, _y1, _x2, _y2 = det["x1"], det["y1"], det["x2"], det["y2"]
                        cv2.rectangle(snap, (_x1, _y1), (_x2, _y2), (0, 255, 0), 3)
                        _lbl = "Person"
                        (_tw, _th), _ = cv2.getTextSize(_lbl, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
                        cv2.rectangle(snap, (_x1, _y1 - _th - 10), (_x1 + _tw + 10, _y1), (0, 255, 0), -1)
                        cv2.putText(snap, _lbl, (_x1 + 5, _y1 - 5),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2)
                    snap = self._draw_roi_zones_on_frame(snap, [zone], {roi_id: zone_count})

                    _increment_pending_log()
                    log_f = _log_executor.submit(self._log_roi_detection_safe, snap, roi_dets, zone_count, zone, reason, detection_id,)
                    log_f.add_done_callback(lambda _f: _decrement_pending_log())

        del frame_for_log
        del annotated
        return jpeg_bytes

    def _check_roi_state(self, roi_id: str, current_count: int, threshold: int):
        state = self._roi_states.setdefault(roi_id, {})
        # Ensure all required keys exist — handles partial initialization
        # (e.g. when pending_new_entrant was set via setdefault({}) before this call)
        state.setdefault("stable_count", -1)
        state.setdefault("stable_frames", 0)
        state.setdefault("prev_logged_count", 0)
        state.setdefault("absent_cycles", 0)
        state.setdefault("was_absent", False)
        state.setdefault("last_log_time", 0.0)
        state.setdefault("detection_id", None)
        state.setdefault("pending_new_entrant", False)

        # Track person absence / return for reappearance detection
        if current_count == 0:
            state["absent_cycles"] += 1
            state["pending_new_entrant"] = False  # clear flag when zone empties
            state["was_absent"] = False
            state["detection_id"] = None  # Session ended — next appearance gets a new id
        else:
            if state["absent_cycles"] >= 2:
                state["was_absent"] = True
            state["absent_cycles"] = 0

        # Stability tracking: require 2 consecutive frames with same count
        if current_count == state["stable_count"]:
            state["stable_frames"] += 1
        else:
            state["stable_count"] = current_count
            state["stable_frames"] = 1

        if state["stable_frames"] < 2:
            return False, ""

        confirmed = state["stable_count"]
        prev = state["prev_logged_count"]
        was_absent = state["was_absent"]

        # Count at zero — update state but don't log
        if confirmed == 0:
            if prev > 0:
                state["prev_logged_count"] = 0
            return False, ""

        # Count below threshold — don't log
        if confirmed < threshold:
            return False, ""

        should_log = False
        reason = ""

        if prev == 0:
            should_log = True
            reason = "new_detection"
        elif was_absent:
            should_log = True
            reason = "reappearance"
            state["was_absent"] = False
        elif confirmed >= prev + 2:
            should_log = True
            reason = "count_increase"

        if should_log:
            # ── Cooldown gate ─────────────────────────────────────────────────
            # Suppress if a log was already written within LOG_COOLDOWN_SECONDS.
            # This prevents repeated identical records being stored continuously.
            now = time.time()
            if now - state["last_log_time"] < Config.LOG_COOLDOWN_SECONDS:
                return False, ""

            # Assign / reuse detection_id for this continuous presence session
            if state["detection_id"] is None:
                state["detection_id"] = str(uuid.uuid4())

            state["last_log_time"] = now
            state["prev_logged_count"] = confirmed
            state["stable_frames"] = 0  # Reset to avoid repeated triggers on same count

        return should_log, reason
    
    
    @staticmethod
    def safe_folder_name(value: str, default: str = "UNKNOWN") -> str:
        value = (value or "").strip()
        if not value:
            value = default
        value = re.sub(r'[<>:"/\\|?*]+', "_", value)   # remove invalid Windows chars
        value = re.sub(r"\s+", "_", value)             # spaces -> _
        return value
    


    def _log_roi_detection(self, frame, detections, count, zone, reason, detection_id=None):
        threshold = zone.get("threshold", 1)
        if count < threshold:
            return

        try:
            ctx = get_db()
            if ctx is None:
                return

            roi_id = zone.get("roi_id", "unknown")
            roi_name = zone.get("name", roi_id)

            bay_folder = self.safe_folder_name(self.bay_name, "NO_BAY")
            camera_folder = self.safe_folder_name(self.name, self.camera_id)
            zone_folder = self.safe_folder_name(roi_name, roi_id)

            snapshot_dir = os.path.join(
                Config.SNAPSHOT_DIR,
                bay_folder,
                camera_folder,
                zone_folder
            )

            # Check if image logging is enabled
            with _image_log_lock:
                should_save_image = _image_log_enabled

            if should_save_image:
                os.makedirs(snapshot_dir, exist_ok=True)
                filename = f"{datetime.now().strftime('%H%M%S')}.jpg"
                full_path = os.path.join(snapshot_dir, filename)

                if os.path.exists(full_path):
                    filename = f"{datetime.now().strftime('%H%M%S_%f')}.jpg"
                    full_path = os.path.join(snapshot_dir, filename)

                ok = cv2.imwrite(full_path, frame)
                if not ok:
                    print(f"[Camera {self.camera_id}] Failed to save snapshot: {full_path}")
                    relative_snapshot_path = ""
                else:
                    relative_snapshot_path = os.path.join(
                        bay_folder, camera_folder, zone_folder, filename
                    ).replace("\\", "/")
                    print(f"[Camera {self.camera_id}] saved snapshot: {full_path}")
            else:
                relative_snapshot_path = ""

            alert_label = f"{self.name} | {roi_name} | {count} Human{'s' if count != 1 else ''} Detected"
            now_local = datetime.now()

            with ctx as conn:
                cur = conn.cursor()
                cur.execute(
                    "INSERT INTO detections "
                    "(camera_id, camera_name, bay_name, roi_id, roi_name, alert_label, "
                    "timestamp, human_count, threshold, reason, snapshot, detection_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        self.camera_id, self.name, self.bay_name,
                        roi_id, roi_name, alert_label,
                        now_local, count, zone.get("threshold", 1),
                        reason, relative_snapshot_path, detection_id,
                    ),
                )

                # ── Persist daily summary ─────────────────────────────────────
                try:
                    cur.execute(
                        """
                        MERGE detection_stats WITH (HOLDLOCK) AS target
                        USING (VALUES (%s, %s, %s, %s, %s, %s, %s)) AS source
                              (date, camera_id, roi_id, human_count, camera_name, bay_name, roi_name)
                        ON (target.date = source.date
                            AND target.camera_id = source.camera_id
                            AND target.roi_id = source.roi_id)
                        WHEN MATCHED THEN
                            UPDATE SET
                                detection_count = target.detection_count + 1,
                                human_count     = target.human_count + source.human_count,
                                camera_name = source.camera_name,
                                bay_name    = source.bay_name,
                                roi_name    = source.roi_name
                        WHEN NOT MATCHED THEN
                            INSERT (date, camera_id, roi_id, detection_count, human_count,
                                    camera_name, bay_name, roi_name)
                            VALUES (source.date, source.camera_id, source.roi_id, 1,
                                    source.human_count, source.camera_name,
                                    source.bay_name, source.roi_name);
                        """,
                        (
                            now_local.strftime("%Y-%m-%d"),
                            self.camera_id, roi_id, count,
                            self.name, self.bay_name, roi_name,
                        ),
                    )
                except Exception:
                    pass  # stats failure must never break the main log path

                conn.commit()

        except Exception as e:
            err = str(e)
            if "connection closed" in err.lower():
                return
            print(f"[Camera {self.camera_id}] ROI log error: {e}")

    # def _log_roi_detection(self, frame, detections, count, zone, reason, ppe_detections=None, detection_id=None):
    #     """Log a ROI-level detection event to database with snapshot.
    #     Only fires when count meets the zone's configured threshold.
    #     detection_id groups all log entries belonging to the same continuous
    #     presence session so duplicates can be identified in reports.
    #     """
    #     threshold = zone.get("threshold", 1)
    #     if count < threshold:
    #         return  # Guard: never save a snapshot below the zone threshold
    #     try:
    #         db = get_db()
    #         if db is None:
    #             return
    #         os.makedirs(Config.SNAPSHOT_DIR, exist_ok=True)
    #         roi_id = zone.get("roi_id", "unknown")
    #         roi_name = zone.get("name", roi_id)
    #         filename = (
    #             f"{self.camera_id}_{roi_id}_"
    #             f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_"
    #             f"{uuid.uuid4().hex[:6]}.jpg"
    #         )
    #         snapshot_path = os.path.join(Config.SNAPSHOT_DIR, filename)
    #         cv2.imwrite(snapshot_path, frame)
    #         alert_label = f"{self.name} | {roi_name} | {count} Human{'s' if count != 1 else ''} Detected"
    #         now_local = datetime.now()
    #         ppe_summary = (
    #             [d.get("class_name", "") for d in ppe_detections]
    #             if ppe_detections else None
    #         )
    #         db.detections.insert_one({
    #             "camera_id":    self.camera_id,
    #             "camera_name":  self.name,
    #             "bay_name":     self.bay_name,
    #             "roi_id":       roi_id,
    #             "roi_name":     roi_name,
    #             "alert_label":  alert_label,
    #             "timestamp":    now_local,
    #             "human_count":  count,
    #             "threshold":    zone.get("threshold", 1),
    #             "detections":   detections,
    #             "reason":       reason,
    #             "snapshot":     filename,
    #             "ppe_summary":  ppe_summary,
    #             "detection_id": detection_id,  # UUID shared across the same presence session
    #         })
    #         print(f"[Camera {self.camera_id}] Alert '{roi_name}': {count} person(s) [{reason}] id={detection_id}")
    #     except Exception as e:
    #         err = str(e)
    #         if "connection closed" in err.lower():
    #             return
    #         # #print(f"[CameraThread {self.camera_id}] ROI log error: {e}")



   




class CameraManager:
    """Manages all camera threads."""

    def __init__(self):
        self._cameras: dict[str, CameraThread] = {}
        self._lock = threading.Lock()
        self._on_camera_status_change = None  # Callback for camera status changes
        # Background watchdog — auto-recovers dead/stale camera threads
        _wd = threading.Thread(target=self._watchdog, daemon=True, name="cam-watchdog")
        _wd.start()

    def set_status_change_callback(self, callback):
        """Set a callback that will be called when a camera becomes reachable again.
        The callback should accept (camera_id, event_type) as arguments.
        event_type can be 'reachable_again', etc.
        """
        self._on_camera_status_change = callback

    def _watchdog(self):
        """Checks that every camera thread is alive and producing frames.
        Recovers two failure modes:
          1. Capture thread is dead (unhandled crash in _capture_thread).
          2. Stream status is 'running' but no fresh frame arrives before the
             configured stale/frozen-frame restart interval.
        """
        while True:
            stale_limit = max(1.0, _STALE_FRAME_RECONNECT_SECONDS)
            time.sleep(max(0.5, min(5.0, stale_limit / 2.0)))
            with self._lock:
                cameras = list(self._cameras.values())
            for ct in cameras:
                try:
                    if not ct._running:
                        continue
                    # Check that the capture thread (index 0) is still alive.
                    thread_alive = bool(ct._threads) and ct._threads[0].is_alive()
                    if not thread_alive and ct._running:
                        # Capture thread died — trigger a full restart via restart()
                        #print(f"[Watchdog] Camera {ct.camera_id} capture thread dead — restarting")
                        threading.Thread(
                            target=ct.restart, daemon=True,
                            name=f"wd-restart-{ct.camera_id}"
                        ).start()
                    elif ct._status == "running" and ct._last_frame_time > 0:
                        # Stream reports 'running' but no frame for 2 minutes → frozen
                        stale = time.time() - ct._last_frame_time
                        if stale > stale_limit:
                            print(
                                f"[Watchdog] Camera {ct.camera_id} stale "
                                f"({stale:.1f}s no fresh frame) - restarting"
                            )
                            #print(
                            #     f"[Watchdog] Camera {ct.camera_id} stale "
                            #     f"({stale:.0f}s no frame) — restarting"
                            # )
                            threading.Thread(
                                target=ct.restart, daemon=True,
                                name=f"wd-restart-{ct.camera_id}"
                            ).start()
                except Exception as e:
                    print(f"[Watchdog] Error checking {ct.camera_id}: {e}")

    def load_from_db(self):
        from database import row_to_camera
        ctx = get_db()
        if ctx is None:
            return
        with ctx as conn:
            cur = conn.cursor(dictionary=True)
            cur.execute("UPDATE cameras SET detection_enabled = 1 WHERE detection_enabled = 0")
            if cur.rowcount:
                print(f"[CameraManager] Enabled detection on {cur.rowcount} previously-disabled camera(s)")
            conn.commit()
            cur.execute("SELECT * FROM cameras")
            rows = cur.fetchall()
        for doc in rows:
            cam_doc = row_to_camera(doc)
            cid = cam_doc["camera_id"]
            print( )
            ct = CameraThread(cam_doc, on_status_change=self._on_camera_status_change)
            self._cameras[cid] = ct
            ct.start()
        #print(f"[CameraManager] Loaded {len(self._cameras)} cameras")

    def add_camera(self, camera_doc):
        cid = camera_doc["camera_id"]
        with self._lock:
            if cid in self._cameras:
                raise ValueError(f"Camera {cid} already exists")
            ct = CameraThread(camera_doc, on_status_change=self._on_camera_status_change)
            self._cameras[cid] = ct
            ct.start()

    def remove_camera(self, camera_id):
        with self._lock:
            ct = self._cameras.pop(camera_id, None)
        if ct:
            ct.stop(deleted=True)

    def get_camera(self, camera_id) -> CameraThread | None:
        with self._lock:
            return self._cameras.get(camera_id)

    def get_all_info(self):
        with self._lock:
            cameras = list(self._cameras.values())
        return [c.get_info() for c in cameras]

    def restart_camera(self, camera_id):
        ct = self.get_camera(camera_id)
        if ct is None:
            raise ValueError(f"Camera {camera_id} not found")
        return ct.restart()

    def update_camera(self, camera_id, camera_doc):
        ct = self.get_camera(camera_id)
        if ct is None:
            raise ValueError(f"Camera {camera_id} not found")
        ct.update_config(camera_doc)

    def set_roi(self, camera_id, polygon):
        ct = self.get_camera(camera_id)
        if ct is None:
            raise ValueError(f"Camera {camera_id} not found")
        ct.set_roi(polygon)

    def set_roi_zones(self, camera_id, zones):
        ct = self.get_camera(camera_id)
        if ct is None:
            raise ValueError(f"Camera {camera_id} not found")
        ct.set_roi_zones(zones)

    def set_detection(self, camera_id, enabled):
        ct = self.get_camera(camera_id)
        if ct is None:
            raise ValueError(f"Camera {camera_id} not found")
        ct.set_detection(enabled)

    def set_tamper_config(self, camera_id, enabled=None, manual_points=None, settings=None):
        ct = self.get_camera(camera_id)
        if ct is None:
            raise ValueError(f"Camera {camera_id} not found")
        ct.set_tamper_config(enabled=enabled, manual_points=manual_points, settings=settings)

    def set_tamper_manual_points(self, camera_id, points_document, settings=None):
        ct = self.get_camera(camera_id)
        if ct is None:
            raise ValueError(f"Camera {camera_id} not found")
        ct.set_tamper_manual_points(points_document, settings=settings)

    def get_frame(self, camera_id):
        ct = self.get_camera(camera_id)
        if ct is None:
            return None
        return ct.get_frame()

    def get_frame_bytes(self, camera_id):
        """Returns pre-encoded JPEG bytes for a camera stream (no re-encoding overhead)."""
        ct = self.get_camera(camera_id)
        if ct is None:
            return None
        return ct.get_frame_bytes()

    def reload_all(self):
        """Reload all cameras from the database without restarting the Flask process.
        Stops every current CameraThread, re-reads the cameras table, and starts
        fresh threads — equivalent to a backend restart for camera processing.
        """
        from database import row_to_camera
        print("[CameraManager] reload_all: stopping all cameras...")
        with self._lock:
            old_cameras = list(self._cameras.values())
            self._cameras.clear()
        for ct in old_cameras:
            try:
                ct.stop()
            except Exception as e:
                print(f"[CameraManager] reload_all stop error ({ct.camera_id}): {e}")

        ctx = get_db()
        if ctx is None:
            print("[CameraManager] reload_all: DB unavailable, cameras not reloaded")
            return
        with ctx as conn:
            cur = conn.cursor(dictionary=True)
            cur.execute("SELECT * FROM cameras")
            rows = cur.fetchall()
        with self._lock:
            for doc in rows:
                cam_doc = row_to_camera(doc)
                cid = cam_doc["camera_id"]
                ct = CameraThread(cam_doc, on_status_change=self._on_camera_status_change)
                self._cameras[cid] = ct
                ct.start()
        print(f"[CameraManager] reload_all: started {len(rows)} camera(s)")

    def reset_all_detection_states(self):
        """Reset detection-state for every active camera so the next detection
        cycle is treated as a fresh start.  Call this after clearing the
        detections table so new events are immediately re-logged.
        """
        with self._lock:
            cameras = list(self._cameras.values())
        for ct in cameras:
            ct.reset_detection_state()

    def shutdown(self):
        with self._lock:
            cameras = list(self._cameras.values())
        # Stop all cameras in parallel — each ct.stop() can join threads for up to
        # 8 s; doing them sequentially with N cameras would take N×8 s.
        stop_threads = []
        for ct in cameras:
            t = threading.Thread(target=ct.stop, daemon=True, name=f"shutdown-{ct.camera_id}")
            t.start()
            stop_threads.append(t)
        for t in stop_threads:
            t.join(timeout=10)
        # Shutdown I/O thread pools
        _log_executor.shutdown(wait=False, cancel_futures=True)
        _plc_executor.shutdown(wait=False, cancel_futures=True)
        # Close all Modbus connections
        plc_manager.shutdown()


# Singleton
camera_manager = CameraManager()
