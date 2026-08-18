"""PyInstaller runtime hook – runs before any user code in the frozen exe.

This hook fires at the very start of the frozen process, before launcher.py
is imported.  It sets up the bare minimum so that later imports (especially
clr / pythonnet / webview) behave correctly inside the _internal bundle.
"""
import os
import sys

# ── Suppress noisy OpenCV output ─────────────────────────────────────────────
os.environ.setdefault("OPENCV_LOG_LEVEL", "SILENT")
os.environ.setdefault("OPENCV_VIDEOIO_DEBUG", "0")
os.environ.setdefault("AIVIZ_AUTOINSTALL", "false")
os.environ.setdefault("AIVIZ_SKIP_REQUIREMENTS_CHECKS", "1")
os.environ.setdefault("TORCH_FORCE_WEIGHTS_ONLY_LOAD", "0")


def _add_aiviz_bundle_to_path():
    candidates = []
    if hasattr(sys, "_MEIPASS"):
        candidates.extend(
            [
                os.path.join(sys._MEIPASS, "AIViz-Detection"),
                os.path.join(sys._MEIPASS, "backend", "AIViz-Detection"),
            ]
        )
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        candidates.extend(
            [
                os.path.join(exe_dir, "AIViz-Detection"),
                os.path.join(exe_dir, "_internal", "AIViz-Detection"),
                os.path.join(exe_dir, "_internal", "backend", "AIViz-Detection"),
            ]
        )

    for path in candidates:
        if os.path.isdir(os.path.join(path, "aiviz_detection")) and path not in sys.path:
            sys.path.insert(0, path)
            return path
    return None


_add_aiviz_bundle_to_path()

# ── Tell cffi / clr_loader where to find the native ClrLoader.dll ────────────
# In PyInstaller 6.x sys._MEIPASS points to the _internal sub-directory.
# clr_loader resolves the path via __file__ so this is usually fine, but
# adding _MEIPASS to PATH ensures Windows can locate any side-by-side DLLs
# that ClrLoader.dll depends on.
if hasattr(sys, "_MEIPASS"):
    meipass = sys._MEIPASS
    
    # Use os.add_dll_directory on Python 3.8+ to ensure the loader finds 
    # bundled DLLs (especially CUDA/torch DLLs).
    if hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(meipass)
        except Exception:
            pass

    # Prepend _MEIPASS to PATH as a fallback for older Python or specific loaders
    os.environ["PATH"] = meipass + os.pathsep + os.environ.get("PATH", "")

    # Add torch/lib if it exists (common for CUDA DLLs)
    torch_lib = os.path.join(meipass, "torch", "lib")
    if os.path.isdir(torch_lib):
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(torch_lib)
            except Exception:
                pass
        os.environ["PATH"] = torch_lib + os.pathsep + os.environ["PATH"]

    # Add the clr_loader native DLL directory explicitly
    clr_dll_dir = os.path.join(meipass, "clr_loader", "ffi", "dlls", "amd64")
    if os.path.isdir(clr_dll_dir):
        os.environ["PATH"] = clr_dll_dir + os.pathsep + os.environ["PATH"]

    # Add WebView2 native runtime directory to PATH
    for platform_dir in ("win-x64", "win-x86", "win-arm64"):
        wv2_dir = os.path.join(meipass, "webview", "lib", "runtimes", platform_dir, "native")
        if os.path.isdir(wv2_dir):
            os.environ["PATH"] = wv2_dir + os.pathsep + os.environ["PATH"]
