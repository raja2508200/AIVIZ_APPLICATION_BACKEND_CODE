import os
import cv2

# Must be set BEFORE VideoCapture
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
    "rtsp_transport;tcp|buffer_size;102400|fflags;nobuffer|flags;low_delay"
)

url = "rtsp://admin:Security!2K24@10.94.68.158:554/live1s1.sdp"
# url = "rtsp://admin:13613%40vsk@10.10.10.50:554/stream1"

cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)

if not cap.isOpened():
    print("Failed to open stream")
    exit()

# Reduce buffering if supported
cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

# Create resizable window
cv2.namedWindow("Honeywell", cv2.WINDOW_NORMAL)
cv2.resizeWindow("Honeywell", 1280, 720)

while True:
    ret, frame = cap.read()
    if not ret:
        print("Stream ended")
        break

    cv2.imshow("Honeywell", frame)

    key = cv2.waitKey(1) & 0xFF
    if key == 27:  # ESC
        break

cap.release()
cv2.destroyAllWindows()


# import os
# import cv2
# import numpy as np
# import time

# # Must be set BEFORE VideoCapture
# os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
#     "rtsp_transport;tcp|buffer_size;102400|fflags;nobuffer|flags;low_delay"
# )

# # RTSP URLs
# url1 = "rtsp://admin:13613%40vsk@10.10.10.50:554/stream1"
# url2 = "rtsp://admin:Security!2K24@10.94.68.158:554/live1s1.sdp"

# # Open cameras
# cap1 = cv2.VideoCapture(url1, cv2.CAP_FFMPEG)
# cap2 = cv2.VideoCapture(url2, cv2.CAP_FFMPEG)

# cap1.set(cv2.CAP_PROP_BUFFERSIZE, 1)
# cap2.set(cv2.CAP_PROP_BUFFERSIZE, 1)

# # Create resizable window
# cv2.namedWindow("RTSP Feeds", cv2.WINDOW_NORMAL)
# cv2.resizeWindow("RTSP Feeds", 1280, 1440)

# WIDTH = 1280
# HEIGHT = 720

# while True:

#     # ---------------- Camera 1 ----------------
#     ret1, frame1 = cap1.read()

#     if not ret1:
#         print("Camera 1 disconnected. Reconnecting...")

#         frame1 = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
#         cv2.putText(frame1, "Camera 1 - Disconnected",
#                     (250, HEIGHT // 2),
#                     cv2.FONT_HERSHEY_SIMPLEX,
#                     1.2, (0, 0, 255), 2)

#         cap1.release()
#         time.sleep(0.5)
#         cap1 = cv2.VideoCapture(url1, cv2.CAP_FFMPEG)
#         cap1.set(cv2.CAP_PROP_BUFFERSIZE, 1)

#     else:
#         frame1 = cv2.resize(frame1, (WIDTH, HEIGHT))
#         cv2.putText(frame1, "Camera 1", (20, 40),
#                     cv2.FONT_HERSHEY_SIMPLEX,
#                     1, (0, 255, 0), 2)

#     # ---------------- Camera 2 ----------------
#     ret2, frame2 = cap2.read()

#     if not ret2:
#         print("Camera 2 disconnected. Reconnecting...")

#         frame2 = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
#         cv2.putText(frame2, "Camera 2 - Disconnected",
#                     (250, HEIGHT // 2),
#                     cv2.FONT_HERSHEY_SIMPLEX,
#                     1.2, (0, 0, 255), 2)

#         cap2.release()
#         time.sleep(0.5)
#         cap2 = cv2.VideoCapture(url2, cv2.CAP_FFMPEG)
#         cap2.set(cv2.CAP_PROP_BUFFERSIZE, 1)

#     else:
#         frame2 = cv2.resize(frame2, (WIDTH, HEIGHT))
#         cv2.putText(frame2, "Camera 2", (20, 40),
#                     cv2.FONT_HERSHEY_SIMPLEX,
#                     1, (0, 255, 0), 2)

#     # Stack vertically
#     combined = np.vstack((frame1, frame2))

#     cv2.imshow("RTSP Feeds", combined)

#     # Exit only when ESC is pressed
#     if cv2.waitKey(1) & 0xFF == 27:
#         break

# cap1.release()
# cap2.release()
# cv2.destroyAllWindows()

# import requests
# from requests.auth import HTTPBasicAuth, HTTPDigestAuth
# import urllib3
# import os

# urllib3.disable_warnings()

# CAMERAS = [
#     {
#         "name": "Honeywell",
#         "ip": "10.94.68.158",
#         "user": "admin",
#         "password": "Security!2K24"
#     },
#     {
#         "name": "UNV",
#         "ip": "10.10.10.50",
#         "user": "admin",
#         "password": "13613@vsk"
#     }
# ]

# SCHEMES = [
#     "http",
#     "https"
# ]

# PORTS = [
#     80,
#     81,
#     82,
#     443,
#     554,
#     8000,
#     8080,
#     8081,
#     8899
# ]

# ENDPOINTS = [

#     "",

#     "/",

#     "/mjpeg",
#     "/mjpg",
#     "/mjpeg.cgi",
#     "/video",
#     "/video.cgi",
#     "/video.mjpg",
#     "/video.mjpeg",
#     "/jpeg",
#     "/jpg",

#     "/live",
#     "/live.mjpg",
#     "/live.mjpeg",

#     "/stream",
#     "/stream1",
#     "/stream2",
#     "/stream.mjpg",
#     "/stream.mjpeg",

#     "/snapshot.jpg",
#     "/snap.jpg",
#     "/image.jpg",
#     "/image",
#     "/image/jpeg",

#     "/img/video.mjpeg",

#     "/cgi-bin/video.cgi",
#     "/cgi-bin/mjpeg",
#     "/cgi-bin/mjpg",
#     "/cgi-bin/mjpg/video.cgi",
#     "/cgi-bin/snapshot.cgi",
#     "/cgi-bin/viewer/video.jpg",

#     "/axis-cgi/mjpg/video.cgi",
#     "/axis-cgi/jpg/image.cgi",

#     "/Streaming/channels/1/httpPreview",
#     "/Streaming/channels/101/httpPreview",
#     "/Streaming/channels/102/httpPreview",

#     "/ISAPI/Streaming/channels/101/httpPreview",
#     "/ISAPI/Streaming/channels/102/httpPreview",

#     "/onvif/device_service",
#     "/onvif/media_service"
# ]

# HEADERS = {
#     "User-Agent": "Mozilla/5.0"
# }


# def save_first_jpeg(resp, filename):

#     data = b""

#     try:

#         for chunk in resp.iter_content(4096):

#             if not chunk:
#                 continue

#             data += chunk

#             s = data.find(b"\xff\xd8")
#             e = data.find(b"\xff\xd9")

#             if s != -1 and e != -1 and e > s:

#                 with open(filename, "wb") as f:
#                     f.write(data[s:e+2])

#                 return True

#     except:
#         pass

#     return False


# for cam in CAMERAS:

#     print("\n")
#     print("=" * 120)
#     print(cam["name"])
#     print("=" * 120)

#     found = False

#     for scheme in SCHEMES:

#         for port in PORTS:

#             for ep in ENDPOINTS:

#                 if (scheme == "http" and port == 80) or \
#                    (scheme == "https" and port == 443):

#                     url = f"{scheme}://{cam['ip']}{ep}"

#                 else:

#                     url = f"{scheme}://{cam['ip']}:{port}{ep}"

#                 for auth in [

#                     HTTPDigestAuth(cam["user"], cam["password"]),
#                     HTTPBasicAuth(cam["user"], cam["password"]),
#                     None

#                 ]:

#                     try:

#                         r = requests.get(
#                             url,
#                             auth=auth,
#                             headers=HEADERS,
#                             timeout=5,
#                             stream=True,
#                             verify=False,
#                             allow_redirects=False
#                         )

#                         ctype = r.headers.get("Content-Type", "")
#                         server = r.headers.get("Server", "")

#                         print(
#                             f"{r.status_code:3d} | "
#                             f"{ctype[:35]:35} | "
#                             f"{server[:20]:20} | "
#                             f"{url}"
#                         )

#                         if r.status_code != 200:
#                             continue

#                         ok = False

#                         if "multipart" in ctype.lower():
#                             ok = True

#                         if "mjpeg" in ctype.lower():
#                             ok = True

#                         if "jpeg" in ctype.lower():
#                             ok = True

#                         if ok:

#                             print("\n")
#                             print("*" * 80)
#                             print("FOUND POSSIBLE MJPEG STREAM")
#                             print(url)
#                             print("Content-Type:", ctype)
#                             print("Server:", server)
#                             print("*" * 80)

#                             if save_first_jpeg(r, cam["name"] + ".jpg"):
#                                 print("Saved sample JPEG.")

#                             found = True

#                     except requests.exceptions.ConnectTimeout:
#                         pass

#                     except requests.exceptions.ReadTimeout:
#                         pass

#                     except requests.exceptions.ConnectionError:
#                         pass

#                     except Exception:
#                         pass

#     if not found:
#         print("\nNo MJPEG endpoint found for", cam["name"])

# print("\nFinished.")