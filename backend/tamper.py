from __future__ import annotations

from dataclasses import asdict, dataclass
import threading
import time
from typing import Callable

import cv2
import numpy as np


@dataclass(frozen=True)
class TamperSettings:
    patch_radius: int = 18
    search_radius: int = 45
    match_threshold: float = 0.58
    moved_distance_pixels: float = 10.0
    bad_point_ratio: float = 0.75
    tamper_confirm_frames: int = 8
    clear_confirm_frames: int = 15
    check_interval_seconds: float = 0.20

    def to_dict(self) -> dict:
        return asdict(self)


DEFAULT_TAMPER_SETTINGS = TamperSettings()


class TamperDetectionPipeline:
    """Template matching tamper detector based on saved fixed-point patches."""

    def __init__(
        self,
        camera_id: str,
        points_document: dict | list | None,
        settings: TamperSettings | dict | None,
        on_tamper: Callable[[str], None],
    ):
        self.camera_id = camera_id
        self._settings = normalize_settings(settings)
        self._on_tamper = on_tamper
        self._state_lock = threading.Lock()
        self._points_document: dict = {}
        self._points: list[dict] = []
        self._saved_width: int | None = None
        self._saved_height: int | None = None
        self._last_check_time = 0.0
        self._bad_frame_counter = 0
        self._good_frame_counter = 0
        self._bad_points = 0
        self._total_points = 0
        self._detected = False
        self._last_results: list[dict] = []
        self._pending_event: dict | None = None
        self.update_points_document(points_document)

    @property
    def detected(self) -> bool:
        return self._detected

    @property
    def check_every_frames(self) -> int:
        return 1

    @property
    def status(self) -> dict:
        with self._state_lock:
            if self._detected:
                text = "TAMPER DETECTED"
            elif not self._points:
                text = "SET POINTS"
            elif self._bad_frame_counter > 0:
                text = "VERIFYING"
            else:
                text = "CAMERA NORMAL"
            return {
                "status": text,
                "bad_points": self._bad_points,
                "total_points": self._total_points,
                "blocked": self._detected,
                "point_results": [dict(item) for item in self._last_results],
            }

    @property
    def visualization(self) -> dict:
        with self._state_lock:
            if self._last_results:
                results = [dict(item) for item in self._last_results]
            else:
                results = [
                    {
                        "id": point["id"],
                        "reference": [point["x"], point["y"]],
                        "current": [point["x"], point["y"]],
                        "score": 1.0,
                        "movement": 0.0,
                        "disturbed": False,
                    }
                    for point in self._points
                ]
            return {
                "detected": self._detected,
                "bad_points": self._bad_points,
                "total_points": self._total_points,
                "point_results": results,
            }

    @property
    def points_document(self) -> dict:
        with self._state_lock:
            return _serialize_points_document(self._points_document)

    @property
    def settings(self) -> TamperSettings:
        return self._settings

    def reset(self) -> None:
        with self._state_lock:
            self._pending_event = None
            self._bad_frame_counter = 0
            self._good_frame_counter = 0
            self._bad_points = 0
            self._total_points = len(self._points)
            self._detected = False
            self._last_results = []
            self._last_check_time = 0.0

    def cleanup(self) -> None:
        self.reset()

    def update_points_document(self, points_document: dict | list | None) -> None:
        document, points = normalize_points_document(points_document)
        with self._state_lock:
            self._points_document = document
            self._points = points
            self._saved_width = document.get("frame_width")
            self._saved_height = document.get("frame_height")
            self._total_points = len(points)
        self.reset()

    def update_settings(self, settings: TamperSettings | dict | None) -> None:
        settings = normalize_settings(settings)
        if settings != self._settings:
            self._settings = settings
            self.reset()

    def update_manual_points(self, points_document: dict | list | None) -> None:
        self.update_points_document(points_document)

    def has_tracking_region(self) -> bool:
        with self._state_lock:
            return len(self._points) >= 3

    def consume_last_event(self) -> dict | None:
        with self._state_lock:
            event = self._pending_event
            self._pending_event = None
        return event

    def process_frame(self, frame, frame_id: int | None = None) -> bool:
        if frame is None or frame.size == 0:
            return False
        if self._detected:
            return True

        now = time.time()
        if now - self._last_check_time < self._settings.check_interval_seconds:
            return False
        self._last_check_time = now

        with self._state_lock:
            points = list(self._points)
            saved_width = self._saved_width
            saved_height = self._saved_height

        if len(points) < 3:
            return False
        if saved_width and saved_height and (
            frame.shape[1] != saved_width or frame.shape[0] != saved_height
        ):
            return self._latch(
                "resolution changed - replot tamper points",
                {
                    "reason": "resolution changed",
                    "bad_points": len(points),
                    "total_points": len(points),
                },
            )

        try:
            gray = preprocess_gray(frame)
            bad_points = 0
            results = []
            for point in points:
                current_position, score, movement, disturbed = self._inspect_point(gray, point)
                if disturbed:
                    bad_points += 1
                results.append(
                    {
                        "id": point["id"],
                        "reference": [point["x"], point["y"]],
                        "current": [int(current_position[0]), int(current_position[1])],
                        "score": score,
                        "movement": movement,
                        "disturbed": disturbed,
                    }
                )

            total_points = len(points)
            bad_ratio = bad_points / max(total_points, 1)
            current_bad_frame = bad_ratio >= self._settings.bad_point_ratio

            with self._state_lock:
                self._bad_points = bad_points
                self._total_points = total_points
                self._last_results = results
                if current_bad_frame:
                    self._bad_frame_counter += 1
                    self._good_frame_counter = 0
                else:
                    self._good_frame_counter += 1
                    self._bad_frame_counter = 0
                should_latch = self._bad_frame_counter >= self._settings.tamper_confirm_frames

            if should_latch:
                reason = f"disturbed_points={bad_points}/{total_points}"
                return self._latch(
                    reason,
                    {
                        "reason": reason,
                        "bad_points": bad_points,
                        "total_points": total_points,
                        "bad_ratio": bad_ratio,
                        "point_results": results,
                    },
                )
            return False
        except Exception as exc:
            print(f"[Camera {self.camera_id}] Tamper check error: {exc}")
            return False

    def _inspect_point(self, gray_frame, point: dict):
        reference_x = int(point["x"])
        reference_y = int(point["y"])
        template = point["template"]
        template_height, template_width = template.shape[:2]
        frame_height, frame_width = gray_frame.shape[:2]
        anchor_x = int(point.get("anchor_x", template_width // 2))
        anchor_y = int(point.get("anchor_y", template_height // 2))

        left = max(0, reference_x - self._settings.search_radius - anchor_x)
        top = max(0, reference_y - self._settings.search_radius - anchor_y)
        right = min(frame_width, reference_x + self._settings.search_radius + (template_width - anchor_x))
        bottom = min(frame_height, reference_y + self._settings.search_radius + (template_height - anchor_y))
        search_region = gray_frame[top:bottom, left:right]

        if search_region.shape[0] < template_height or search_region.shape[1] < template_width:
            return (reference_x, reference_y), 0.0, 0.0, True

        result = cv2.matchTemplate(search_region, template, cv2.TM_CCOEFF_NORMED)
        _, maximum_score, _, maximum_location = cv2.minMaxLoc(result)
        matched_x = left + maximum_location[0] + anchor_x
        matched_y = top + maximum_location[1] + anchor_y
        movement_distance = float(np.hypot(matched_x - reference_x, matched_y - reference_y))
        disturbed = (
            float(maximum_score) < self._settings.match_threshold
            or movement_distance > self._settings.moved_distance_pixels
        )
        return (matched_x, matched_y), float(maximum_score), movement_distance, disturbed

    def _latch(self, reason: str, event_data: dict | None = None) -> bool:
        if not self._detected:
            self._detected = True
            with self._state_lock:
                self._pending_event = event_data or {"reason": reason}
            self._on_tamper(reason)
        return True


def create_tamper_detection_pipeline(
    camera_id: str,
    _roi_zones: list[dict],
    manual_points: dict | list | None,
    _mode: str,
    settings: TamperSettings | dict | None,
    on_tamper: Callable[[str], None],
) -> TamperDetectionPipeline:
    return TamperDetectionPipeline(camera_id, manual_points, settings, on_tamper)


def preprocess_gray(frame):
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return cv2.GaussianBlur(gray, (3, 3), 0)


def get_edge_safe_patch(gray_frame, x: int, y: int, radius: int):
    frame_h, frame_w = gray_frame.shape[:2]
    patch_size = radius * 2 + 1
    if frame_w < patch_size or frame_h < patch_size:
        raise ValueError(f"Frame is smaller than required patch size {patch_size}x{patch_size}.")

    x = int(np.clip(x, 0, frame_w - 1))
    y = int(np.clip(y, 0, frame_h - 1))
    left = max(0, min(x - radius, frame_w - patch_size))
    top = max(0, min(y - radius, frame_h - patch_size))
    right = left + patch_size
    bottom = top + patch_size
    patch = gray_frame[top:bottom, left:right].copy()
    return patch, x - left, y - top


def build_points_document(frame, clicked_points, settings: TamperSettings | dict | None = None) -> dict:
    settings = normalize_settings(settings)
    gray = preprocess_gray(frame)
    frame_h, frame_w = gray.shape[:2]
    valid_points = []

    for point_number, point in enumerate(clicked_points or [], start=1):
        try:
            x, y = point[:2]
            x = float(x)
            y = float(y)
            if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0:
                x *= frame_w
                y *= frame_h
            x = int(round(x))
            y = int(round(y))
        except Exception:
            continue
        if not (0 <= x < frame_w and 0 <= y < frame_h):
            continue
        patch, anchor_x, anchor_y = get_edge_safe_patch(gray, x, y, settings.patch_radius)
        valid_points.append(
            {
                "id": point_number,
                "x": x,
                "y": y,
                "anchor_x": int(anchor_x),
                "anchor_y": int(anchor_y),
                "template": patch.tolist(),
            }
        )

    if len(valid_points) < 3:
        raise ValueError("Select at least 3 valid tamper points.")

    return {
        "frame_width": int(frame.shape[1]),
        "frame_height": int(frame.shape[0]),
        "edge_safe_templates": True,
        "points": valid_points,
    }


def normalize_settings(settings: TamperSettings | dict | None) -> TamperSettings:
    if isinstance(settings, TamperSettings):
        return settings
    data = settings if isinstance(settings, dict) else {}
    default = DEFAULT_TAMPER_SETTINGS
    return TamperSettings(
        patch_radius=max(1, int(data.get("patch_radius", default.patch_radius))),
        search_radius=max(1, int(data.get("search_radius", default.search_radius))),
        match_threshold=float(data.get("match_threshold", default.match_threshold)),
        moved_distance_pixels=float(data.get("moved_distance_pixels", default.moved_distance_pixels)),
        bad_point_ratio=min(1.0, max(0.0, float(data.get("bad_point_ratio", default.bad_point_ratio)))),
        tamper_confirm_frames=max(1, int(data.get("tamper_confirm_frames", default.tamper_confirm_frames))),
        clear_confirm_frames=max(1, int(data.get("clear_confirm_frames", default.clear_confirm_frames))),
        check_interval_seconds=max(0.01, float(data.get("check_interval_seconds", default.check_interval_seconds))),
    )


def normalize_points_document(points_document: dict | list | None) -> tuple[dict, list[dict]]:
    if isinstance(points_document, dict):
        document = dict(points_document)
        raw_points = document.get("points") or []
    else:
        document = {}
        raw_points = points_document or []

    loaded_points = []
    for idx, item in enumerate(raw_points, start=1):
        if isinstance(item, dict):
            try:
                template = np.array(item["template"], dtype=np.uint8)
                if template.ndim != 2:
                    continue
                loaded_points.append(
                    {
                        "id": int(item.get("id", idx)),
                        "x": int(round(float(item["x"]))),
                        "y": int(round(float(item["y"]))),
                        "anchor_x": int(item.get("anchor_x", template.shape[1] // 2)),
                        "anchor_y": int(item.get("anchor_y", template.shape[0] // 2)),
                        "template": template,
                    }
                )
            except Exception:
                continue

    return document, loaded_points


def points_for_frontend(points_document: dict | list | None) -> list[list[float]]:
    document, points = normalize_points_document(points_document)
    frame_w = float(document.get("frame_width") or 0)
    frame_h = float(document.get("frame_height") or 0)
    coords = []
    for point in points:
        x = float(point["x"])
        y = float(point["y"])
        if frame_w > 0 and frame_h > 0:
            coords.append([x / frame_w, y / frame_h])
        else:
            coords.append([x, y])
    return coords


def _serialize_points_document(document: dict | list | None) -> dict:
    if not isinstance(document, dict):
        return {}
    return dict(document)
