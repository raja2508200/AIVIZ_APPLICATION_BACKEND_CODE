import uuid
import time
import os
import threading
import numpy as np
import cv2
import torch
from aiviz_runtime import setup_aiviz_detection
from config import Config



import torch
print("torch.cuda.is_available():", torch.cuda.is_available())
print("torch.cuda.device_count():", torch.cuda.device_count())
if torch.cuda.is_available():
    print("GPU name:", torch.cuda.get_device_name(0))

# â”€â”€ CPU-only mode â€” GPU use is strictly prohibited â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# # Hide all NVIDIA/CUDA devices so PyTorch cannot see or use them
# os.environ["CUDA_VISIBLE_DEVICES"] = ""
# # # Force Intel OpenVINO to target CPU only
# os.environ["OPENVINO_DEVICE"] = "CPU"
_logical_cores = os.cpu_count() or 4
_inference_threads = str(max(2, _logical_cores // 2))
# os.environ.setdefault("OMP_NUM_THREADS", _inference_threads)          # OpenMP (used by OpenVINO)
# os.environ.setdefault("MKL_NUM_THREADS", _inference_threads)          # Intel MKL fallback
# os.environ.setdefault("OPENVINO_CPU_THREADS_NUM", _inference_threads) # OpenVINO direct hint
# print(f"[Detector] CPU-only mode enforced â€” all GPU devices hidden")
# print(f"[Detector] Inference thread cap: {_inference_threads} (of {_logical_cores} logical cores)")

try:
    _aiviz_bundle = setup_aiviz_detection()
    print(f"[Detector] AIViz detection bundle: {_aiviz_bundle}")
    from aiviz_detection import AIViz as AIVizModel

    # Configure PyTorch 2.6+ to allow AIViz model weights as safe globals
    try:
        from aiviz_detection.nn.tasks import DetectionModel, BaseModel
        torch.serialization.add_safe_globals([DetectionModel, BaseModel])
    except Exception as e:
        print(f"[Detector] Safe globals configuration: {e}")

    # ── Human-detection model singleton ──────────────────────────────────────────
    # _model_device is set once at load time and reused for every predict() call.
    # .pt  → GPU (CUDA) if available, else CPU
    # dir/xml → OpenVINO CPU (not thread-safe → serialised via _inference_lock)
    _model = None
    _model_device = "cpu"
    _model_lock = threading.Lock()
    _inference_lock = threading.Lock()  # Serialise predict() — OpenVINO is single-threaded

    def _get_model():
        global _model, _model_device
        if _model is None:
            with _model_lock:
                if _model is None:
                    model_path = Config.AIVIZ_MODEL
                    if not os.path.exists(model_path):
                        raise FileNotFoundError(
                            f"[Detector] Model not found at '{model_path}'. "
                            f"Set AIVIZ_MODEL in .env to a .pt file (GPU) or an OpenVINO model directory (CPU)."
                        )
                    _model = AIVizModel(model_path, task="detect")
                    if model_path.endswith(".pt"):
                        _model_device = "cuda" if torch.cuda.is_available() else "cpu"
                        print(f"[Detector] Human model loaded: {model_path}  device={_model_device} (GPU/PyTorch)")
                    else:
                        _model_device = "cpu"
                        print(f"[Detector] Human model loaded: {model_path}  device=cpu (OpenVINO)")
        return _model, _model_device

except ImportError as e:
    print(f"[Detector] aiviz_detection not found - detection disabled: {e}")
    _inference_lock = threading.Lock()
    _get_model = lambda: (None, "cpu")


PERSON_CLASS_ID = 0


def detect_humans(frame, roi_polygon=None, confidence=None):
    if confidence is None:
        confidence = Config.HUMAN_DETECTION_CONFIDENCE

    model, device = _get_model()

    if model is None:
        return [], frame, 0

    if frame is None or frame.size == 0:
        return [], frame, 0

    with _inference_lock:
        results = model.predict(frame, conf=confidence, iou=Config.HUMAN_IOU_THRESHOLD,
                                classes=[PERSON_CLASS_ID],
                                verbose=False, imgsz=640, device=device)

    detections = []
    annotated = frame.copy()

    # Prepare ROI polygon for configured bounding-box point filtering if needed
    roi_pts = None
    if roi_polygon is not None and len(roi_polygon) >= 3:
        roi_pts = np.array(roi_polygon, dtype=np.float32).reshape((-1, 1, 2))
        # Draw ROI on annotated frame
        cv2.polylines(annotated, [roi_pts.astype(np.int32)], True, (0, 255, 255), 2)

    for r in results:
        if r.boxes is None or len(r.boxes) == 0:
            continue
            
        for box in r.boxes:
            x1, y1, x2, y2 = map(int, box.xyxy[0].tolist())
            conf = float(box.conf[0])

            if roi_polygon is not None and len(roi_polygon) >= 3:
                center_x = (x1 + x2) / 2.0
                anchor_points = {
                    "top": (center_x, float(y1)),
                    "center": (center_x, (y1 + y2) / 2.0),
                    "bottom": (center_x, float(y2)),
                }
                anchor_point = anchor_points[Config.ROI_DETECTION_POINT]
                if roi_pts is not None and cv2.pointPolygonTest(roi_pts, anchor_point, False) < 0:
                    continue

            detections.append({
                "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                "confidence": round(conf, 3)
            })
            # Draw bounding box
            cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 255, 0), 3)


            # frame1 = annotated.copy()
            
         
            
            # Draw label with background
            label = "Person"
            # (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
            # cv2.rectangle(annotated, (x1, y1 - th - 10), (x1 + tw + 10, y1), (0, 255, 0), -1)
            cv2.putText(annotated, label, (x1 + 5, y1 - 5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2)
            


    
    

    return detections, annotated, len(detections)
