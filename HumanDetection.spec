from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

# PyInstaller spec for the Human Detection System
# Build command:  pyinstaller HumanDetection.spec
#
# Prerequisites
# -------------
#   1. Frontend must be built first:
#        cd frontend && npm install && npm run build
#   2. Virtual environment must be activated and all requirements installed:
#        pip install -r backend/requirements.txt
#        pip install pyinstaller pywebview

import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

block_cipher = None

# ---------------------------------------------------------------------------
# Paths (all absolute so the spec works from any cwd)
# ---------------------------------------------------------------------------
ROOT          = os.path.dirname(os.path.abspath(SPEC))
BACKEND       = os.path.join(ROOT, 'backend')
FRONTEND_DIST = os.path.join(ROOT, 'frontend', 'dist')
AIVIZ_DIR     = os.path.join(BACKEND, 'AIViz-Detection')

if os.path.isdir(AIVIZ_DIR) and AIVIZ_DIR not in sys.path:
    sys.path.insert(0, AIVIZ_DIR)

# ---------------------------------------------------------------------------
# Data files
# ---------------------------------------------------------------------------
datas = []

# PyTorch and local AIViz data files (configs, yaml assets, etc.).
# Do not add AIVIZ_DIR itself as a data tree: that ships every .py source file
# loose in _internal. pathex + hiddenimports below put the Python modules in
# the PYZ archive instead.
datas += collect_data_files("torch")
if os.path.isdir(AIVIZ_DIR):
    datas += collect_data_files("aiviz_detection")

# .NET / pythonnet runtime DLLs (System.*.dll facades + Python.Runtime.dll)
datas += collect_data_files("pythonnet")
datas += collect_data_files("clr_loader")

# pywebview JS helpers and Windows interop DLLs
# hook-webview.py also collects these but we add them explicitly as a safety net
datas += collect_data_files("webview", subdir="lib")
datas += collect_data_files("webview", subdir="js")

# PyTorch / AIViz weight files
for pt_name in ['aiviz11m.pt', 'aiviz11m-pose.pt', 'aiviz26n.pt']:
    for search_dir in [BACKEND, ROOT]:
        pt_path = os.path.join(search_dir, pt_name)
        if os.path.isfile(pt_path):
            datas.append((pt_path, '.'))
            break  # don't add twice

# .env (optional - contains DB credentials and tuning values)
for _env in (os.path.join(ROOT, '.env'), os.path.join(BACKEND, '.env')):
    if os.path.isfile(_env):
        datas.append((_env, '.'))
        break

# Frontend SPA build (MUST exist before packaging)
if os.path.isdir(FRONTEND_DIST):
    datas.append((FRONTEND_DIST, os.path.join('frontend', 'dist')))
else:
    import warnings
    warnings.warn(
        "frontend/dist not found - run 'npm run build' inside the frontend folder first.",
        stacklevel=1,
    )

# ---------------------------------------------------------------------------
# Hidden imports - everything PyInstaller's static analyser misses
# ---------------------------------------------------------------------------
hiddenimports = [

    # -- Database
    'pyodbc',

    # -- Vision / ML
    'cv2',
    'PIL', 'PIL.Image', 'PIL.ImageOps', 'PIL.ImageFilter',
    'numpy',
    'torch', 'torch.cuda', 'torch.nn', 'torch.nn.functional',
    'torchvision', 'torchvision.transforms',
]
hiddenimports += collect_submodules('torch')
if os.path.isdir(AIVIZ_DIR):
    hiddenimports += collect_submodules('aiviz_detection')
hiddenimports += [
    'aiviz_detection',
    'aiviz_detection.nn', 'aiviz_detection.nn.tasks', 'aiviz_detection.nn.modules',
    'aiviz_detection.nn.modules.block', 'aiviz_detection.nn.modules.conv',
    'aiviz_detection.nn.modules.head',
    'aiviz_detection.utils', 'aiviz_detection.utils.ops',
    'aiviz_detection.utils.plotting', 'aiviz_detection.utils.checks',
    'aiviz_detection.utils.torch_utils', 'aiviz_detection.utils.loss',
    'aiviz_detection.utils.tal',
    'aiviz_detection.models', 'aiviz_detection.models.yolo',
    'aiviz_detection.models.yolo.detect', 'aiviz_detection.models.yolo.detect.predict',
    'lap',

    # -- OpenVINO
    'openvino', 'openvino.runtime',

    # -- pywebview + ALL Windows backends
    # Both edgechromium (WebView2) and winforms (fallback) are included so
    # pywebview's backend selection never fails due to a missing module.
    'webview',
    'webview.platforms',
    'webview.platforms.edgechromium',
    'webview.platforms.winforms',
    'webview.platforms.mshtml',
    'webview.guilib',
    'webview.util',
    'webview.http',

    # -- .NET interop: pythonnet + clr_loader
    # Loaded dynamically; PyInstaller cannot trace them.
    'clr',
    'pythonnet',
    'clr_loader',
    'clr_loader.netfx',
    'clr_loader.hostfxr',
    'clr_loader.mono',
    'clr_loader.ffi',
    'clr_loader.types',
    'clr_loader.util',
    'cffi',
    '_cffi_backend',

    # -- FastAPI / Uvicorn / Starlette
    'fastapi',
    'fastapi.middleware', 'fastapi.middleware.cors', 'fastapi.routing',
    'starlette', 'starlette.routing', 'starlette.responses',
    'starlette.middleware', 'starlette.staticfiles',
    'uvicorn',
    'uvicorn.protocols', 'uvicorn.protocols.http', 'uvicorn.protocols.http.auto',
    'uvicorn.protocols.http.h11_impl', 'uvicorn.protocols.http.httptools_impl',
    'uvicorn.protocols.websockets', 'uvicorn.protocols.websockets.auto',
    'uvicorn.protocols.websockets.websockets_impl',
    'uvicorn.lifespan', 'uvicorn.lifespan.on', 'uvicorn.lifespan.off',
    'uvicorn.loops', 'uvicorn.loops.auto', 'uvicorn.loops.asyncio',
    'uvicorn.logging',
    'h11', 'websockets',
    'python_multipart', 'multipart',

    # -- PLC
    'pyModbusTCP', 'pyModbusTCP.client',

    # -- PDF export
    'fpdf',

    # -- Auth
    'bcrypt', 'jwt',

    # -- Misc utils
    'dotenv',
    'vidgear', 'vidgear.gears', 'vidgear.gears.camgear',
    'logging', 'logging.handlers',
    'tkinter', 'tkinter.messagebox',  # used for .NET-missing error dialog

    # -- Local application modules
    'app', 'auth', 'camera_manager', 'config', 'data_retention',
    'database', 'detector', 'plc_manager', 'monitor',
]

# ---------------------------------------------------------------------------
# Binaries - native DLLs that need to ship alongside Python
# ---------------------------------------------------------------------------
binaries = []

# PyTorch native DLLs (CUDA/CPU backends)
binaries += collect_dynamic_libs("torch")

# ClrLoader.dll (hosts .NET Framework CLR via unmanaged API)
binaries += collect_dynamic_libs("clr_loader")

# Python.Runtime.dll as a binary so its dependencies are scanned
binaries += collect_dynamic_libs("pythonnet")

# WebView2 interop native loaders
_webview_lib = os.path.join(
    ROOT, 'venv', 'Lib', 'site-packages', 'webview', 'lib'
)
for _wv_dll in ('WebBrowserInterop.x64.dll', 'WebBrowserInterop.x86.dll'):
    _wv_path = os.path.join(_webview_lib, _wv_dll)
    if os.path.isfile(_wv_path):
        binaries.append((_wv_path, os.path.join('webview', 'lib')))

for _platform in ('win-x64', 'win-x86', 'win-arm64'):
    _wv2_path = os.path.join(
        _webview_lib, 'runtimes', _platform, 'native', 'WebView2Loader.dll'
    )
    if os.path.isfile(_wv2_path):
        binaries.append((
            _wv2_path,
            os.path.join('webview', 'lib', 'runtimes', _platform, 'native')
        ))

# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------
a = Analysis(
    [os.path.join(BACKEND, 'launcher.py')],
    pathex=[BACKEND, AIVIZ_DIR, ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],   # pyinstaller-hooks-contrib hooks are auto-discovered
    hooksconfig={},
    runtime_hooks=[
        # Prepends _MEIPASS and clr_loader DLL dirs to PATH before any import
        os.path.join(ROOT, 'rthook_setup.py'),
    ],
    excludes=[
        # Only exclude packages genuinely unused by this app.
        # tkinter is intentionally NOT excluded (used for .NET error dialog).
        'scipy', 'pandas',
        'notebook', 'ipython', 'jupyter',
        'PyQt5', 'PyQt6', 'wx',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# ---------------------------------------------------------------------------
# EXE
# ---------------------------------------------------------------------------
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='HumanDetection',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,    # No console window - all output goes to log.txt
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(ROOT, 'logo.ico') if os.path.isfile(os.path.join(ROOT, 'logo.ico')) else None,
    version=None,
)

# ---------------------------------------------------------------------------
# COLLECT  (one-folder layout - much faster startup than --onefile)
# ---------------------------------------------------------------------------
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[
        'vcruntime*.dll',
        'msvcp*.dll',
        'torch*.dll',
        'torchvision*.dll',
        'cu*.dll',
        'Python.Runtime.dll',
        'ClrLoader.dll',
        'WebView2Loader.dll',
        'Microsoft.Web.WebView2.*.dll',
    ],
    name='HumanDetection',
)
