"""Serve annotated frames from the active Pi monitor to the local dashboard browser.

The stream is loopback-only: it is intended for a browser running on the Raspberry Pi itself.
It never opens a second camera or copies frames to Supabase.
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import cv2
import numpy as np

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_ALLOWED_ORIGIN = "https://main.d1wl0p3x5eowy5.amplifyapp.com"


class LiveCameraStream:
    def __init__(self, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                 allowed_origin: str | None = None) -> None:
        self._condition = threading.Condition()
        self._frame: bytes | None = None
        self._sequence = 0
        self._active = True
        self.allowed_origin = (allowed_origin or os.environ.get("WILDLIFE_CAMERA_ALLOWED_ORIGIN")
                               or DEFAULT_ALLOWED_ORIGIN).rstrip("/")
        self.server = ThreadingHTTPServer((host, port), self._handler_type())
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, name="wildwatch-camera-http", daemon=True)

    @property
    def address(self) -> tuple[str, int]:
        return self.server.server_address[:2]

    def start(self) -> None:
        self.thread.start()

    def publish(self, frame: np.ndarray) -> None:
        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 78])
        if not ok:
            return
        with self._condition:
            self._frame = encoded.tobytes()
            self._sequence += 1
            self._condition.notify_all()

    def stop(self) -> None:
        with self._condition:
            self._active = False
            self._condition.notify_all()
        self.server.shutdown()
        self.server.server_close()
        if self.thread.is_alive():
            self.thread.join(timeout=2)

    def _next_frame(self, after: int) -> tuple[int, bytes] | None:
        with self._condition:
            self._condition.wait_for(lambda: self._sequence > after or not self._active, timeout=10)
            if not self._active or self._frame is None or self._sequence <= after:
                return None
            return self._sequence, self._frame

    def _handler_type(self):
        stream = self

        class Handler(BaseHTTPRequestHandler):
            def _cors(self) -> None:
                if self.headers.get("Origin", "").rstrip("/") == stream.allowed_origin:
                    self.send_header("Access-Control-Allow-Origin", stream.allowed_origin)
                    self.send_header("Vary", "Origin")

            def do_OPTIONS(self) -> None:
                if urlsplit(self.path).path != "/health":
                    self.send_error(404)
                    return
                self.send_response(204)
                self._cors()
                self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                if (self.headers.get("Origin", "").rstrip("/") == stream.allowed_origin
                        and self.headers.get("Access-Control-Request-Private-Network") == "true"):
                    self.send_header("Access-Control-Allow-Private-Network", "true")
                self.end_headers()

            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                if path == "/health":
                    with stream._condition:
                        payload = json.dumps({"active": stream._active, "frame_ready": stream._frame is not None})
                    body = payload.encode("utf-8")
                    self.send_response(200)
                    self._cors()
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if path != "/stream.mjpg":
                    self.send_error(404)
                    return
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=wildwatchframe")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Connection", "close")
                self.end_headers()
                sequence = 0
                try:
                    while True:
                        item = stream._next_frame(sequence)
                        if item is None:
                            with stream._condition:
                                if not stream._active:
                                    break
                            continue
                        sequence, image = item
                        self.wfile.write(b"--wildwatchframe\r\nContent-Type: image/jpeg\r\n")
                        self.wfile.write(f"Content-Length: {len(image)}\r\n\r\n".encode("ascii"))
                        self.wfile.write(image + b"\r\n")
                except OSError:
                    pass

            def log_message(self, _format: str, *_args) -> None:
                pass

        return Handler

