import os
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"

import cv2
import time
import threading
import numpy as np
from pythonping import ping
from urllib.parse import quote

USERNAME = "admin"
PASSWORD = quote("13613@vsk", safe="")

CAMERA_MIN = 1
CAMERA_MAX = 43

camera_no = 2

running = True
camera_running = False

current_frame = None
ping_status = "CHECKING..."
stream_status = "STOPPED"

frame_lock = threading.Lock()

camera_thread = None


def get_ip(cam):
    return f"10.10.10.{cam}"


def get_rtsp_url(cam):
    return (
        f"rtsp://{USERNAME}:{PASSWORD}@"
        f"{get_ip(cam)}/stream1"
    )


def ping_worker():
    global ping_status

    while running:

        ip = get_ip(camera_no)

        try:
            result = ping(ip, count=1, timeout=1)

            if result.success():
                ping_status = "PING OK"
            else:
                ping_status = "PING FAILED"

        except Exception:
            ping_status = "PING FAILED"

        time.sleep(2)


def camera_worker(cam_number):
    global current_frame
    global stream_status
    global camera_running

    camera_running = True

    cap = None

    try:

        url = get_rtsp_url(cam_number)

        print("\n===================================")
        print(f"Starting Camera {cam_number}")
        print(url)
        print("===================================\n")

        stream_status = "CONNECTING"

        cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)

        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        if not cap.isOpened():

            stream_status = "OPEN FAILED"

            while camera_running:
                black = np.zeros((720, 1280, 3), dtype=np.uint8)

                cv2.putText(
                    black,
                    "NO VIDEO",
                    (430, 350),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    2,
                    (0, 0, 255),
                    4,
                )

                with frame_lock:
                    current_frame = black

                time.sleep(0.1)

            return

        # flush startup frames
        for _ in range(10):
            cap.read()

        stream_status = "STREAMING"

        while camera_running:

            ret, frame = cap.read()

            if not ret:

                stream_status = "NO VIDEO"

                black = np.zeros((720, 1280, 3), dtype=np.uint8)

                cv2.putText(
                    black,
                    "NO VIDEO",
                    (430, 350),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    2,
                    (0, 0, 255),
                    4,
                )

                with frame_lock:
                    current_frame = black

                time.sleep(0.2)

                continue

            stream_status = "STREAMING"

            with frame_lock:
                current_frame = frame

    finally:

        if cap is not None:
            cap.release()

        print(f"Camera {cam_number} stopped")


def restart_camera():
    global camera_thread
    global camera_running
    global current_frame
    global stream_status

    print(f"\nSwitching to Camera {camera_no}")

    # stop old thread
    camera_running = False

    if camera_thread is not None:
        camera_thread.join(timeout=2)

    # clear all displayed data
    with frame_lock:
        current_frame = None

    stream_status = "RESETTING"

    time.sleep(0.5)

    # start fresh thread
    camera_thread = threading.Thread(
        target=camera_worker,
        args=(camera_no,),
        daemon=True,
    )

    camera_thread.start()


threading.Thread(
    target=ping_worker,
    daemon=True
).start()

restart_camera()

cv2.namedWindow("RTSP Viewer", cv2.WINDOW_NORMAL)

while True:

    with frame_lock:
        frame = (
            None
            if current_frame is None
            else current_frame.copy()
        )

    if frame is None:
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)

    cv2.putText(
        frame,
        f"Camera : {camera_no}",
        (20, 40),
        cv2.FONT_HERSHEY_SIMPLEX,
        1,
        (0, 255, 0),
        2,
    )

    cv2.putText(
        frame,
        f"IP : {get_ip(camera_no)}",
        (20, 80),
        cv2.FONT_HERSHEY_SIMPLEX,
        1,
        (0, 255, 0),
        2,
    )

    ping_color = (
        (0, 255, 0)
        if ping_status == "PING OK"
        else (0, 0, 255)
    )

    cv2.putText(
        frame,
        ping_status,
        (20, 120),
        cv2.FONT_HERSHEY_SIMPLEX,
        1,
        ping_color,
        2,
    )

    cv2.putText(
        frame,
        f"RTSP : {stream_status}",
        (20, 160),
        cv2.FONT_HERSHEY_SIMPLEX,
        1,
        (255, 255, 0),
        2,
    )

    cv2.imshow("RTSP Viewer", frame)

    key = cv2.waitKeyEx(30)

    # RIGHT ARROW
    if key == 2555904:

        camera_no += 1

        if camera_no > CAMERA_MAX:
            camera_no = CAMERA_MIN

        restart_camera()

    # LEFT ARROW
    elif key == 2424832:

        camera_no -= 1

        if camera_no < CAMERA_MIN:
            camera_no = CAMERA_MAX

        restart_camera()

    # Q
    elif key == ord("q"):

        running = False
        camera_running = False

        if camera_thread:
            camera_thread.join(timeout=2)

        break

cv2.destroyAllWindows()