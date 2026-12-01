"""쓰러짐 경보를 모바일에 알림: 핫스팟 전용 경보 화면(보기·확인만)과 ntfy 푸시.

- 경보 화면은 조종 API를 열지 않습니다. 경보 상태, 이번 사건 사진 두 장, 확인 버튼만 있습니다.
- ntfy 는 텍스트만 보냅니다(사진·얼굴은 외부로 보내지 않음). 주제 이름은 커밋하지 않습니다.
"""
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError
from urllib.request import Request, urlopen

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_BODY = 256


class Ntfy:
    """쓰러짐 확정 때 ntfy 주제로 푸시. 실패해도 경보·정지에는 영향 없음."""

    def __init__(self, topic, server="https://ntfy.sh", mobile_url=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", topic):
            raise ValueError("ntfy 주제는 영문·숫자·_·- 8~64자로 정하세요(남이 못 맞힐 이름)")
        self.topic = topic
        self.server = server.rstrip("/")
        self.mobile_url = mobile_url
        self.last = None  # (시각, "보냄" 또는 오류)

    def notify(self, alarm, robot_moving_stopped):
        threading.Thread(target=self._send, args=(dict(alarm), robot_moving_stopped), daemon=True).start()

    def _send(self, alarm, stopped):
        when = time.strftime("%H:%M:%S", time.localtime(alarm["detected"]))
        flame = alarm.get("kind") == "flame"
        message = {
            "topic": self.topic,
            "title": f"{'불꽃 감지' if flame else '쓰러짐 감지'} · 로봇 {alarm['robot']}",
            "message": f"{when} " + ("불꽃으로 보이는 것을 확인했습니다." if flame else "쓰러진 사람을 확인했습니다.")
                       + (" 로봇은 그 자리에 멈췄습니다." if stopped else ""),
            "priority": 5,
            "tags": ["fire" if flame else "rotating_light"],
        }
        if self.mobile_url:
            message["click"] = self.mobile_url
            message["actions"] = [
                {"action": "http", "label": "확인(출동)", "url": self.mobile_url + "api/alert/ack",
                 "method": "POST", "headers": {"Content-Type": "application/json"},
                 "body": json.dumps({"seq": alarm["seq"], "by": "ntfy"}), "clear": True},
                {"action": "view", "label": "경보 화면", "url": self.mobile_url},
            ]
        self._post(message)

    def notify_release(self, alarm):
        """사람이 일어나 경보가 자동 해제됐다고 알림(텍스트만)."""
        threading.Thread(target=self._send_release, args=(dict(alarm),), daemon=True).start()

    def _send_release(self, alarm):
        when = time.strftime("%H:%M:%S", time.localtime(alarm["detected"]))
        now = time.strftime("%H:%M:%S")
        message = {
            "topic": self.topic,
            "title": f"경보 해제 · 로봇 {alarm['robot']}",
            "message": (f"{now} 불꽃이 사라져 {when} 불꽃 경보가 자동 해제되었습니다. 현장 확인은 계속하세요."
                        if alarm.get("kind") == "flame" else
                        f"{now} 사람이 일어나 {when} 쓰러짐 경보가 자동 해제되었습니다. 현장 확인은 계속하세요."),
            "priority": 3,
            "tags": ["white_check_mark"],
        }
        if self.mobile_url:
            message["click"] = self.mobile_url
        self._post(message)

    def _post(self, message):
        request = Request(self.server, data=json.dumps(message).encode(), method="POST",
                          headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=5) as response:
                response.read()
            self.last = (time.time(), "보냄")
        except (URLError, OSError, ValueError) as error:
            self.last = (time.time(), f"실패: {error}")

    def state(self):
        if self.last is None:
            return {"status": "대기"}
        return {"status": self.last[1], "at": self.last[0]}


def make_mobile_handler(console):
    page_path = os.path.join(HERE, "mobile.html")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(2)

        def log_message(self, *args):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                with open(page_path, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if self.path == "/api/alert":
                return self._send(200, console.alert_state())
            if re.fullmatch(r"/api/alert/camera(?:\?t=[0-9]{1,15})?", self.path):
                jpeg = console.camera_jpeg()
                return self._send(200, jpeg, "image/jpeg") if jpeg else self._send(503, {"error": "최신 영상 없음"})
            photo = re.fullmatch(r"/api/alert/photo/([01])(?:\?t=[0-9]{1,15})?", self.path)
            if photo:
                jpeg = console.alarm_photo(int(photo[1]))  # 지금 경보 사건의 사진만(기록 열람 불가)
                return self._send(200, jpeg, "image/jpeg") if jpeg else self._send(404, {"error": "사진 없음"})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            origin = self.headers.get("Origin")
            if origin not in (None, f"http://{self.headers.get('Host')}"):
                return self._send(403, {"error": "origin"})
            if self.path != "/api/alert/ack":
                return self._send(404, {"error": "not found"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= MAX_BODY:
                    raise ValueError("too large")
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("JSON object required")
                by = body.get("by") if body.get("by") in ("phone", "ntfy") else "phone"
                console.ack_alarm(body.get("seq"), by)
            except (ValueError, TypeError) as error:
                return self._send(400, {"error": str(error)})
            self._send(200, {"ok": True})

    return Handler


def start_mobile_server(console, host, port):
    try:
        server = ThreadingHTTPServer((host, port), make_mobile_handler(console))
    except OSError as error:
        if getattr(error, "winerror", None) == 10048 or error.errno in (48, 98):
            raise ValueError("이미 다른 대시보드 서버가 켜져 있어요(포트 사용 중). 그 서버 창에서 Ctrl+C로 끈 뒤 다시 실행하세요.")
        raise ValueError(f"모바일 경보 화면을 {host}:{port}에 열 수 없습니다. 핫스팟이 켜져 있는지 확인하세요 ({error})")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
