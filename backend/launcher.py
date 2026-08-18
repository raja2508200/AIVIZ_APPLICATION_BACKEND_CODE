# Start everything → Check if everything is healthy → Open desktop window → Show the app.
 
from __future__ import annotations # Makes Python understand some advanced code hints.

import contextlib # Try something. If it fails, don't crash. Just continue.
# with contextlib.suppress(Exception):
#     delete_file()
# Meaning:
# Try deleting file.
# If file doesn't exist,
# don't show error,
# continue.

import ctypes # Allows Python to talk directly to Windows.
import os # Used to work with the Operating System.
import socket # Used for networking.
# Example:
# Can I connect to this IP?
# or
# Is the configured port already used?
# Think:
# Checks network connections.

import sys # Information about the currently running program.
import threading
import time # time.sleep(1)
import urllib.parse # Used to work with URLs.
import urllib.request # Allows Python to visit websites.
from pathlib import Path # Work with folders and files.

# find root directories for the app, backend, and frozen bundle (if any)

def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent

# Finds the PyInstaller extracted files.

def _bundle_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", _base_dir())).resolve()

# Find backend folder location.

def _backend_dir() -> Path:
    if getattr(sys, "frozen", False):
        return _bundle_dir()
    return Path(__file__).resolve().parent

# read string from .env files in base/backend/bundle (first found wins) and set in os.environ

def _load_launcher_env() -> None:
    """Load launcher-level settings before host/port constants are evaluated."""
    for candidate in (_base_dir() / ".env", _backend_dir() / ".env", _bundle_dir() / ".env"):
        if not candidate.is_file():
            continue
        try:
            for raw_line in candidate.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip("'\"")
                if key:
                    os.environ.setdefault(key, value)
            os.environ.setdefault("HUMAN_DETECTION_ENV_FILE", str(candidate))
        except Exception as exc:
            print(f"[launcher] Could not load {candidate}: {exc}")
        break



_load_launcher_env()


def _required_int_env(name: str) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise RuntimeError(f"{name} must be set in .env")
    return int(value)


APP_BIND_HOST = os.getenv("HUMAN_DETECTION_BIND_HOST", "0.0.0.0")
APP_CONNECT_HOST = os.getenv("HUMAN_DETECTION_CONNECT_HOST", "127.0.0.1")
APP_PORT = _required_int_env("HUMAN_DETECTION_PORT")
STREAM_PORT = _required_int_env("HUMAN_DETECTION_STREAM_PORT")
APP_URL = f"http://{APP_CONNECT_HOST}:{APP_PORT}/"
BACKEND_HEALTH_URL = f"http://{APP_CONNECT_HOST}:{APP_PORT}/api/health"
STREAM_HEALTH_URL = f"http://{APP_CONNECT_HOST}:{STREAM_PORT}/api/health"

# Splash screen shown while backend starts up and frontend becomes healthy. 

_LOADING_HTML = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <style>
    @keyframes loadingPulse {
      0%, 100% { opacity: 0.45; }
      50% { opacity: 1; }
    }

    html, body {
      margin: 0;
      padding: 0;
      width: 100%;
      height: 100%;
      background: #eef2f6;
    }
    .loading-root {
      width: 100%;
      height: 100%;
      display: flex;
      align-items: center;
      justify-content: center;
      font-family: "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      color: #0f2f63;
    }
    .loading-content {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 12px;
      transform: translateY(-4px);
    }
    .loading-title {
      font-size: 18px;
      font-weight: 700;
      color: #102f63;
      text-align: center;
    }
    .loading-text {
      font-size: 13px;
      color: #0b55c7;
      animation: loadingPulse 1.4s ease-in-out infinite;
    }
  </style>
</head>
<body>
  <div class="loading-root">
    <div class="loading-content">
      <div class="loading-title">Human Detection System</div>
      <div class="loading-text">Starting services...</div>
    </div>
  </div>
</body>
</html>
"""

# error html page when startup fails

def _error_html(message: str) -> str:
    safe = (
        message.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
    return f"""
<!doctype html>
<html>
  <body style="margin:0;font-family:Segoe UI,Arial,sans-serif;background:#f5f7fa;color:#7f1d1d;display:grid;place-items:center;height:100vh;">
    <div style="max-width:760px;padding:24px;">
      <h2 style="margin:0 0 12px;">Startup failed</h2>
      <pre style="white-space:pre-wrap;background:#fff;border:1px solid #fecaca;padding:16px;border-radius:8px;">{safe}</pre>
    </div>
  </body>
</html>
"""

# Remove Windows "Are you sure?" sticker from DLLs

def _unblock_bundle_dlls() -> None:
    """Remove Zone.Identifier ADS from all DLLs in the frozen bundle.

    Windows marks files extracted from a downloaded archive with a
    Zone.Identifier alternate data stream (Mark of the Web).  The .NET
    Framework CLR refuses to load assemblies that carry this mark via the
    unmanaged hosting API, which causes the
    'Failed to resolve Python.Runtime.Loader.Initialize' error on machines
    where the app was distributed as a ZIP download.
    """
    bundle = _bundle_dir()
    for dll in bundle.rglob("*.dll"):
        try:
            # DeleteFileW on "path:Zone.Identifier" removes the ADS
            ctypes.windll.kernel32.DeleteFileW(str(dll) + ":Zone.Identifier")
        except Exception:
            pass

# Looks for installed .NET Desktop Runtime

def _find_windows_desktop_dotnet() -> tuple[str, str] | None:
    """Return (dotnet_root, version_str) for a .NET 6+ *Windows Desktop* Runtime.

    pywebview needs System.Windows.Forms which lives in
    Microsoft.WindowsDesktop.App, NOT in the base Microsoft.NETCore.App.
    The two share the same dotnet_root but the shared sub-directory differs.
    """
    candidates = [os.environ.get("DOTNET_ROOT", ""),
                  r"C:\Program Files\dotnet",
                  r"C:\Program Files (x86)\dotnet"]
    for base in candidates:
        if not base or not os.path.isdir(base):
            continue
        shared = os.path.join(base, "shared", "Microsoft.WindowsDesktop.App")
        if not os.path.isdir(shared):
            continue
        best_ver: str | None = None
        best_major = 0
        for ver_dir in os.listdir(shared):
            try:
                major = int(ver_dir.split(".")[0])
                if major >= 6 and major > best_major:
                    best_major, best_ver = major, ver_dir
            except (ValueError, IndexError):
                pass
        if best_ver:
            return base, best_ver
    return None

# To tell .NET Use Windows Desktop Runtime instead of plain runtime.    

def _write_desktop_runtime_config(bundle: Path, version: str) -> Path:
    """Write a runtimeconfig.json that targets Microsoft.WindowsDesktop.App.

    CoreCLR will forward to the best-matching installed Desktop Runtime.
    This makes System.Windows.Forms (and all WPF assemblies) available.
    """
    import json
    major = version.split(".")[0]
    config = {
        "runtimeOptions": {
            "tfm": f"net{major}.0-windows",
            "rollForward": "latestMajor",
            "frameworks": [
                {
                    "name": "Microsoft.WindowsDesktop.App",
                    "version": f"{major}.0.0",
                    "rollForward": "latestMajor",
                }
            ],
        }
    }
    config_path = bundle / "HumanDetection.runtimeconfig.json"
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return config_path


def _preload_pythonnet() -> None:
    """Explicitly initialise pythonnet with the best available .NET runtime.

    pywebview's backends each contain their own try/except fallback logic
    (netfx → coreclr), but the fallback is broken: pythonnet stores the
    *first* attempted runtime in a module-level global (_RUNTIME).  When the
    first attempt fails part-way through, _RUNTIME is already set and the
    second attempt re-uses the failed runtime instead of the new one.

    By pre-loading pythonnet here – before any webview import – we give it a
    single, clean initialisation path and avoid the stale-state bug.

    Priority order:
    1. .NET Framework (netfx) — preferred because it has System.Windows.Forms
       built-in.  The Zone.Identifier unblock performed before this call
       removes the main reason netfx load fails on downloaded EXEs.
    2. CoreCLR with Microsoft.WindowsDesktop.App — for machines that have
       .NET 6+ Desktop Runtime but no .NET Framework (rare in practice).
    3. Error dialog — neither runtime is usable.
    """
    try:
        import clr_loader
        import pythonnet
    except ImportError:
        return  # running outside the frozen bundle without these packages

    def _reset() -> None:
        pythonnet._RUNTIME = None  # type: ignore[attr-defined]
        pythonnet._LOADER_ASSEMBLY = None  # type: ignore[attr-defined]
        pythonnet._LOADED = False  # type: ignore[attr-defined]

    # ── Attempt 1: .NET Framework (netfx) ────────────────────────────────
    # Preferred on Windows: always present, has System.Windows.Forms built-in.
    # Zone.Identifier was stripped above, so the previous failure is resolved.
    try:
        runtime = clr_loader.get_netfx()
        _reset()
        pythonnet.set_runtime(runtime)
        pythonnet.load()
        os.environ["PYTHONNET_RUNTIME"] = "netfx"
        print("[launcher] pythonnet loaded via netfx (.NET Framework)")
        return
    except Exception as exc:
        print(f"[launcher] netfx load failed: {exc}")
        _reset()

    # ── Attempt 2: CoreCLR with Windows Desktop Runtime ──────────────────
    # Requires Microsoft.WindowsDesktop.App (includes System.Windows.Forms).
    # Do NOT use the base NETCore.App – it lacks Windows.Forms.
    desktop = _find_windows_desktop_dotnet()
    if desktop:
        dotnet_root, version = desktop
        try:
            runtime_config = _write_desktop_runtime_config(_bundle_dir(), version)
            runtime = clr_loader.get_coreclr(
                runtime_config=str(runtime_config),
                dotnet_root=dotnet_root,
            )
            _reset()
            pythonnet.set_runtime(runtime)
            pythonnet.load()
            os.environ["PYTHONNET_RUNTIME"] = "coreclr"
            print(f"[launcher] pythonnet loaded via coreclr (Windows Desktop {version})")
            return
        except Exception as exc:
            print(f"[launcher] coreclr (Windows Desktop) load failed: {exc}")
            _reset()

    # ── Both runtimes failed ──────────────────────────────────────────────
    import tkinter as tk
    import tkinter.messagebox as mb

    root = tk.Tk()
    root.withdraw()
    mb.showerror(
        "Missing .NET Runtime",
        "Human Detection System requires the .NET Desktop Runtime.\n\n"
        "Option A – install .NET 6 Desktop Runtime (recommended):\n"
        "https://dotnet.microsoft.com/en-us/download/dotnet/6.0\n"
        "(choose '.NET Desktop Runtime 6.x – Windows x64')\n\n"
        "Option B – install .NET Framework 4.8:\n"
        "https://dotnet.microsoft.com/en-us/download/dotnet-framework/net48",
    )
    root.destroy()
    sys.exit(1)


def _setup_environment() -> None:
    base = _base_dir()
    bundle = _bundle_dir()
    backend = _backend_dir()

    os.chdir(base)
    sys.path.insert(0, str(backend))
    sys.path.insert(0, str(base))

    ffmpeg_bin = backend / "ffmpeg-8.1.1-essentials_build" / "bin"
    if ffmpeg_bin.is_dir():
        os.environ["PATH"] = f"{ffmpeg_bin}{os.pathsep}{os.environ.get('PATH', '')}"

    os.environ.setdefault("OPENCV_LOG_LEVEL", "SILENT")
    os.environ.setdefault("OPENCV_VIDEOIO_DEBUG", "0")
    os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--disable-features=msSmartScreenProtection")

    for candidate in (base / ".env", backend / ".env", bundle / ".env"):
        if candidate.is_file():
            os.environ.setdefault("HUMAN_DETECTION_ENV_FILE", str(candidate))
            break

    # Unblock DLLs and pre-load pythonnet before importing webview
    if getattr(sys, "frozen", False):
        _unblock_bundle_dlls()
    _preload_pythonnet()


class _Tee:
    def __init__(self, *streams):
        self._streams = [stream for stream in streams if stream is not None]
        self.encoding = getattr(self._streams[0], "encoding", "utf-8") if self._streams else "utf-8"

    def write(self, data: str) -> int:
        for stream in self._streams:
            try:
                stream.write(data)
            except Exception:
                pass
        return len(data)

    def flush(self) -> None:
        for stream in self._streams:
            try:
                stream.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        return False


def _setup_logging() -> Path:
    log_path = _base_dir() / "log.txt"
    log = open(log_path, "a", encoding="utf-8", buffering=1)
    sys.stdout = _Tee(sys.__stdout__, log)
    sys.stderr = _Tee(sys.__stderr__, log)
    print(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] HumanDetection starting")
    return log_path


def _is_port_open(port: int) -> bool:
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex((APP_CONNECT_HOST, port)) == 0


def _ensure_port_free(port: int, name: str) -> None:
    if _is_port_open(port):
        raise RuntimeError(
            f"{name} port {port} is already in use on {APP_CONNECT_HOST}. "
            f"Stop the existing process or set a different port in the environment."
        )


def _frontend_dist_dir() -> Path:
    return _bundle_dir() / "frontend" / "dist"


def _ensure_frontend_build() -> None:
    dist = _frontend_dist_dir()
    index = dist / "index.html"
    if not index.is_file():
        raise RuntimeError(
            "Frontend build not found. Expected index.html at "
            f"{index}. Build the frontend with `npm run build` before launching."
        )


def _wait_for_server(port: int, name: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_port_open(port):
            return
        time.sleep(0.25)
    raise RuntimeError(f"{name} did not start on {APP_CONNECT_HOST}:{port} within {timeout:.0f} seconds")


def _wait_for_http(url: str, name: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                if 200 <= response.status < 500:
                    return
        except Exception as exc:
            last_error = str(exc)
        time.sleep(0.25)
    detail = f": {last_error}" if last_error else ""
    raise RuntimeError(f"{name} did not return HTTP from {url} within {timeout:.0f} seconds{detail}")


_SERVERS: list[object] = []
_SERVERS_LOCK = threading.Lock()


def _register_server(server: object) -> None:
    with _SERVERS_LOCK:
        _SERVERS.append(server)


def _stop_servers() -> None:
    with _SERVERS_LOCK:
        servers = list(_SERVERS)
    for server in servers:
        try:
            setattr(server, "should_exit", True)
        except Exception:
            pass


def _lan_urls(port: int) -> list[str]:
    ips: set[str] = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except Exception:
        pass
    try:
        with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as sock:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if not ip.startswith("127."):
                ips.add(ip)
    except Exception:
        pass
    return [f"http://{ip}:{port}/" for ip in sorted(ips)]


def _run_backend() -> None:
    import uvicorn

    config = uvicorn.Config(
        "app:app",
        host=APP_BIND_HOST,
        port=APP_PORT,
        log_level=os.getenv("UVICORN_LOG_LEVEL", "info"),
        workers=1,
    )
    print("name",config.port)
    server = uvicorn.Server(config)
    _register_server(server)
    server.run()


def _run_stream_server() -> None:
    import uvicorn

    config = uvicorn.Config(
        "app:stream_app",
        host=APP_BIND_HOST,
        port=STREAM_PORT,
        log_level=os.getenv("UVICORN_LOG_LEVEL", "info"),
        workers=1,
    )
    server = uvicorn.Server(config)
    _register_server(server)
    server.run()


class ExportApi:
    """pywebview bridge for report exports.

    Browser downloads are unreliable inside pywebview, so the frontend calls
    this method in desktop mode. It opens a native Save As dialog, calls the
    same FastAPI export route used by browsers, and writes the response bytes
    to the selected path.
    """

    def save_export(
        self,
        fmt: str,
        from_date: str,
        to_date: str,
        camera_id: str,
        bay: str,
        zone: str,
        token: str,
    ) -> dict:
        fmt = (fmt or "csv").lower()
        if fmt not in {"csv", "pdf"}:
            return {"ok": False, "error": f"Unsupported export format: {fmt}"}

        default_name = f"report_{from_date or 'all'}_{to_date or 'all'}.{fmt}"
        file_types = (
            ("CSV files (*.csv)", "All files (*.*)")
            if fmt == "csv"
            else ("PDF files (*.pdf)", "All files (*.*)")
        )

        try:
            import webview

            if not webview.windows:
                return {"ok": False, "error": "pywebview window is not ready"}

            selected = webview.windows[0].create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=default_name,
                file_types=file_types,
            )
            if not selected:
                return {"ok": False, "error": "cancelled"}
            path = selected[0] if isinstance(selected, (list, tuple)) else selected
            if not path:
                return {"ok": False, "error": "cancelled"}
            path = str(path)
            if not path.lower().endswith(f".{fmt}"):
                path = f"{path}.{fmt}"

            params = {
                "format": fmt,
                "from_date": from_date or "",
                "to_date": to_date or "",
            }
            if camera_id:
                params["camera_id"] = camera_id
            if bay:
                params["bay"] = bay
            if zone:
                params["zone"] = zone
            if token:
                params["token"] = token

            url = f"http://{APP_CONNECT_HOST}:{APP_PORT}/api/reports/export?{urllib.parse.urlencode(params)}"
            req = urllib.request.Request(url)
            if token:
                req.add_header("Authorization", f"Bearer {token}")

            with urllib.request.urlopen(req, timeout=60) as response:
                data = response.read()
            Path(path).write_bytes(data)
            return {"ok": True, "path": path}
        except Exception as exc:
            print(f"[launcher] report export failed: {exc}")
            return {"ok": False, "error": str(exc)}


def main() -> None:
    _setup_environment()
    log_path = _setup_logging()
    print(f"Base directory: {_base_dir()}")
    print(f"Bundle directory: {_bundle_dir()}")
    print(f"Log file: {log_path}")
    print(f"Backend API: bind={APP_BIND_HOST}:{APP_PORT}, local={APP_URL}")
    print(f"MJPEG stream: bind={APP_BIND_HOST}:{STREAM_PORT}, local=http://{APP_CONNECT_HOST}:{STREAM_PORT}/")
    for url in _lan_urls(APP_PORT):
        print(f"LAN URL: {url}")
    _ensure_frontend_build()
    _ensure_port_free(APP_PORT, "Backend API")
    _ensure_port_free(STREAM_PORT, "MJPEG stream")

    import webview

    window = webview.create_window(
        "Human Detection System",
        html=_LOADING_HTML,
        width=1280,
        height=800,
        min_size=(1024, 700),
        background_color="#eef2f6",
        text_select=True,
        js_api=ExportApi(),
    )

    def _start_services_and_load() -> None:
        if window is None:
            return
        try:
            backend_thread = threading.Thread(target=_run_backend, name="uvicorn-backend", daemon=True)
            stream_thread = threading.Thread(target=_run_stream_server, name="uvicorn-stream", daemon=True)
            backend_thread.start()
            stream_thread.start()
            _wait_for_server(APP_PORT, "Backend")
            _wait_for_server(STREAM_PORT, "Stream server")
            _wait_for_http(BACKEND_HEALTH_URL, "Backend health")
            _wait_for_http(STREAM_HEALTH_URL, "Stream health")
            _wait_for_http(APP_URL, "Frontend")
            print("[launcher] Frontend ready - loading app window")
            window.load_url(APP_URL)
        except Exception as exc:
            print(f"[launcher] Startup failed: {exc}")
            _stop_servers()
            for thread in (backend_thread, stream_thread):
                if thread.is_alive():
                    thread.join(timeout=5)
            try:
                window.load_html(_error_html(str(exc)))
            except Exception:
                pass

    webview.start(_start_services_and_load, debug=False)


if __name__ == "__main__":
    main()
