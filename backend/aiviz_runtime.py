"""Runtime setup for the bundled AIViz detection package."""
from __future__ import annotations

import importlib
import os
import sys


_AIVIZ_ENV = {
    "AIVIZ_AUTOINSTALL": "false",
    "AIVIZ_SKIP_REQUIREMENTS_CHECKS": "1",
    "TORCH_FORCE_WEIGHTS_ONLY_LOAD": "0",
}

_ULTRALYTICS_ALIASES = (
    "ultralytics",
    "ultralytics.nn",
    "ultralytics.nn.tasks",
    "ultralytics.nn.modules",
    "ultralytics.nn.modules.block",
    "ultralytics.nn.modules.conv",
    "ultralytics.nn.modules.head",
    "ultralytics.utils",
    "ultralytics.utils.ops",
    "ultralytics.utils.loss",
    "ultralytics.utils.tal",
    "ultralytics.models",
    "ultralytics.models.yolo",
    "ultralytics.models.yolo.detect",
)


def _candidate_bundle_dirs() -> list[str]:
    here = os.path.dirname(os.path.abspath(__file__))
    dirs = [os.path.join(here, "AIViz-Detection")]

    base = getattr(sys, "_MEIPASS", None)
    if base:
        dirs.extend(
            [
                os.path.join(base, "AIViz-Detection"),
                os.path.join(base, "backend", "AIViz-Detection"),
            ]
        )

    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        dirs.extend(
            [
                os.path.join(exe_dir, "AIViz-Detection"),
                os.path.join(exe_dir, "_internal", "AIViz-Detection"),
                os.path.join(exe_dir, "_internal", "backend", "AIViz-Detection"),
            ]
        )

    return dirs


def setup_aiviz_detection() -> str:
    """Make the local AIViz bundle importable and register legacy aliases."""
    for key, value in _AIVIZ_ENV.items():
        os.environ.setdefault(key, value)

    bundle_dir = next(
        (
            path
            for path in _candidate_bundle_dirs()
            if os.path.isdir(os.path.join(path, "aiviz_detection"))
        ),
        None,
    )

    if bundle_dir is not None and bundle_dir not in sys.path:
        sys.path.insert(0, bundle_dir)

    importlib.import_module("aiviz_detection")
    for old_name in _ULTRALYTICS_ALIASES:
        if old_name in sys.modules:
            continue
        new_name = old_name.replace("ultralytics", "aiviz_detection", 1)
        try:
            sys.modules[old_name] = importlib.import_module(new_name)
        except ImportError:
            pass

    return bundle_dir or "<pyinstaller-archive>"
