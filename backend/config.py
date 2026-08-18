import os
import sys
from dotenv import load_dotenv

_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))

# ── Environment configuration ──────────────────────────────────────────────
# In frozen mode, we prioritize the .env file located NEXT TO the executable.
# This allows users to change configuration without rebuilding the app.
_BASE_DIR = os.path.dirname(_BACKEND_DIR)

_env_path = os.environ.get("HUMAN_DETECTION_ENV_FILE") or os.path.join(_BACKEND_DIR, ".env") # Fallback to bundled
if os.environ.get("HUMAN_DETECTION_ENV_FILE"):
    pass
elif getattr(sys, "frozen", False):
    _exe_dir = os.path.dirname(sys.executable)
    _external_env = os.path.join(_exe_dir, ".env")
    if os.path.isfile(_external_env):
        _env_path = _external_env
else:
    _root_env = os.path.join(_BASE_DIR, ".env")
    if os.path.isfile(_root_env):
        _env_path = _root_env

load_dotenv(_env_path, override=True)


def _required_int_env(name: str) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise RuntimeError(f"{name} must be set in .env")
    return int(value)


def _roi_detection_point_env() -> str:
    value = os.getenv("ROI_DETECTION_POINT", "top").strip().lower()
    if value == "botom":
        value = "bottom"
    if value not in {"top", "center", "bottom"}:
        raise RuntimeError("ROI_DETECTION_POINT must be top, center, or bottom")
    return value


def get_base_dir() -> str:
    """Return base directory for bundled assets."""

    if getattr(sys, "frozen", False):
        if hasattr(sys, "_MEIPASS"):
            return sys._MEIPASS
        return os.path.dirname(sys.executable)

    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resolve_model_path(env_val: str, default_name: str) -> str:
    """Resolve a model path from .env across source and packaged layouts."""
    raw_path = env_val if env_val else default_name
    if os.path.isabs(raw_path):
        return raw_path

    base_dir = get_base_dir()
    candidates = [
        os.path.join(_BACKEND_DIR, raw_path),
        os.path.join(base_dir, raw_path),
        os.path.join(os.getcwd(), raw_path),
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[1]


class Config:
    HUMAN_DETECTION_BIND_HOST = os.getenv("HUMAN_DETECTION_BIND_HOST", "0.0.0.0")
    HUMAN_DETECTION_CONNECT_HOST = os.getenv("HUMAN_DETECTION_CONNECT_HOST", "127.0.0.1")
    HUMAN_DETECTION_PORT = _required_int_env("HUMAN_DETECTION_PORT")
    HUMAN_DETECTION_STREAM_PORT = _required_int_env("HUMAN_DETECTION_STREAM_PORT")

    SECRET_KEY           = os.getenv("SECRET_KEY",           "change-this-in-production")
    MSSQL_SERVER         = os.getenv("MSSQL_SERVER",         r"localhost\SQLEXPRESS")
    MSSQL_USER           = os.getenv("MSSQL_USER",           "sa")
    MSSQL_PASSWORD       = os.getenv("MSSQL_PASSWORD",       "Intech")
    MSSQL_DB             = os.getenv("MSSQL_DB",             "human_detection")
    AIVIZ_MODEL          = _resolve_model_path(os.getenv("AIVIZ_MODEL"), "aiviz11m.pt")
    HUMAN_DETECTION_CONFIDENCE = float(os.getenv("HUMAN_DETECTION_CONFIDENCE", "0.4"))
    HUMAN_IOU_THRESHOLD      = float(os.getenv("HUMAN_IOU_THRESHOLD", "0.45"))
    ROI_DETECTION_POINT      = _roi_detection_point_env()
    

    DETECTION_INTERVAL   = float(os.getenv("DETECTION_INTERVAL", "0.5"))  # min seconds between detection submissions per camera
    LOG_COOLDOWN_SECONDS = float(os.getenv("LOG_COOLDOWN_SECONDS", "20.0"))  # min seconds between log writes for the same ROI
    TAMPER_DETECTION_ENABLED = False
    TAMPER_DEFAULT_SETTINGS = {
        "patch_radius": 18,
        "search_radius": 45,
        "match_threshold": 0.58,
        "moved_distance_pixels": 10,
        "bad_point_ratio": 0.75,
        "tamper_confirm_frames": 8,
        "clear_confirm_frames": 15,
        "check_interval_seconds": 0.20,
    }
    SNAPSHOT_DIR         = os.getenv("SNAPSHOT_DIR",         os.path.join(get_base_dir(), "snapshots"))
    JWT_EXPIRY_HOURS     = int(os.getenv("JWT_EXPIRY_HOURS", "24"))
    MAX_STREAM_FPS       = int(os.getenv("MAX_STREAM_FPS",   "25"))
    DATA_RETENTION_DAYS  = int(os.getenv("DATA_RETENTION_DAYS", "0"))
    # ── MJPEG stream quality ──────────────────────────────────────────────────
    # Set STREAM_WIDTH > 0 to downscale before JPEG encode. By default the stream
    # keeps native resolution and uses high JPEG quality so preview frames do not
    # visibly dip in quality between camera frames.
    STREAM_WIDTH         = int(os.getenv("STREAM_WIDTH",         "0"))
    STREAM_JPEG_QUALITY  = int(os.getenv("STREAM_JPEG_QUALITY",  "90"))

    # ── MediaMTX integration ─────────────────────────────────────────────────────
    # Backend pushes H.264 RTSP to MediaMTX; browsers receive via WebRTC (WHEP) or HLS.
    # MEDIAMTX_HOST    = LAN IP (or hostname) visible to BOTH the backend and browsers.
    #                    Use the server's LAN IP (e.g. 192.168.1.100), not "localhost",
    #                    so browsers can reach the WebRTC/HLS ports.
    # ── PLC disconnection monitor ─────────────────────────────────────────────
    # PLC heartbeat monitors are started from camera PLC addresses stored in DB.
    # Each unique PLC host is monitored on Modbus port 502.
    # PLC_SHUTDOWN_LOW: when true, all camera HD and disconnect coils are driven
    # LOW (alert/0) on application shutdown instead of being left at their last value.
    # Set to false if you want the PLC to hold its last state after the app closes.
    PLC_SHUTDOWN_LOW     = os.getenv("PLC_SHUTDOWN_LOW", "true").strip().lower() == "true"

    MEDIAMTX_HOST        = os.getenv("MEDIAMTX_HOST",        "localhost")
    # Where ffmpeg pushes RTSP: rtsp://MEDIAMTX_RTSP_PUSH_HOST:8554/camera/{id}
    # Use 127.0.0.1 here because ffmpeg runs on the same machine as MediaMTX.
    MEDIAMTX_RTSP_URL    = os.getenv("MEDIAMTX_RTSP_URL",    "rtsp://127.0.0.1:8554/camera")
    MEDIAMTX_WEBRTC_PORT = int(os.getenv("MEDIAMTX_WEBRTC_PORT", "8889"))
    MEDIAMTX_HLS_PORT    = int(os.getenv("MEDIAMTX_HLS_PORT",    "8888"))
