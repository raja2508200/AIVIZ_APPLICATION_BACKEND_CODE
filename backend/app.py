"""app.py — FastAPI backend for the Human Detection System.

This replaces the previous Flask + Flask-SocketIO implementation.  The MJPEG
stream is now served from a single shared endpoint (one producer per camera,
many consumers reading the same cached bytes).
"""
from __future__ import annotations

import asyncio
import base64
import csv
import io
import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta
from urllib.parse import quote

import cv2
import numpy as np
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse, JSONResponse, Response, StreamingResponse,
)

from config import Config, get_base_dir
from database import close_db, get_db, init_db, row_to_camera
from camera_manager import camera_manager, set_image_log, jpeg_encode, set_event_loop
from tamper import build_points_document, normalize_settings, points_for_frontend
from auth import (
    check_password, ensure_default_admin, generate_token,
    get_current_user, hash_password, require_admin,
)
from data_retention import start_retention_scheduler, stop_retention_scheduler
from plc_manager import plc_manager

# (MediaMTX / FFmpeg push is managed inside camera_manager — no per-request state needed here)


app = FastAPI(title="Human Detection System")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)


@app.get("/api/health")
async def api_health():
    """Readiness endpoint used by the desktop launcher."""
    return {
        "ok": True,
        "service": "backend",
        "frontend_dist": _FRONTEND_DIST,
        "frontend_available": os.path.isdir(_FRONTEND_DIST),
    }


@app.get("/runtime-config.js")
async def runtime_config_js(request: Request):
    """Expose runtime ports from .env to the already-built frontend."""
    host = request.url.hostname or "localhost"
    stream_port = Config.HUMAN_DETECTION_STREAM_PORT
    config = {
        "apiBaseUrl": "/api",
        "backendPort": Config.HUMAN_DETECTION_PORT,
        "streamPort": stream_port,
        "streamBaseUrl": f"{request.url.scheme}://{host}:{stream_port}",
    }
    return Response(
        content=f"window.__HUMAN_DETECTION_CONFIG__ = {json.dumps(config)};",
        media_type="application/javascript",
        headers={"Cache-Control": "no-store"},
    )


# ===========================================================================
# Helpers
# ===========================================================================

async def get_json(request: Request) -> dict:
    """Safely parse a JSON request body, returning {} on missing/invalid input."""
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def db_error() -> HTTPException:
    return HTTPException(status_code=503, detail="Database unavailable")


def _normalize_points(points) -> list[list[float]]:
    normalized = []
    for point in points or []:
        try:
            x, y = point[:2]
            normalized.append([float(x), float(y)])
        except Exception:
            continue
    return normalized


def _normalize_tamper_settings(settings) -> dict:
    base = dict(Config.TAMPER_DEFAULT_SETTINGS)
    if isinstance(settings, dict):
        base.update(settings)
    return normalize_settings(base).to_dict()


def _decode_reference_frame(value):
    if not value:
        return None
    if not isinstance(value, str):
        raise HTTPException(400, "reference_frame must be a JPEG/PNG data URL")
    payload = value
    if "," in payload:
        header, payload = payload.split(",", 1)
        if "base64" not in header.lower():
            raise HTTPException(400, "reference_frame must be base64 encoded")
    try:
        raw = base64.b64decode(payload, validate=True)
        arr = np.frombuffer(raw, dtype=np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    except Exception:
        frame = None
    if frame is None:
        raise HTTPException(400, "Invalid reference_frame image")
    return frame


# ===========================================================================
# Auth routes
# ===========================================================================

@app.post("/api/auth/login")
async def login(request: Request):
    data = await get_json(request)
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    if not username or not password:
        raise HTTPException(400, "Username and password required")
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM users WHERE username = %s", (username,))
        user = cur.fetchone()
    if not user or not check_password(password, user["password"]):
        raise HTTPException(401, "Invalid credentials")
    token = generate_token(user)
    return {
        "token": token,
        "user": {
            "username": user["username"],
            "emp_name": user.get("emp_name", ""),
            "access_type": user.get("access_type", "user"),
        }
    }


@app.get("/api/auth/me")
async def me(user: dict = Depends(get_current_user)):
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT username, emp_name, emp_id, designation, access_type FROM users WHERE username = %s",
            (user["username"],),
        )
        row = cur.fetchone()
    return row or {}


# ===========================================================================
# User management
# ===========================================================================

@app.get("/api/users")
async def list_users(_: dict = Depends(require_admin)):
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT username, emp_name, emp_id, designation, access_type FROM users")
        return cur.fetchall()


@app.post("/api/users", status_code=201)
async def create_user(request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    required = ["emp_name", "emp_id", "designation", "username", "password", "access_type"]
    missing = [f for f in required if not data.get(f)]
    if missing:
        raise HTTPException(400, f"Missing fields: {', '.join(missing)}")
    if data["access_type"] not in ("admin", "user"):
        raise HTTPException(400, "access_type must be admin or user")
    ctx = get_db()
    if ctx is None:
        raise db_error()
    try:
        with ctx as conn:
            cur = conn.cursor()
            cur.execute(
                """INSERT INTO users (emp_name, emp_id, designation, username, password, access_type)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (data["emp_name"], data["emp_id"], data["designation"],
                 data["username"], hash_password(data["password"]), data["access_type"]),
            )
            conn.commit()
    except Exception as e:
        if "Duplicate" in str(e) or "1062" in str(e) or "UNIQUE" in str(e).upper():
            raise HTTPException(409, "Username already exists")
        raise HTTPException(500, str(e))
    return {"message": "User created"}


@app.put("/api/users/{username}")
async def update_user(username: str, request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    sets, vals = [], []
    for field in ["emp_name", "emp_id", "designation", "access_type"]:
        if field in data:
            sets.append(f"{field} = %s")
            vals.append(data[field])
    if data.get("password"):
        sets.append("password = %s")
        vals.append(hash_password(data["password"]))
    if not sets:
        raise HTTPException(400, "No fields to update")
    vals.append(username)
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor()
        cur.execute(f"UPDATE users SET {', '.join(sets)} WHERE username = %s", vals)
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "User not found")
    return {"message": "User updated"}


@app.delete("/api/users/{username}")
async def delete_user(username: str, _: dict = Depends(require_admin)):
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM users WHERE username = %s", (username,))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "User not found")
    return {"message": "User deleted"}


# ===========================================================================
# Camera CRUD
# ===========================================================================

def _build_rtsp_url(data: dict) -> str:
    ip = data.get("ip_address", "")
    username = data.get("cam_username", "admin")
    password = data.get("cam_password", "")
    stream = data.get("stream", "1")
    port = "554"
    camera_model = data.get("camera_model", "generic")
    camera_name = data.get("name") or ""
    if not ip:
        return ""
    enc_user = quote(username, safe='')
    enc_pwd = quote(password, safe='')
    if username and password:
        creds = f"{enc_user}:{enc_pwd}@"
    elif username:
        creds = f"{enc_user}@"
    else:
        creds = ""
    host = f"{ip}:{port}"
    if "honeywell" in camera_name:
        return f"rtsp://{creds}{host}/live1s1.sdp"
    if camera_model == "wipro":
        return f"rtsp://{creds}{host}/video/live?channel={stream}&subtype=1&unicast=true&proto=Onvif"
    stream_path = f"10{stream}"
    return f"rtsp://{creds}{host}/streaming/channels/{stream_path}"


@app.get("/api/cameras")
async def list_cameras(_: dict = Depends(get_current_user)):
    # Both get_all_info() and the DB SELECT run in a thread so the event loop
    # is never blocked.  get_all_info() calls get_info() → plc_manager.is_connected()
    # which acquires conn._lock; when the PLC is unreachable that lock can be held
    # for up to 0.5 s (TCP connect timeout) per camera — enough to starve the loop.
    def _query():
        info = camera_manager.get_all_info()  # may wait on PLC conn._lock — safe in thread
        ctx = get_db()
        if ctx is None:
            return None, info
        with ctx as conn:
            cur = conn.cursor(dictionary=True)
            cur.execute("SELECT * FROM cameras")
            cameras = [row_to_camera(c) for c in cur.fetchall()]
        return cameras, info

    try:
        result_pair = await asyncio.to_thread(_query)
    except RuntimeError as exc:
        if "shutdown" in str(exc).lower():
            raise HTTPException(status_code=503, detail="Server is shutting down")
        raise
    if result_pair[0] is None:
        raise db_error()
    cameras, info = result_pair

    cam_map = {c["camera_id"]: c for c in cameras}
    result = []
    for ci in info:
        doc = cam_map.get(ci["camera_id"], {})
        if "cam_password" in doc:
            result.append({**doc, **ci, "cam_password": "***"})
        else:
            result.append({**doc, **ci})
    return result


@app.post("/api/cameras", status_code=201)
async def add_camera(request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    if not data.get("name"):
        raise HTTPException(400, "Camera name required")
    if not data.get("ip_address"):
        raise HTTPException(400, "IP address required")

    camera_id = data.get("camera_id") or str(uuid.uuid4())[:8]
    rtsp_url = _build_rtsp_url(data)
    roi_detection_point = str(data.get("roi_detection_point", Config.ROI_DETECTION_POINT)).strip().lower()
    if roi_detection_point not in {"top", "center", "bottom"}:
        raise HTTPException(400, "ROI detection point must be top, center, or bottom")

    cam_doc = {
        "camera_id": camera_id,
        "name": data["name"],
        "ip_address": data.get("ip_address", ""),
        "port": "554",
        "cam_username": data.get("cam_username", "admin"),
        "cam_password": data.get("cam_password", ""),
        "stream": data.get("stream", "1"),
        "camera_type": data.get("camera_type", "IP"),
        "camera_model": data.get("camera_model", "generic"),
        "bay_name": data.get("bay_name", ""),
        "plc_address": data.get("plc_address", ""),
        "hd_alert_address": data.get("hd_alert_address", ""),
        "alarm_alert_address": data.get("alarm_alert_address", ""),
        "camera_disconnection_alert": data.get("camera_disconnection_alert", ""),
        "tamper_alert_address": data.get("tamper_alert_address", ""),
        "rtsp_url": rtsp_url,
        "roi_polygon": data.get("roi_polygon", None),
        "roi_detection_point": roi_detection_point,
        "detection_enabled": data.get("detection_enabled", True),
        "tamper_detection_enabled": data.get("tamper_detection_enabled", Config.TAMPER_DETECTION_ENABLED),
        "tamper_manual_points": {},
        "tamper_settings": _normalize_tamper_settings(data.get("tamper_settings")),
    }

    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT name, camera_id FROM cameras WHERE ip_address=%s AND port=%s",
            (cam_doc["ip_address"], "554")
        )
        duplicate = cur.fetchone()
    if duplicate:
        dup_name = duplicate.get("name", duplicate.get("camera_id", "unknown"))
        raise HTTPException(409, f"Duplicate camera: '{dup_name}' already uses {cam_doc['ip_address']}:554")

    try:
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(
                """INSERT INTO cameras
                   (camera_id, name, ip_address, port, cam_username, cam_password,
                    stream, camera_type, camera_model, bay_name, plc_address,
                    hd_alert_address, alarm_alert_address, camera_disconnection_alert, tamper_alert_address, rtsp_url,
                     roi_polygon, roi_detection_point, detection_enabled, tamper_detection_enabled,
                     tamper_manual_points, tamper_settings)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    cam_doc["camera_id"], cam_doc["name"], cam_doc["ip_address"],
                    cam_doc["port"], cam_doc["cam_username"], cam_doc["cam_password"],
                    cam_doc["stream"], cam_doc["camera_type"], cam_doc["camera_model"],
                    cam_doc["bay_name"], cam_doc["plc_address"], cam_doc["hd_alert_address"],
                    cam_doc["alarm_alert_address"], cam_doc["camera_disconnection_alert"],
                    cam_doc["tamper_alert_address"],
                    cam_doc["rtsp_url"],
                    json.dumps(cam_doc["roi_polygon"]) if cam_doc["roi_polygon"] else None,
                    cam_doc["roi_detection_point"],
                    1 if cam_doc["detection_enabled"] else 0,
                    1 if cam_doc["tamper_detection_enabled"] else 0,
                    None,
                    json.dumps(cam_doc["tamper_settings"]),
                )
            )
            conn.commit()
    except Exception as e:
        raise HTTPException(500, f"Failed to save: {e}")

    try:
        camera_manager.add_camera(cam_doc)
    except Exception as e:
        ctx2 = get_db()
        if ctx2:
            with ctx2 as conn2:
                cur2 = conn2.cursor()
                cur2.execute("DELETE FROM cameras WHERE camera_id = %s", (camera_id,))
                conn2.commit()
        raise HTTPException(500, str(e))

    return cam_doc


@app.get("/api/cameras/{camera_id}")
async def get_camera(camera_id: str, _: dict = Depends(require_admin)):
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM cameras WHERE camera_id = %s", (camera_id,))
        doc = cur.fetchone()
    if not doc:
        raise HTTPException(404, "Camera not found")
    cam = row_to_camera(doc)
    ct = camera_manager.get_camera(camera_id)
    if ct:
        cam = {**cam, **ct.get_info()}
    return cam


@app.put("/api/cameras/{camera_id}")
async def update_camera(camera_id: str, request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    if "roi_detection_point" in data:
        point = str(data["roi_detection_point"]).strip().lower()
        if point not in {"top", "center", "bottom"}:
            raise HTTPException(400, "ROI detection point must be top, center, or bottom")
        data["roi_detection_point"] = point
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM cameras WHERE camera_id = %s", (camera_id,))
        existing_doc = cur.fetchone()
    if not existing_doc:
        raise HTTPException(404, "Camera not found")
    existing = row_to_camera(existing_doc)

    sets, vals = [], []
    for field in ["name", "ip_address", "port", "cam_username", "stream",
                  "camera_type", "camera_model", "bay_name", "plc_address",
                  "hd_alert_address", "alarm_alert_address", "camera_disconnection_alert",
                  "tamper_alert_address", "detection_enabled",
                  "tamper_detection_enabled", "roi_detection_point"]:
        if field in data:
            sets.append(f"{field} = %s")
            vals.append(data[field])
    if "tamper_settings" in data:
        sets.append("tamper_settings = %s")
        vals.append(json.dumps(_normalize_tamper_settings(data.get("tamper_settings"))))
    if data.get("cam_password"):
        sets.append("cam_password = %s")
        vals.append(data["cam_password"])

    update_dict = dict(zip([s.split(" = ")[0] for s in sets], vals))
    if any(f in update_dict for f in ["name", "ip_address", "port", "cam_username", "cam_password", "stream", "camera_model"]):
        merged = {**existing, **update_dict}
        new_rtsp = _build_rtsp_url(merged)
        sets.append("rtsp_url = %s")
        vals.append(new_rtsp)

    if sets:
        vals.append(camera_id)
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(f"UPDATE cameras SET {', '.join(sets)} WHERE camera_id = %s", vals)
            conn.commit()

    with get_db() as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM cameras WHERE camera_id = %s", (camera_id,))
        updated = row_to_camera(cur.fetchone())
    camera_manager.update_camera(camera_id, updated)
    return updated


@app.delete("/api/cameras/{camera_id}")
async def delete_camera(camera_id: str, _: dict = Depends(require_admin)):
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM cameras WHERE camera_id = %s", (camera_id,))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "Camera not found")
    camera_manager.remove_camera(camera_id)
    return {"message": "Camera deleted"}


# ===========================================================================
# PLC / Modbus
# ===========================================================================

@app.post("/api/plc/test")
async def test_plc(request: Request, _: dict = Depends(require_admin)):
    from plc_manager import plc_manager, MODBUS_AVAILABLE
    data = await get_json(request)
    plc_address = (data.get("plc_address") or "").strip()
    coil = data.get("coil")
    pulse = bool(data.get("pulse", False))

    if not MODBUS_AVAILABLE:
        raise HTTPException(503, "pyModbusTCP not installed on server")
    if not plc_address:
        raise HTTPException(400, "plc_address required")
    if coil is None:
        raise HTTPException(400, "coil address required")
    try:
        coil_int = int(coil)
    except (ValueError, TypeError):
        raise HTTPException(400, "coil must be an integer")

    if pulse:
        on_ok = plc_manager.signal_on(plc_address, coil_int)
        if not on_ok:
            return JSONResponse(
                {"ok": False, "error": f"Could not connect or write coil {coil_int} ON to {plc_address}"},
                status_code=502,
            )
        await asyncio.sleep(1)
        off_ok = plc_manager.signal_off(plc_address, coil_int)
        return {
            "ok": off_ok,
            "message": f"Pulsed coil {coil_int} ON→OFF on {plc_address}",
            "connected": plc_manager.is_connected(plc_address),
        }
    ok = plc_manager.signal_on(plc_address, coil_int)
    return JSONResponse(
        {
            "ok": ok,
            "message": f"Write coil {coil_int} ON to {plc_address} {'succeeded' if ok else 'failed'}",
            "connected": plc_manager.is_connected(plc_address),
        },
        status_code=200 if ok else 502,
    )


@app.get("/api/plc/heartbeat-config")
async def get_plc_heartbeat_config(_: dict = Depends(require_admin)):
    coil_raw = (os.getenv("HEARTBEAT_COIL") or os.getenv("HEARTBEAT_COIL_ADDRESS") or "").strip()
    coil = None
    if coil_raw:
        try:
            coil = int(coil_raw)
        except ValueError:
            coil = None
    def _env_int_safe(name: str, default: int) -> int:
        try:
            return int(os.getenv(name, str(default)))
        except (TypeError, ValueError):
            return default
    def _env_bool_safe(name: str, default: bool) -> bool:
        value = os.getenv(name)
        if value is None or not value.strip():
            return default
        normalized = value.strip().lower()
        if normalized in ("1", "true", "yes", "on", "high"):
            return True
        if normalized in ("0", "false", "no", "off", "low"):
            return False
        return default
    return {
        "plc_ip": (os.getenv("PLC_IP") or "").strip(),
        "plc_port": _env_int_safe("PLC_PORT", 502),
        "heartbeat_register": _env_int_safe("HEARTBEAT_REGISTER", 4608),
        "heartbeat_value": _env_int_safe("HEARTBEAT_VALUE", 2),
        "heartbeat_coil": coil,
        "heartbeat_coil_value": _env_bool_safe("HEARTBEAT_COIL_VALUE", True),
    }


@app.post("/api/cameras/preview-url")
async def preview_rtsp_url(request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    if not data.get("ip_address"):
        raise HTTPException(400, "IP address required")
    rtsp_url = _build_rtsp_url(data)
    masked_url = rtsp_url
    if '@' in rtsp_url and ':' in rtsp_url:
        try:
            protocol, rest = rtsp_url.split('://', 1)
            creds, host_path = rest.split('@', 1)
            user, _pwd = creds.split(':', 1)
            masked_url = f"{protocol}://{user}:****@{host_path}"
        except Exception:
            pass
    return {
        "rtsp_url": masked_url,
        "full_url_length": len(rtsp_url),
        "has_credentials": '@' in rtsp_url,
    }


@app.post("/api/cameras/{camera_id}/validate")
async def validate_camera(camera_id: str, request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    rtsp_url = _build_rtsp_url(data) if data.get("ip_address") else None
    if not rtsp_url:
        ctx2 = get_db()
        if ctx2:
            with ctx2 as conn2:
                cur2 = conn2.cursor(dictionary=True)
                cur2.execute("SELECT rtsp_url FROM cameras WHERE camera_id = %s", (camera_id,))
                row = cur2.fetchone()
            if row:
                rtsp_url = row.get("rtsp_url", "")
    if not rtsp_url:
        raise HTTPException(400, "No RTSP URL")
    cap = cv2.VideoCapture(rtsp_url)
    try:
        if cap.isOpened():
            ret, _f = cap.read()
            if ret:
                return {"valid": True}
        raise HTTPException(400, "Cannot read from stream")
    finally:
        cap.release()


# ===========================================================================
# Streaming  (single shared MJPEG endpoint)
# ===========================================================================

def _make_no_signal_bytes() -> bytes:
    blank = np.zeros((480, 640, 3), dtype=np.uint8)
    cv2.putText(blank, "No Signal", (200, 240),
                cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 2)
    return jpeg_encode(blank, quality=60) or b""


_NO_SIGNAL_BYTES = _make_no_signal_bytes()

# Pre-built MJPEG boundary header — avoids per-frame bytes construction.
_MJPEG_PART_HEADER = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
_MJPEG_PART_TAIL   = b"\r\n"


async def _mjpeg_generator(camera_id: str):
    """Event-swap MJPEG generator — zero-queue, always-latest-frame design.

    Architecture
    ------------
    Each client holds a reference to ``broadcaster._frame_ready`` (an asyncio.Event).
    When the camera thread publishes a new frame:
      1. ``_latest`` is updated with the new bytes.
      2. A fresh Event is stored as ``_frame_ready``.
      3. The OLD Event is set — all waiting coroutines wake simultaneously.

    Each client then reads ``_latest`` directly (same object, zero copy) and
    immediately waits on the new Event.  Slow clients skip frames; there is no
    queue and therefore no backlog — latency is bounded to one frame period.
    """
    ct = None
    try:
        while True:
            new_ct = camera_manager.get_camera(camera_id)

            if new_ct is None or not new_ct._running:
                yield _MJPEG_PART_HEADER + _NO_SIGNAL_BYTES + _MJPEG_PART_TAIL
                await asyncio.sleep(0.5)
                ct = None
                continue

            ct = new_ct
            broadcaster = ct.broadcaster

            # Send the current latest frame immediately (no wait on connect).
            frame = broadcaster.get_latest()
            if frame:
                yield _MJPEG_PART_HEADER + frame + _MJPEG_PART_TAIL

            # Wait for the next frame via event-swap pulse.
            event = broadcaster._frame_ready
            try:
                await asyncio.wait_for(event.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                continue  # re-check camera status

            frame = broadcaster._latest
            if frame:
                yield _MJPEG_PART_HEADER + frame + _MJPEG_PART_TAIL

    finally:
        pass  # no subscriber queues to clean up

@app.get("/api/stream/{camera_id}")
async def stream(camera_id: str):
    return StreamingResponse(
        _mjpeg_generator(camera_id),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
            "Access-Control-Allow-Origin": "*",
            "X-Accel-Buffering": "no",
        },
    )


# ===========================================================================
# Dedicated MJPEG stream server
# ===========================================================================
# Browsers enforce a 6-connection-per-host (scheme+host+port) limit for
# HTTP/1.1.  With 6 cameras displayed simultaneously, all 6 connections to
# the API port are permanently occupied by MJPEG streams, leaving zero slots
# for API calls (ROI save, delete camera, analytics, etc.) — they queue
# forever and the UI hangs.
#
# Serving MJPEG on HUMAN_DETECTION_STREAM_PORT gives streams their own connection pool.
# HUMAN_DETECTION_PORT handles API/REST traffic, which remains responsive at all times.
#
# The generator below uses threading.Condition-based waiting (broadcaster
# .wait_for_next) so it is compatible with a second asyncio event loop running
# in a separate thread (asyncio.Event is per-loop; threading.Condition is not).
# ---------------------------------------------------------------------------

from fastapi import FastAPI as _FastAPI  # alias to avoid name collision

stream_app = _FastAPI(title="MJPEG Stream Server")

_MJPEG_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
    "Access-Control-Allow-Origin": "*",
    "X-Accel-Buffering": "no",
}


@stream_app.get("/api/health")
async def stream_health():
    """Readiness endpoint used by the desktop launcher."""
    return {"ok": True, "service": "stream"}


async def _mjpeg_generator_ts(camera_id: str, request: Request):
    """Cross-event-loop-safe MJPEG generator with active disconnect detection.

    Checks request.is_disconnected() at the top of every loop iteration so
    the server-side connection is released quickly after the browser closes
    the <img> element.  Without this, browsers count the half-open TCP
    connection against their 6-connection-per-origin limit, blocking new
    connections until the server eventually times out (up to 1 s per frame).
    """
    last_gen: int = -1
    while True:
        # Exit immediately when the browser has closed the connection so the
        # connection slot is freed before the next yield cycle.
        if await request.is_disconnected():
            return

        ct = camera_manager.get_camera(camera_id)
        if ct is None or not ct._running:
            yield _MJPEG_PART_HEADER + _NO_SIGNAL_BYTES + _MJPEG_PART_TAIL
            await asyncio.sleep(0.5)
            last_gen = -1
            continue

        # Block in a worker thread — never stalls the stream server's event loop.
        # Shorter timeout (0.3 s vs 1.0 s) means the disconnect check above runs
        # more frequently, so connection slots are freed faster after client close.
        try:
            frame, last_gen = await asyncio.to_thread(
                ct.broadcaster.wait_for_next, last_gen, 0.3
            )
        except (RuntimeError, asyncio.CancelledError):
            # Executor shut down OR task cancelled during graceful exit.
            return
        if frame:
            yield _MJPEG_PART_HEADER + frame + _MJPEG_PART_TAIL


@stream_app.get("/stream/{camera_id}")
async def stream_camera(camera_id: str, request: Request):
    return StreamingResponse(
        _mjpeg_generator_ts(camera_id, request),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers=_MJPEG_HEADERS,
    )


@stream_app.options("/stream/{camera_id}")
async def stream_cors_preflight(camera_id: str):
    return Response(
        status_code=204,
        headers={
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, OPTIONS",
            "Access-Control-Allow-Headers": "*",
        },
    )


@app.get("/api/stream/{camera_id}/snapshot")
async def snapshot(camera_id: str):
    ct = camera_manager.get_camera(camera_id)
    frame_bytes: bytes | None = None
    if ct is not None:
        frame_bytes = ct.broadcaster.get_latest() or ct.get_frame_bytes()
    if frame_bytes is None:
        frame_bytes = _NO_SIGNAL_BYTES
    return Response(
        content=frame_bytes,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "Access-Control-Allow-Origin": "*",
        },
    )


@app.get("/api/stream/{camera_id}/raw_snapshot")
async def raw_snapshot(camera_id: str):
    ct = camera_manager.get_camera(camera_id)
    img_bytes: bytes | None = None
    if ct is not None:
        frame = ct.get_raw_frame()
        if frame is not None:
            img_bytes = jpeg_encode(frame, quality=85)
        if img_bytes is None:
            img_bytes = ct.broadcaster.get_latest() or ct.get_frame_bytes()
    if img_bytes is None:
        img_bytes = _NO_SIGNAL_BYTES
    return Response(
        content=img_bytes,
        media_type="image/jpeg",
        headers={
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )




# ===========================================================================
# ROI (multi-zone)
# ===========================================================================

@app.get("/api/roi/{camera_id}")
async def get_roi(camera_id: str, _: dict = Depends(get_current_user)):
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM cameras WHERE camera_id = %s", (camera_id,))
        doc = cur.fetchone()
    if not doc:
        raise HTTPException(404, "Camera not found")
    cam = row_to_camera(doc)
    roi_zones = cam.get("roi_zones") or []
    if not roi_zones:
        poly = cam.get("roi_polygon")
        if poly and len(poly) >= 3:
            roi_zones = [{"roi_id": "roi_1", "name": "ROI_1", "polygon": poly, "threshold": 1}]
    return {"roi_zones": roi_zones}


@app.post("/api/roi/{camera_id}/zones", status_code=201)
async def add_roi_zone(camera_id: str, request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    polygon = data.get("polygon")
    if not polygon or not isinstance(polygon, list) or len(polygon) < 3:
        raise HTTPException(400, "polygon must be a list of at least 3 [x,y] points")
    threshold = max(1, int(data.get("threshold", 1)))
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM cameras WHERE camera_id = %s", (camera_id,))
        doc = cur.fetchone()
    if not doc:
        raise HTTPException(404, "Camera not found")
    cam = row_to_camera(doc)
    existing_zones = cam.get("roi_zones") or []
    roi_id = data.get("roi_id") or f"roi_{len(existing_zones) + 1}_{uuid.uuid4().hex[:4]}"
    cam_name = cam.get("name", camera_id)
    roi_name = data.get("name") or f"{cam_name}_{roi_id.upper()}"
    new_zone = {"roi_id": roi_id, "name": roi_name, "polygon": polygon, "threshold": threshold}
    existing_zones.append(new_zone)
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE cameras SET roi_zones = %s WHERE camera_id = %s",
                    (json.dumps(existing_zones), camera_id))
        conn.commit()
    camera_manager.set_roi_zones(camera_id, existing_zones)
    return {"message": "ROI zone added", "zone": new_zone}


@app.put("/api/roi/{camera_id}/zones/bulk")
async def bulk_update_roi_zones(camera_id: str, request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    zones = data.get("zones", [])
    if not isinstance(zones, list):
        raise HTTPException(400, "zones must be a list")
    for z in zones:
        if not isinstance(z.get("polygon", []), list) or len(z.get("polygon", [])) < 3:
            raise HTTPException(400, f"Zone '{z.get('roi_id', '?')}' polygon must have >= 3 points")

    # Run the blocking DB write + camera-manager update in a thread-pool thread so
    # the async event loop is not blocked while 6 MJPEG streams are being served.
    def _do_save():
        # ── Phase 1: read existing zones (separate connection so cursor is cleanly
        #    closed before we open the write connection — avoids pyodbc multi-cursor
        #    issues on connections without MARS enabled). ──
        ctx_r = get_db()
        if ctx_r is None:
            raise RuntimeError("db_unavailable")
        with ctx_r as rconn:
            rcur = rconn.cursor(dictionary=True)
            rcur.execute("SELECT roi_zones FROM cameras WHERE camera_id = %s", (camera_id,))
            existing_row = rcur.fetchone()
        # Check outside the with-block so a "not found" doesn't close/discard the
        # pooled connection (the __exit__ only returns it to the pool on clean exit).
        if existing_row is None:
            raise RuntimeError("camera_not_found")
        old_name_map = {
            z["roi_id"]: z.get("name", "")
            for z in (row_to_camera(existing_row) or {}).get("roi_zones") or []
            if isinstance(z, dict)
        }

        # ── Phase 2: write ──
        ctx_w = get_db()
        if ctx_w is None:
            raise RuntimeError("db_unavailable")
        with ctx_w as wconn:
            cur = wconn.cursor()
            cur.execute("UPDATE cameras SET roi_zones = %s WHERE camera_id = %s",
                        (json.dumps(zones), camera_id))
            if cur.rowcount == 0:
                raise RuntimeError("camera_not_found")
            # Rename detection records for zones whose name changed
            for z in zones:
                rid = z.get("roi_id")
                new_name = z.get("name", "")
                old_name = old_name_map.get(rid, "")
                if rid and new_name and old_name and old_name != new_name:
                    cur.execute(
                        "UPDATE detections SET roi_name = %s WHERE camera_id = %s AND roi_id = %s",
                        (new_name, camera_id, rid))
                    cur.execute(
                        "UPDATE detection_stats SET roi_name = %s WHERE camera_id = %s AND roi_id = %s",
                        (new_name, camera_id, rid))
            wconn.commit()
        camera_manager.set_roi_zones(camera_id, zones)

    try:
        await asyncio.wait_for(asyncio.to_thread(_do_save), timeout=30.0)
    except asyncio.TimeoutError:
        raise HTTPException(504, "ROI save timed out — server is busy, please retry")
    except RuntimeError as exc:
        if str(exc) == "db_unavailable":
            raise db_error()
        if str(exc) == "camera_not_found":
            raise HTTPException(404, "Camera not found")
        raise
    return {"message": "ROI zones updated", "roi_zones": zones}


@app.put("/api/roi/{camera_id}/zones/{roi_id}")
async def update_roi_zone(camera_id: str, roi_id: str, request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM cameras WHERE camera_id = %s", (camera_id,))
        doc = cur.fetchone()
    if not doc:
        raise HTTPException(404, "Camera not found")
    cam = row_to_camera(doc)
    zones = cam.get("roi_zones") or []
    idx = next((i for i, z in enumerate(zones) if z["roi_id"] == roi_id), None)
    if idx is None:
        raise HTTPException(404, "ROI zone not found")
    if "polygon" in data:
        if not isinstance(data["polygon"], list) or len(data["polygon"]) < 3:
            raise HTTPException(400, "polygon must have at least 3 points")
        zones[idx]["polygon"] = data["polygon"]
    if "name" in data:
        zones[idx]["name"] = data["name"]
    if "threshold" in data:
        zones[idx]["threshold"] = max(1, int(data["threshold"]))
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE cameras SET roi_zones = %s WHERE camera_id = %s",
                    (json.dumps(zones), camera_id))
        conn.commit()
    camera_manager.set_roi_zones(camera_id, zones)
    return {"message": "ROI zone updated", "zone": zones[idx]}


@app.delete("/api/roi/{camera_id}/zones/{roi_id}")
async def delete_roi_zone(camera_id: str, roi_id: str, _: dict = Depends(require_admin)):
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM cameras WHERE camera_id = %s", (camera_id,))
        doc = cur.fetchone()
    if not doc:
        raise HTTPException(404, "Camera not found")
    cam = row_to_camera(doc)
    zones = cam.get("roi_zones") or []
    new_zones = [z for z in zones if z["roi_id"] != roi_id]
    if len(new_zones) == len(zones):
        raise HTTPException(404, "ROI zone not found")
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE cameras SET roi_zones = %s WHERE camera_id = %s",
                    (json.dumps(new_zones), camera_id))
        conn.commit()
    camera_manager.set_roi_zones(camera_id, new_zones)
    return {"message": "ROI zone deleted"}


@app.put("/api/roi/{camera_id}")
async def update_roi(camera_id: str, request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    polygon = data.get("roi_polygon", None)
    if polygon is not None and not isinstance(polygon, list):
        raise HTTPException(400, "roi_polygon must be a list of [x,y] points")
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT name FROM cameras WHERE camera_id = %s", (camera_id,))
        row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Camera not found")
    cam_name = row.get("name", camera_id)
    if polygon and len(polygon) >= 3:
        zones = [{"roi_id": "roi_1", "name": f"{cam_name}_ROI_1", "polygon": polygon, "threshold": 1}]
    else:
        zones = []
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE cameras SET roi_zones = %s, roi_polygon = %s WHERE camera_id = %s",
            (json.dumps(zones), json.dumps(polygon) if polygon else None, camera_id)
        )
        conn.commit()
    camera_manager.set_roi_zones(camera_id, zones)
    return {"message": "ROI updated", "roi_zones": zones}


@app.delete("/api/roi/{camera_id}")
async def delete_roi(camera_id: str, _: dict = Depends(require_admin)):
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE cameras SET roi_zones = %s, roi_polygon = NULL WHERE camera_id = %s",
            (json.dumps([]), camera_id)
        )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "Camera not found")
    camera_manager.set_roi_zones(camera_id, [])
    return {"message": "All ROI zones cleared"}


# ===========================================================================
# Detection toggle / restart
# ===========================================================================

@app.post("/api/detection/toggle/{camera_id}")
async def toggle_detection(camera_id: str, request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    enabled = data.get("enabled", True)
    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE cameras SET detection_enabled = %s WHERE camera_id = %s",
            (1 if enabled else 0, camera_id)
        )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "Camera not found")
    camera_manager.set_detection(camera_id, enabled)
    return {"message": f"Detection {'enabled' if enabled else 'disabled'}", "enabled": enabled}


@app.put("/api/tamper/{camera_id}/config")
async def update_tamper_config(camera_id: str, request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    sets, vals = [], []
    enabled = data.get("tamper_detection_enabled", None)
    settings = data.get("tamper_settings", None)

    if enabled is not None:
        sets.append("tamper_detection_enabled = %s")
        vals.append(1 if enabled else 0)
    if settings is not None:
        settings = _normalize_tamper_settings(settings)
        sets.append("tamper_settings = %s")
        vals.append(json.dumps(settings))

    if not sets:
        raise HTTPException(400, "No tamper config fields provided")

    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor()
        vals.append(camera_id)
        cur.execute(f"UPDATE cameras SET {', '.join(sets)} WHERE camera_id = %s", vals)
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "Camera not found")

    camera_manager.set_tamper_config(
        camera_id,
        enabled=enabled if enabled is not None else None,
        settings=settings if settings is not None else None,
    )
    return {
        "message": "Tamper configuration updated",
        "tamper_detection_enabled": enabled,
        "tamper_settings": settings,
    }


@app.put("/api/tamper/{camera_id}/manual-points")
async def update_tamper_manual_points(camera_id: str, request: Request, _: dict = Depends(require_admin)):
    data = await get_json(request)
    points = _normalize_points(data.get("points") or data.get("tamper_manual_points") or [])
    settings = _normalize_tamper_settings(data.get("tamper_settings"))
    ct = camera_manager.get_camera(camera_id)
    if ct is None:
        raise HTTPException(404, "Camera not found")
    if points:
        frame = _decode_reference_frame(data.get("reference_frame"))
        if frame is None:
            if ct.get_info().get("tamper_detected"):
                frame = await asyncio.to_thread(ct.capture_tamper_replot_reference_frame)
            else:
                frame = ct.get_raw_frame()
        if frame is None:
            raise HTTPException(409, "No fresh live frame available for tamper point capture")
        try:
            points_document = build_points_document(frame, points, settings)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    else:
        points_document = {}

    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE cameras SET tamper_manual_points = %s, tamper_settings = %s WHERE camera_id = %s",
            (json.dumps(points_document), json.dumps(settings), camera_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "Camera not found")
    camera_manager.set_tamper_manual_points(camera_id, points_document, settings=settings)
    return {
        "message": "Tamper points updated" if points else "Tamper points cleared",
        "points": points_for_frontend(points_document),
        "tamper_settings": settings,
    }


@app.post("/api/restart/{camera_id}", status_code=202)
async def restart_camera(camera_id: str, _: dict = Depends(require_admin)):
    try:
        started = camera_manager.restart_camera(camera_id)
    except ValueError as e:
        raise HTTPException(404, str(e))
    if not started:
        raise HTTPException(409, "Camera restart is blocked until tamper points are replotted and saved")
    return {"message": "Camera restart initiated"}


@app.post("/api/cameras/reload", status_code=202)
async def reload_cameras(_: dict = Depends(require_admin)):
    threading.Thread(target=camera_manager.reload_all, daemon=True, name="cam-reload").start()
    return {"message": "Camera reload initiated"}


@app.post("/api/cameras/{camera_id}/pause-detection")
async def pause_detection(camera_id: str, _: dict = Depends(require_admin)):
    ct = camera_manager.get_camera(camera_id)
    if not ct:
        raise HTTPException(404, "Camera not found")
    with ct._lock:
        ct.detection_paused = True
    return {"ok": True, "paused": True}


@app.post("/api/cameras/{camera_id}/resume-detection")
async def resume_detection(camera_id: str, _: dict = Depends(require_admin)):
    ct = camera_manager.get_camera(camera_id)
    if not ct:
        raise HTTPException(404, "Camera not found")
    with ct._lock:
        ct.detection_paused = False
        ct._last_detections = []
        ct._human_count = 0
        ct._roi_counts = {z.get("roi_id"): 0 for z in ct.roi_zones if z.get("roi_id")}
        ct._annotated_frame = None
        ct._annotated_frame_bytes = None
        ct._raw_frame_bytes = None
    return {"ok": True, "paused": False}


# ===========================================================================
# Admin — clear detections
# ===========================================================================

@app.post("/api/admin/clear-detections")
async def clear_detections(_: dict = Depends(get_current_user)):
    ctx = get_db()
    if ctx is None:
        raise db_error()
    try:
        with ctx as conn:
            cur = conn.cursor()
            cur.execute("TRUNCATE TABLE detections")
            cur.execute("TRUNCATE TABLE detection_stats")
            conn.commit()
        camera_manager.reset_all_detection_states()
        return {"ok": True}
    except Exception as e:
        print(f"[Admin] clear-detections error: {e}")
        raise HTTPException(500, str(e))


# ===========================================================================
# Analytics
# ===========================================================================

@app.get("/api/analytics/ppe-types")
async def analytics_ppe_types(_: dict = Depends(get_current_user)):
    return []


@app.get("/api/analytics")
async def analytics(
    _: dict = Depends(get_current_user),
    period: str = Query("week"),
    camera_id: str | None = Query(None),
    bay: str | None = Query(None),
    zone: str | None = Query(None),
    from_date: str | None = Query(None),
    to_date: str | None = Query(None),
):
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    start_str: str
    end_str: str
    if from_date and to_date:
        try:
            datetime.strptime(from_date, "%Y-%m-%d")
            datetime.strptime(to_date, "%Y-%m-%d")
            start_str, end_str = from_date, to_date
        except ValueError:
            from_date = to_date = None
            start_str = end_str = today_str
    else:
        end_str = today_str
        if period == "today":
            start_str = today_str
        elif period == "month":
            start_str = (now - timedelta(days=30)).strftime("%Y-%m-%d")
        elif period == "year":
            start_str = (now - timedelta(days=365)).strftime("%Y-%m-%d")
        else:
            start_str = (now - timedelta(days=6)).strftime("%Y-%m-%d")

    ctx = get_db()
    if ctx is None:
        raise db_error()
    wheres = ["CAST(timestamp AS DATE) >= %s", "CAST(timestamp AS DATE) <= %s"]
    params: list = [start_str, end_str]
    if camera_id:
        wheres.append("camera_id = %s"); params.append(camera_id)
    if bay:
        wheres.append("bay_name = %s"); params.append(bay)
    if zone:
        wheres.append("roi_id = %s"); params.append(zone)
    where_sql = " AND ".join(wheres)

    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT CAST(timestamp AS DATE) AS d, COUNT(*) AS total"
            " FROM detections WHERE " + where_sql +
            " GROUP BY CAST(timestamp AS DATE) ORDER BY CAST(timestamp AS DATE)", params)
        daily_raw = cur.fetchall()
        cur.execute(
            "SELECT camera_name, COUNT(*) AS total FROM detections"
            " WHERE " + where_sql + " GROUP BY camera_name ORDER BY total DESC", params)
        by_camera_raw = cur.fetchall()
        zone_wheres = wheres + ["roi_name IS NOT NULL", "roi_name != ''"]
        cur.execute(
            "SELECT camera_name, roi_name, COUNT(*) AS total FROM detections"
            " WHERE " + " AND ".join(zone_wheres) +
            " GROUP BY camera_name, roi_name ORDER BY camera_name, total DESC", params)
        by_zone_raw = cur.fetchall()
        cur.execute(
            "SELECT DATEPART(hour, timestamp) AS h, COUNT(*) AS total FROM detections"
            " WHERE " + where_sql +
            " GROUP BY DATEPART(hour, timestamp) ORDER BY DATEPART(hour, timestamp)", params)
        by_hour_raw = cur.fetchall()
        cur.execute(
            "SELECT CAST(timestamp AS DATE) AS d, roi_id, roi_name, camera_name, COUNT(*) AS total"
            " FROM detections WHERE " + where_sql +
            " GROUP BY CAST(timestamp AS DATE), roi_id, roi_name, camera_name"
            " ORDER BY CAST(timestamp AS DATE), roi_id", params)
        roi_daily_raw = cur.fetchall()

    def _date_str(d):
        if hasattr(d, "strftime"):
            return d.strftime("%Y-%m-%d")
        return str(d) if d else ""

    total_detections = sum(int(r["total"] or 0) for r in daily_raw)
    hr_map = {int(r["h"]): int(r["total"] or 0) for r in by_hour_raw}
    hourly = [{"hour": h, "count": hr_map.get(h, 0)} for h in range(24)]

    return {
        "daily":     [{"date": _date_str(r["d"]), "count": int(r["total"] or 0)} for r in daily_raw],
        "by_camera": [{"camera": r["camera_name"], "count": int(r["total"] or 0)} for r in by_camera_raw],
        "by_zone":   [
            {"camera": r["camera_name"], "zone": r["roi_name"] or "—", "count": int(r["total"] or 0)}
            for r in by_zone_raw
        ],
        "hourly":    hourly,
        "total":     total_detections,
        "roi_daily": [
            {
                "date": _date_str(r["d"]),
                "zone": r["roi_name"] or "No Zone",
                "roi_id": r["roi_id"] or "",
                "camera_name": r["camera_name"] or "",
                "count": int(r["total"] or 0),
            }
            for r in roi_daily_raw
        ],
    }


# ===========================================================================
# Reports
# ===========================================================================

@app.get("/api/reports")
async def reports(
    _: dict = Depends(get_current_user),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    camera_id: str | None = Query(None),
    bay: str | None = Query(None),
    zone: str | None = Query(None),
    from_date: str | None = Query(None),
    to_date: str | None = Query(None),
):
    wheres = ["1=1"]
    params: list = []
    if camera_id:
        wheres.append("camera_id = %s"); params.append(camera_id)
    if bay:
        wheres.append("bay_name = %s"); params.append(bay)
    if zone:
        wheres.append("roi_name LIKE %s"); params.append(f"%{zone}%")
    if from_date:
        try:
            datetime.strptime(from_date, "%Y-%m-%d")
            wheres.append("CAST(timestamp AS DATE) >= %s"); params.append(from_date)
        except ValueError:
            pass
    if to_date:
        try:
            datetime.strptime(to_date, "%Y-%m-%d")
            wheres.append("CAST(timestamp AS DATE) <= %s"); params.append(to_date)
        except ValueError:
            pass
    where_sql = " AND ".join(wheres)

    ctx = get_db()
    if ctx is None:
        raise db_error()
    offset = (page - 1) * limit
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute(f"SELECT COUNT(*) AS cnt FROM detections WHERE {where_sql}", params)
        total = cur.fetchone()["cnt"]
        cur.execute(
            f"SELECT camera_id, camera_name, bay_name, roi_id, roi_name, alert_label,"
            f" timestamp, human_count, threshold, detections, reason, snapshot, detection_id"
            f" FROM detections WHERE {where_sql}"
            f" ORDER BY timestamp DESC"
            f" OFFSET %s ROWS FETCH NEXT %s ROWS ONLY",
            params + [offset, limit]
        )
        logs = cur.fetchall()

    for log in logs:
        if log.get("timestamp"):
            log["timestamp"] = log["timestamp"].isoformat() if hasattr(log["timestamp"], "isoformat") else str(log["timestamp"])
        if isinstance(log.get("detections"), str):
            try:
                log["detections"] = json.loads(log["detections"])
            except Exception:
                log["detections"] = []
    return {
        "logs": logs,
        "total": total,
        "page": page,
        "limit": limit,
        "pages": (total + limit - 1) // limit,
    }


@app.get("/api/reports/export")
async def export_reports(
    _: dict = Depends(get_current_user),
    format: str = Query("csv"),
    camera_id: str | None = Query(None),
    bay: str | None = Query(None),
    zone: str | None = Query(None),
    from_date: str | None = Query(None),
    to_date: str | None = Query(None),
):
    fmt = (format or "csv").lower()
    wheres = ["1=1"]
    params: list = []
    if camera_id:
        wheres.append("camera_id = %s"); params.append(camera_id)
    if bay:
        wheres.append("bay_name = %s"); params.append(bay)
    if zone:
        wheres.append("roi_name LIKE %s"); params.append(f"%{zone}%")
    if from_date:
        try:
            datetime.strptime(from_date, "%Y-%m-%d")
            wheres.append("CAST(timestamp AS DATE) >= %s"); params.append(from_date)
        except ValueError:
            pass
    if to_date:
        try:
            datetime.strptime(to_date, "%Y-%m-%d")
            wheres.append("CAST(timestamp AS DATE) <= %s"); params.append(to_date)
        except ValueError:
            pass
    where_sql = " AND ".join(wheres)

    ctx = get_db()
    if ctx is None:
        raise db_error()
    with ctx as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            f"SELECT TOP 10000 camera_name, bay_name, roi_name, timestamp, snapshot"
            f" FROM detections WHERE {where_sql} ORDER BY timestamp DESC",
            params
        )
        logs = cur.fetchall()

    for log in logs:
        if log.get("timestamp") and hasattr(log["timestamp"], "isoformat"):
            log["timestamp"] = log["timestamp"].isoformat()

    filename_base = f"report_{from_date or 'all'}_{to_date or 'all'}"

    def _parse_row(log):
        ts = log.get("timestamp", "")
        try:
            dt = datetime.fromisoformat(str(ts))
            date_str = dt.strftime("%d-%m-%Y")
            time_str = dt.strftime("%H:%M:%S")
        except Exception:
            date_str = str(ts)[:10] if ts else "-"
            time_str = str(ts)[11:19] if len(str(ts)) > 10 else "-"
        return [
            date_str, time_str,
            log.get("bay_name") or "-",
            log.get("camera_name") or "-",
            log.get("roi_name") or "-",
            "Human Detected",
            log.get("snapshot") or "-",
        ]

    headers_row = ["Date", "Time", "Bay", "Camera", "Zone", "Violation", "Snapshot"]

    if fmt == "pdf":
        try:
            from fpdf import FPDF
        except ImportError:
            raise HTTPException(500, "fpdf2 not installed. Run: pip install fpdf2")
        pdf = FPDF(orientation="L", unit="mm", format="A4")
        pdf.set_margins(10, 10, 10)
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 14)
        pdf.cell(0, 10, "Detection Report", new_x="LMARGIN", new_y="NEXT", align="C")
        pdf.set_font("Helvetica", "", 9)
        pdf.cell(0, 6, f"Period: {from_date or 'All'} to {to_date or 'All'}", new_x="LMARGIN", new_y="NEXT", align="C")
        pdf.ln(4)
        col_widths = [28, 22, 35, 45, 40, 87, 30]
        pdf.set_fill_color(45, 45, 45)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Helvetica", "B", 8)
        for w, h in zip(col_widths, headers_row):
            pdf.cell(w, 8, h, border=1, fill=True)
        pdf.ln()
        pdf.set_text_color(0, 0, 0)
        pdf.set_font("Helvetica", "", 8)
        fill = False
        for log in logs:
            row = _parse_row(log)
            pdf.set_fill_color(245, 245, 245) if fill else pdf.set_fill_color(255, 255, 255)
            for w, val in zip(col_widths, row):
                pdf.cell(w, 7, str(val)[:50], border=1, fill=True)
            pdf.ln()
            fill = not fill
        data = bytes(pdf.output())
        return Response(
            content=data,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename_base}.pdf"'},
        )

    # CSV
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers_row)
    for log in logs:
        writer.writerow(_parse_row(log))
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename_base}.csv"'},
    )


# ===========================================================================
# Image-log toggle + snapshots + frontend SPA
# ===========================================================================

@app.post("/api/settings/image-log")
async def set_image_log_setting(request: Request, _: dict = Depends(get_current_user)):
    data = await get_json(request)
    enabled = bool(data.get("enabled", True))
    set_image_log(enabled)
    return {"ok": True, "enabled": enabled}


@app.get("/api/snapshots/{filename:path}")
async def serve_snapshot(filename: str, _: dict = Depends(get_current_user)):
    snap_dir = os.path.abspath(Config.SNAPSHOT_DIR)
    target = os.path.abspath(os.path.join(snap_dir, filename))
    if not target.startswith(snap_dir) or not os.path.isfile(target):
        raise HTTPException(404, "Snapshot not found")
    return FileResponse(target)


# ---------------------------------------------------------------------------
# Frontend SPA — must be registered LAST so /api/* routes win
# ---------------------------------------------------------------------------

_FRONTEND_DIST = os.path.join(get_base_dir(), 'frontend', 'dist')


@app.get("/{full_path:path}")
async def serve_frontend(full_path: str):
    if not os.path.isdir(_FRONTEND_DIST):
        raise HTTPException(503, "Frontend build not found. Run npm run build first.")
    target = os.path.join(_FRONTEND_DIST, full_path) if full_path else None
    if target and os.path.isfile(target):
        return FileResponse(target)
    return FileResponse(os.path.join(_FRONTEND_DIST, "index.html"))


# ===========================================================================
# Global error handler
# ===========================================================================

@app.exception_handler(Exception)
async def _handle_unhandled(_request: Request, exc: Exception):
    import traceback
    traceback.print_exc()
    return JSONResponse({"error": "Internal server error", "detail": str(exc)}, status_code=500)


# ===========================================================================
# App lifecycle
# ===========================================================================

def _backfill_detection_stats():
    ctx = get_db()
    if ctx is None:
        return
    try:
        with ctx as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM detection_stats")
            if cur.fetchone()[0] > 0:
                return
        print("[Analytics] Backfilling detection_stats from existing detections…")
        with get_db() as conn:
            cur = conn.cursor(dictionary=True)
            cur.execute(
                "SELECT CAST(timestamp AS DATE) AS d, camera_id, roi_id,"
                " camera_name, bay_name, roi_name,"
                " COUNT(*) AS detection_count, SUM(human_count) AS human_count"
                " FROM detections GROUP BY CAST(timestamp AS DATE), camera_id, roi_id, camera_name, bay_name, roi_name"
            )
            rows = cur.fetchall()
        with get_db() as conn:
            cur = conn.cursor()
            count = 0
            for row in rows:
                cur.execute(
                    """
                    MERGE detection_stats WITH (HOLDLOCK) AS target
                    USING (VALUES (%s, %s, %s, %s, %s, %s, %s, %s)) AS source
                          (date, camera_id, roi_id, camera_name, bay_name, roi_name, detection_count, human_count)
                    ON (target.date = source.date
                        AND target.camera_id = source.camera_id
                        AND target.roi_id = source.roi_id)
                    WHEN MATCHED THEN
                        UPDATE SET
                            detection_count = target.detection_count + source.detection_count,
                            human_count     = target.human_count     + source.human_count,
                            camera_name = source.camera_name,
                            bay_name    = source.bay_name,
                            roi_name    = source.roi_name
                    WHEN NOT MATCHED THEN
                        INSERT (date, camera_id, roi_id, camera_name, bay_name, roi_name,
                                detection_count, human_count)
                        VALUES (source.date, source.camera_id, source.roi_id,
                                source.camera_name, source.bay_name, source.roi_name,
                                source.detection_count, source.human_count);
                    """,
                    (str(row["d"]), row["camera_id"], row["roi_id"] or "",
                     row["camera_name"], row["bay_name"], row["roi_name"],
                     row["detection_count"], row["human_count"] or 0)
                )
                count += 1
            conn.commit()
        print(f"[Analytics] Backfill complete — {count} record(s) upserted")
    except Exception as e:
        print(f"[Analytics] Backfill error (non-fatal): {e}")


def _start_plc_monitors_from_db():
    """Start heartbeat monitors for every PLC configured on cameras in DB."""
    plc_manager.start_env_heartbeat_monitor()

    ctx = get_db()
    if ctx is None:
        print("[PLC] Monitor startup skipped: DB unavailable")
        return

    try:
        with ctx as conn:
            cur = conn.cursor(dictionary=True)
            cur.execute(
                "SELECT DISTINCT plc_address FROM cameras "
                "WHERE plc_address IS NOT NULL AND LTRIM(RTRIM(plc_address)) <> ''"
            )
            rows = cur.fetchall()
    except Exception as e:
        print(f"[PLC] Monitor startup query failed: {e}")
        return

    monitor_addresses: set[str] = set()
    for row in rows:
        raw_addr = (row.get("plc_address") or "").strip()
        if not raw_addr:
            continue
        monitor_addr = plc_manager.monitor_address_from_plc_address(raw_addr)
        if monitor_addr:
            monitor_addresses.add(monitor_addr)

    if not monitor_addresses:
        print("[PLC] No PLC addresses configured in camera DB; monitor not started")
        return

    for monitor_addr in sorted(monitor_addresses):
        plc_manager.start_disconnection_monitor(monitor_addr)
    print(f"[PLC] Started {len(monitor_addresses)} DB-configured PLC monitor(s) on port 502")


@app.on_event("startup")
async def _startup():
    os.makedirs(Config.SNAPSHOT_DIR, exist_ok=True)
    init_db()
    ensure_default_admin()
    # Register the running event loop so StreamBroadcaster can bridge camera
    # threads to async MJPEG consumers without spawning extra OS threads.
    set_event_loop(asyncio.get_running_loop())
    camera_manager.load_from_db()
    _start_plc_monitors_from_db()
    start_retention_scheduler()
    _backfill_detection_stats()
    # Re-apply FFmpeg silence after cameras start — OpenCV's VideoCapture
    # initialization may have overridden the av_log callback we installed at
    # module-import time.  A second call ensures the no-op callback wins.
    from camera_manager import _try_silence_ffmpeg  # noqa: PLC0415
    await asyncio.to_thread(_try_silence_ffmpeg)
    print("[App] Startup complete — FastAPI ready.")


@app.on_event("shutdown")
async def _shutdown():
    try:
        stop_retention_scheduler()
    except Exception as e:
        print(f"[App] stop_retention_scheduler error: {e}")
    print("[App] Shutdown — stopping cameras and closing DB.")
    try:
        plc_manager.stop_all_disconnection_monitors()
    except Exception as e:
        print(f"[App] plc_manager.stop_all_disconnection_monitors error: {e}")
    try:
        camera_manager.shutdown()
    except Exception as e:
        print(f"[App] camera_manager.shutdown error: {e}")
    try:
        close_db()
    except Exception as e:
        print(f"[App] close_db error: {e}")


# Convenience for direct `python -m app` execution.
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app:app",
        host=Config.HUMAN_DETECTION_BIND_HOST,
        port=Config.HUMAN_DETECTION_PORT,
        log_level="info",
        workers=1,
    )
