# AIViz-Detection

A self-contained, portable object-detection package forked from the ultralytics engine and rebranded as `aiviz\\\_detection`.  
Drop the `AIViz-Detection/` folder into any project and import directly — **no internet access, no pip install, no auto-downloads**.

\---

## Folder layout

```
backend/
└── AIViz-Detection/
    ├── README.md               ← this file
    └── aiviz\\\_detection/        ← importable package
        ├── \\\_\\\_init\\\_\\\_.py
        ├── cfg/
        ├── engine/
        ├── models/
        ├── nn/
        ├── optim/
        ├── solutions/
        └── utils/
```

\---

## Using in another project

### 1\. Copy the folder

```
your\\\_project/
└── AIViz-Detection/
    └── aiviz\\\_detection/
```

### 2\. Add to `sys.path` at startup

Do this **once**, before any other imports that touch the package.

```python
import sys, os, importlib

# Point Python at the local bundle
AIVIZ\\\_DIR = os.path.join(os.path.dirname(\\\_\\\_file\\\_\\\_), "AIViz-Detection")
if AIVIZ\\\_DIR not in sys.path:
    sys.path.insert(0, AIVIZ\\\_DIR)

# Compatibility shim — .pt files were pickled with 'ultralytics.\\\*' class paths.
# Register aliases so torch.load / pickle resolves them without needing the
# original ultralytics package installed.
\\\_ul\\\_mods = \\\[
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
]
for \\\_ul in \\\_ul\\\_mods:
    if \\\_ul not in sys.modules:
        try:
            sys.modules\\\[\\\_ul] = importlib.import\\\_module(
                \\\_ul.replace("ultralytics", "aiviz\\\_detection", 1)
            )
        except ImportError:
            pass
```

### 3\. Set environment variables (disable network calls)

```python
import os
os.environ\\\["AIVIZ\\\_AUTOINSTALL"] = "false"          # no pip auto-install
os.environ\\\["AIVIZ\\\_SKIP\\\_REQUIREMENTS\\\_CHECKS"] = "1" # skip requirements check
```

Or add them to your `.env` file:

```dotenv
AIVIZ\\\_AUTOINSTALL=false
AIVIZ\\\_SKIP\\\_REQUIREMENTS\\\_CHECKS=1
```

\---

## Core imports

```python
from aiviz\\\_detection import YOLO as AIVizModel
from aiviz\\\_detection import YOLOWorld, YOLOE, NAS, SAM, FastSAM, RTDETR
```

\---

## Quick-start examples

### Object detection (inference)

```python
import sys, os
sys.path.insert(0, "AIViz-Detection")

from aiviz\\\_detection import YOLO as AIVizModel

model = AIVizModel("aiviz11m.pt", task="detect")
results = model.predict("image.jpg", conf=0.5, iou=0.45, verbose=False)

for r in results:
    for box in r.boxes:
        x1, y1, x2, y2 = map(int, box.xyxy\\\[0].tolist())
        confidence = float(box.conf\\\[0])
        class\\\_id   = int(box.cls\\\[0])
        print(x1, y1, x2, y2, confidence, class\\\_id)
```

### Streaming / per-frame inference

```python
import cv2, sys
sys.path.insert(0, "AIViz-Detection")
from aiviz\\\_detection import YOLO as AIVizModel

model  = AIVizModel("aiviz11m.pt", task="detect")
device = "cuda" if \\\_\\\_import\\\_\\\_("torch").cuda.is\\\_available() else "cpu"

cap = cv2.VideoCapture(0)
while True:
    ret, frame = cap.read()
    if not ret:
        break
    results = model.predict(frame, conf=0.5, device=device, verbose=False, imgsz=640)
    annotated = results\\\[0].plot()
    cv2.imshow("AIViz Detection", annotated)
    if cv2.waitKey(1) \\\& 0xFF == ord("q"):
        break
cap.release()
cv2.destroyAllWindows()
```

### Pose estimation

```python
from aiviz\\\_detection import YOLO as AIVizModel

model   = AIVizModel("aiviz11m-pose.pt", task="pose")
results = model.predict("image.jpg", verbose=False)
for r in results:
    if r.keypoints is not None:
        kpts = r.keypoints.xy  # shape (N\\\_persons, 17, 2)
```

### GPU vs CPU selection

```python
import torch
from aiviz\\\_detection import YOLO as AIVizModel

device = "cuda" if torch.cuda.is\\\_available() else "cpu"
model  = AIVizModel("aiviz11m.pt", task="detect")
results = model.predict(frame, device=device, verbose=False)
```

### OpenVINO model (CPU-optimised, no GPU needed)

```python
from aiviz\\\_detection import YOLO as AIVizModel

# Pass the directory path containing the .xml and .bin files
model   = AIVizModel("aiviz11n\\\_openvino\\\_model", task="detect")
results = model.predict(frame, device="cpu", verbose=False)
```

### Safe globals for PyTorch 2.6+

PyTorch 2.6 introduced stricter pickle safety. Register AIViz model classes to suppress `WeightsUnpickler` warnings:

```python
import torch
from aiviz\\\_detection.nn.tasks import DetectionModel, BaseModel

torch.serialization.add\\\_safe\\\_globals(\\\[DetectionModel, BaseModel])
```

\---

## Available model classes

|Class|Task|Import|
|-|-|-|
|`YOLO`|detect / segment / pose / classify / obb|`from aiviz\\\_detection import YOLO`|
|`YOLOWorld`|open-vocabulary detection|`from aiviz\\\_detection import YOLOWorld`|
|`YOLOE`|efficient detection|`from aiviz\\\_detection import YOLOE`|
|`NAS`|neural architecture search|`from aiviz\\\_detection import NAS`|
|`SAM`|segment anything|`from aiviz\\\_detection import SAM`|
|`FastSAM`|fast segment anything|`from aiviz\\\_detection import FastSAM`|
|`RTDETR`|real-time detection transformer|`from aiviz\\\_detection import RTDETR`|

\---

## Useful sub-module imports

```python
# Model classes
from aiviz\\\_detection.nn.tasks import DetectionModel, BaseModel, SegmentationModel, PoseModel

# Prediction result
from aiviz\\\_detection.engine.results import Results

# Utilities
from aiviz\\\_detection.utils        import LOGGER
from aiviz\\\_detection.utils.ops    import non\\\_max\\\_suppression, scale\\\_boxes, xyxy2xywh
from aiviz\\\_detection.utils.checks import check\\\_version

# Downloads (disabled — raises RuntimeError to prevent accidental network calls)
from aiviz\\\_detection.utils.downloads import attempt\\\_download\\\_asset
```

\---

## Environment variables reference

|Variable|Default|Effect|
|-|-|-|
|`AIVIZ\\\_AUTOINSTALL`|`false`|Set `true` to allow automatic `pip install` of missing dependencies|
|`AIVIZ\\\_SKIP\\\_REQUIREMENTS\\\_CHECKS`|`1`|Set `0` to run the package requirements checker on startup|
|`AIVIZ\\\_MODEL`|`aiviz11m.pt`|Default model path used by the Human Detection backend|
|`OMP\\\_NUM\\\_THREADS`|`1`|OpenMP thread cap (reduces CPU load during inference)|

\---

## Sharing to another system

1. Copy the entire `AIViz-Detection/` folder to the target machine (USB, shared drive, etc.)
2. Copy the model weight file (`aiviz11m.pt` or the `aiviz11n\\\_openvino\\\_model/` directory) alongside the project
3. Add the path-insert + alias shim shown in **Step 2** above to your entry-point script
4. No internet connection, pip, or virtual environment is required on the target machine — only the packages already installed (torch, opencv, numpy, openvino)

\---

## Package version

```python
from aiviz\\\_detection import \\\_\\\_version\\\_\\\_
print(\\\_\\\_version\\\_\\\_)  # 8.4.48
```

