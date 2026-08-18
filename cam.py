# code to detect camera movement

import cv2
import numpy as np
import os
from ultralytics import YOLO
import threading
import queue

# os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|fflags;nobuffer|max_delay;0"

CAMERA_SOURCE ="rtsp://admin:Intech%40123@10.10.10.52:554/cam/realmonitor?channel=1&subtype=0&unicast=true&proto=Onvif"

print("Starting camera tamper detection...")
import json

# with open("cam.json", "r") as f:
#     config = json.load(f)

# cameras = config["cameras"]

ROI_X1, ROI_Y1 = 100, 100
ROI_X2, ROI_Y2 = 600, 600

MIN_MATCH_COUNT = 25
RANSAC_REPROJ_THRESHOLD = 5.0


MOTION_SCORE_THRESHOLD = 0.65
STABLE_FRAMES_REQUIRED = 5


frame_queue = queue.Queue(maxsize=1)



def capture_frames():
    cap = cv2.VideoCapture(CAMERA_SOURCE, cv2.CAP_FFMPEG)
    # cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    while True:
        ret, frame = cap.read()
        if not ret:
            continue

        if not frame_queue.full():
            frame_queue.put(frame)
        else:
            try:
                frame_queue.get_nowait()
            except:
                pass
            frame_queue.put(frame)

# Start capture thread
threading.Thread(target=capture_frames, daemon=True).start()

orb = cv2.ORB_create(nfeatures=500)
bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)

tamper_counter = 0
frame_id = 0

first_frame = None
tamper_detected = False
while True:

    if frame_queue.empty():
        continue

    frame = frame_queue.get()

    frame_id += 1

    frame = cv2.resize(frame, (640, 480))

    if first_frame is None:
        first_frame = frame.copy()
        first_roi = first_frame[ROI_Y1:ROI_Y2, ROI_X1:ROI_X2]
        first_gray = cv2.cvtColor(first_roi, cv2.COLOR_BGR2GRAY)
        kp1, des1 = orb.detectAndCompute(first_gray, None)

    roi = frame[ROI_Y1:ROI_Y2, ROI_X1:ROI_X2]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)

  

    if frame_id % 2 == 0:
        kp2, des2 = orb.detectAndCompute(gray, None)

        if des2 is not None:

            matches = bf.match(des1, des2)
            matches = sorted(matches, key=lambda x: x.distance)

            good = matches[:MIN_MATCH_COUNT]

            if len(good) >= MIN_MATCH_COUNT:

                src_pts = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
                dst_pts = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)

                H, _ = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, RANSAC_REPROJ_THRESHOLD)

                if H is not None:

                    dx = H[0, 2]
                    dy = H[1, 2]

                    motion = np.sqrt(dx * dx + dy * dy)
                    motion_score = min(motion / 50.0, 1.0)

                    if motion_score > MOTION_SCORE_THRESHOLD:
                        tamper_counter += 1
                    else:
                        tamper_counter = max(0, tamper_counter - 1)

                    if tamper_counter >= STABLE_FRAMES_REQUIRED:
                        tamper_detected = True
        else:
            tamper_detected = True


    if tamper_detected:

        cv2.putText(frame, "CAMERA POSITION CHANGE DETECTED", (30, 50),
                    cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 3)

    else:

        cv2.putText(frame, "CAMERA STABLE", (30, 50),
                    cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 0), 2)

    cv2.imshow("ZERO-LATENCY RTSP + YOLO + TAMPER", frame)

    if cv2.waitKey(1) & 0xFF == ord('q'):
        break

cv2.destroyAllWindows()