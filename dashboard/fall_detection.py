"""Single-image pose inference on fresh Wi-Fi frames; no robot commands."""
from dataclasses import dataclass
from io import BytesIO
from math import hypot
import os
from pathlib import Path
import sqlite3
from threading import Lock, Thread, Timer
from datetime import date
from time import monotonic

import cv2
import mediapipe as mp
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from dashboard.fall_events import DATA_DIR
from dashboard.flame_detection import FlameTracker

PERSON_HOLD_S = 1.5  # 사람 확정 뒤 한두 장 놓쳐도 '사람 있음'을 유지하는 시간(영상이 고르지 않을 때 인사 취소 방지)
LED_PHOTO_DELAY_S = 1.0   # 쓰러짐 확정(빨간 LED 명령) 뒤 이만큼 지난 첫 영상을 두 번째 사진('경보 후')으로 저장
LED_PHOTO_FALLBACK_S = 3.0  # 그 안에 영상이 안 오면 확정 순간 사진으로 대신 저장(기록이 빠지지 않게)
HAND_WINDOW_S = 2.5  # 인사 신호: 이 시간 안에 손 든 장면이 HAND_FRAMES 장이면(사이 장면이 빠져도 됨)
HAND_FRAMES = 1  # 손 든 장면 1장이면 인사(사용자 결정: 빠른 반응. 잠깐 팔을 올려도 인사할 수 있음)
PEOPLE_COUNT_GAP_S = 10.0  # 관제 센터 '오늘 사람 검출': 사람이 이만큼 안 보였다가 다시 확정될 때만 1 증가(영상 끊김·놓침으로 같은 사람을 여러 번 세지 않게)


@dataclass
class Track:
    box: tuple
    seen: float
    first: tuple | None = None
    reported: bool = False
    last_event: float = float("-inf")
    upright_frames: int = 0


def assess(points, width, height):
    def visible(index):
        p = points[index]
        return min(p.visibility, p.presence) >= 0.55 and 0 <= p.x <= 1 and 0 <= p.y <= 1

    def center(indices):
        group = [points[i] for i in indices if visible(i)]
        if group:
            return (width * sum(p.x for p in group) / len(group),
                    height * sum(p.y for p in group) / len(group))

    shoulders, hips = center((11, 12)), center((23, 24))
    if not shoulders or not hips or not center((25, 26, 27, 28)):
        return None
    body = [p for i, p in enumerate(points) if visible(i)]
    left, right = min(p.x for p in body), max(p.x for p in body)
    top, bottom = min(p.y for p in body), max(p.y for p in body)
    box = (max(0, int((left - .025) * width)), max(0, int((top - .025) * height)),
           min(width - 1, int((right + .025) * width)), min(height - 1, int((bottom + .025) * height)))
    dx, dy = shoulders[0] - hips[0], shoulders[1] - hips[1]
    if hypot(dx / width, dy / height) < .045:
        return None
    fallen = abs(dx) >= 1.2 * abs(dy) and (right - left) * width >= 1.15 * (bottom - top) * height
    upright = dy < -1.2 * abs(dx)
    return box, fallen, upright


def head_box(points, width, height, person):
    """자세 관절 0~10(코·눈·귀·입)로 머리 영역(픽셀). 옆·뒤모습·하관만 보이는 경우도 덮도록 넉넉히 잡음. 없으면 None.
    - 흐릿한 관절(visibility 0.15 이상)도 쓰고, 화면 위·옆으로 조금 벗어난 관절도 위치 계산에 씀(카메라 위로 잘린 얼굴)
    - 입 하나만 보여도 가림. 크기는 어깨 폭·사람 박스로 보정"""
    found = [i for i, p in enumerate(points[:11]) if min(p.visibility, p.presence) >= .15 and -.3 <= p.x <= 1.3 and -.4 <= p.y <= 1.2]
    face = [points[i] for i in found]
    if not face:
        return None
    xs, ys = [p.x * width for p in face], [p.y * height for p in face]
    cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
    size = max(person[2] - person[0], person[3] - person[1])
    half = max(1.15 * max(max(xs) - min(xs), max(ys) - min(ys)) + 10, .10 * size)
    shoulders = [p for p in points[11:13] if min(p.visibility, p.presence) >= .3]
    if len(shoulders) == 2:
        half = max(half, .45 * abs(shoulders[0].x - shoulders[1].x) * width)  # 머리 폭 ≈ 어깨 폭의 0.9
    if set(found) <= {9, 10}:
        cy -= .4 * half  # 입만 보이면 얼굴 중심은 입보다 위
    box = (int(cx - half), int(cy - 1.35 * half), int(cx + half), int(cy + 1.35 * half))
    box = (max(0, box[0]), max(0, box[1]), min(width - 1, box[2]), min(height - 1, box[3]))
    return box if box[2] - box[0] >= 4 and box[3] - box[1] >= 4 else None


def hand_up(points):
    """손 들기: 한쪽 손목이 같은 쪽 어깨보다 몸통 길이의 15% 넘게 위(관절 0.5 이상 보임). 똑바로 선 영상 좌표 기준."""
    for shoulder_i, wrist_i, hip_i in ((11, 15, 23), (12, 16, 24)):
        shoulder, wrist, hip = points[shoulder_i], points[wrist_i], points[hip_i]
        if min(shoulder.visibility, shoulder.presence, wrist.visibility, wrist.presence) < .5:
            continue
        torso = abs(hip.y - shoulder.y) if min(hip.visibility, hip.presence) >= .5 else .25
        if wrist.y < shoulder.y - .15 * max(torso, .1):
            return True
    return False


def soft_blur(image, boxes):
    """boxes 안의 타원 영역을 가우시안 블러로 흐림. 가장자리는 점점 섞여 부드럽게 보임. image 는 바로 고침."""
    for x0, y0, x1, y1 in boxes:
        region = image[y0:y1, x0:x1]
        h, w = region.shape[:2]
        if w < 4 or h < 4:
            continue
        k = max(31, (min(w, h) * 2 // 3) | 1)  # 영역이 클수록 더 세게(홀수 커널). 두 번 흐려 이목구비가 남지 않게
        blurred = cv2.GaussianBlur(cv2.GaussianBlur(region, (k, k), 0), (k, k), 0)
        mask = np.zeros((h, w), np.float32)
        cv2.ellipse(mask, (w // 2, h // 2), (max(1, int(w * .5)), max(1, int(h * .5))), 0, 0, 360, 1.0, -1)
        feather = max(3, (min(w, h) // 4) | 1)
        mask = cv2.GaussianBlur(mask, (feather, feather), 0)[..., None]
        image[y0:y1, x0:x1] = (blurred * mask + region * (1 - mask)).astype(np.uint8)
    return image


PERSON_COLOR = (0, 230, 118)  # 사람: 비비드 그린
FLAME_COLOR = (255, 120, 0)   # 불꽃 의심: 주황
FLAME_COOLDOWN_S = 30.0       # 불꽃 사건을 다시 기록하지 않는 시간(같은 촛불로 기록이 쌓이지 않게)
FALL_COLOR = (255, 45, 85)    # 쓰러짐 의심: 비비드 레드


def draw_boxes(picture, items, font):
    """깔끔한 바운딩 박스: 각진 사각형 테두리(진한 색) + 박스 왼쪽 위에 붙은 각진 이름표(흰 글씨).
    items: [(box, (r, g, b), 이름, 강조)] — 강조(쓰러짐)는 아주 옅은 채움을 더해 눈에 띄게. 새 RGB 이미지를 돌려줌."""
    base = picture.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    w, h = base.size
    line = max(4, w // 128)  # 640px 기준 5px
    edge = max(1, line // 3)  # 바깥 검은 외곽선(어떤 배경에서도 또렷하게)
    size = getattr(font, "size", 14)
    for (x0, y0, x1, y1), color, label, strong in items:
        if x1 - x0 < 4 or y1 - y0 < 4:
            continue
        d.rectangle((x0 - edge, y0 - edge, x1 + edge, y1 + edge), outline=(0, 0, 0, 200), width=line + 2 * edge)
        d.rectangle((x0, y0, x1, y1), fill=color + (45,) if strong else None, outline=color + (255,), width=line)
        pad = max(6, size // 3)
        tag_w, tag_h = int(d.textlength(label, font=font)) + 2 * pad, size + pad
        lx = min(max(0, x0 - edge), max(0, w - tag_w))
        ly = y0 - edge - tag_h if y0 - edge >= tag_h else y0  # 테두리 위에 바로 붙임. 자리 없으면 박스 안쪽 위
        d.rectangle((lx - edge, ly - edge, lx + tag_w + edge, ly + tag_h), fill=(0, 0, 0, 200))
        d.rectangle((lx, ly, lx + tag_w, ly + tag_h), fill=color + (255,))
        bright = .299 * color[0] + .587 * color[1] + .114 * color[2] > 130
        ink = (10, 14, 20, 255) if bright else (255, 255, 255, 255)  # 밝은 배경엔 검은 글씨, 어두운 배경엔 흰 글씨
        try:
            d.text((lx + pad, ly + tag_h / 2), label, fill=ink, font=font, anchor="lm")
        except (ValueError, TypeError):
            d.text((lx + pad, ly + 2), label, fill=ink, font=font)
    return Image.alpha_composite(base, overlay).convert("RGB")


def overlap(a, b):
    shared = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    area = (a[2]-a[0]) * (a[3]-a[1]) + (b[2]-b[0]) * (b[3]-b[1])
    return shared / max(1, area - shared)


class FallDetection:
    def __init__(self, feed, events, robot):
        self.feed, self.events, self.robot = feed, events, robot
        model = DATA_DIR / "pose_landmarker_lite.task"
        if not model.is_file():
            raise ValueError(f"먼저 README 설치 절차로 모델을 내려받으세요: {model}")
        self.label = "쓰러짐 의심"
        try:
            self.font = ImageFont.truetype(str(Path(os.environ.get("WINDIR", "C:/Windows"))
                                               / "Fonts/malgun.ttf"), 14)
        except OSError:
            self.label, self.font = "Suspected fall", ImageFont.load_default()
        options = mp.tasks.vision.PoseLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_buffer=model.read_bytes()), num_poses=4)
        self.model = mp.tasks.vision.PoseLandmarker.create_from_options(options)
        person_model = DATA_DIR / "efficientdet_lite0.tflite"
        if not person_model.is_file():
            self.model.close()
            raise ValueError("README 설치 절차로 EfficientDet Lite0 사람 모델을 내려받으세요.")
        person_options = mp.tasks.vision.ObjectDetectorOptions(
            base_options=mp.tasks.BaseOptions(model_asset_buffer=person_model.read_bytes()),
            category_allowlist=["person"], score_threshold=0.55, max_results=4)
        self.people = mp.tasks.vision.ObjectDetector.create_from_options(person_options)
        self.tracks = []
        self.on_fall = None
        self.on_recorded = None
        self.pending = None  # 확정 뒤 '경보 후' 사진을 기다리는 쓰러짐 사건: dict(kind, box, first, fallback, due, slot)
        self.flame_pending = None  # 같은 방식의 불꽃 사건(쓰러짐과 따로 기다림)
        self.pending_lock = Lock()
        self.on_flame = None
        self.flame = FlameTracker()
        self.flame_boxes = (0, [])        # (수신 시각, 확정 불꽃 박스) — 화면 표시용
        self.flame_seen = float("-inf")   # 마지막으로 불꽃을 본 수신 시각(monotonic)
        self.flame_box = None
        self.flame_last_event = float("-inf")
        self.blur_faces = False  # 시연용: 화면·저장 사진의 얼굴 블러
        self.faces = (0, [])     # (프레임 수신 시각, 머리 영역 목록)
        self.people_result = None  # (프레임 수신 시각, 사람 있음 True/False/보류 None)
        self.boxes = (0, [], [])   # (프레임 수신 시각, 사람 박스, 쓰러짐 의심 박스) — 화면 표시용
        self.people_streak = 0
        self.people_last = float("-inf")
        self.people_seen_at = float("-inf")
        self.people_now = (0, 0)       # (프레임 수신 시각, 그 장면의 사람 수)
        self.frame_hand = False        # 이번 장면에 손 든 사람이 있음(process 안에서만 씀)
        self.hand_times = []  # 최근 손 든 장면 시각(HAND_WINDOW_S 안). 사이에 인식이 빠진 장면은 무시
        self.people_today, self.people_day = 0, date.today()
        self.lock = Lock()
        self.latest = (0, "감지 불가", None)
        self.upright_at = 0
        # 경보 자동 해제 근거(monotonic 수신 시각): 마지막으로 쓰러짐 자세를 본 때, 마지막으로 서 있는 사람을 본 때
        self.fallen_seen = float("-inf")
        self.standing_seen = float("-inf")
        self.worker = Thread(target=self.run, daemon=True)

    def annotated(self, rgb, boxes, kind="fall"):
        if self.blur_faces:
            with self.lock:
                heads = self.faces[1]
            rgb = soft_blur(rgb.copy(), heads)
        image = Image.fromarray(rgb)
        color, label = (FLAME_COLOR, "불꽃 의심") if kind == "flame" else (FALL_COLOR, self.label)
        image = draw_boxes(image, [(box, color, label, True) for box in boxes],
                           self.box_font(image.width))
        output = BytesIO()
        image.save(output, format="JPEG", quality=88)
        return output.getvalue()

    def _flush_pending(self, pending, photo):
        """기다리던 사건을 한 번만 저장합니다. photo 가 None 이면(시간 초과) 확정 순간 사진을 씁니다."""
        with self.pending_lock:
            if getattr(self, pending["slot"]) is not pending:
                return
            setattr(self, pending["slot"], None)
        event = self.events.record(self.robot, pending["first"], photo or pending["fallback"], pending["kind"])
        if self.on_recorded:
            self.on_recorded(event)  # 경보 화면이 이 사건의 사진 두 장을 보여 줌

    def person_pose(self, rgb, box, heads=None):
        height, width = rgb.shape[:2]
        person = (box.origin_x, box.origin_y, box.origin_x + box.width, box.origin_y + box.height)
        found = len(heads) if heads is not None else 0
        try:
            return self._person_pose(rgb, box, heads, width, height, person)
        finally:
            cut_top = person[1] <= .03 * height  # 사람 박스가 화면 위에 닿음 = 머리가 위로 잘렸을 수 있음(하관만 보임)
            if heads is not None and len(heads) == found and (box.height > box.width or cut_top):
                # 관절로 머리를 못 찾은 서 있는 사람·머리가 잘린 사람: 위쪽 35%를 머리로 봄
                heads.append((max(0, person[0]), max(0, person[1]),
                              min(width - 1, person[2]), min(height - 1, person[1] + int(.35 * box.height))))

    def _person_pose(self, rgb, box, heads, width, height, person):
        pad = round(max(box.width, box.height) * .12)
        x = max(0, box.origin_x - pad)
        y = max(0, box.origin_y - pad)
        crop = rgb[y:min(height, box.origin_y + box.height + pad),
                   x:min(width, box.origin_x + box.width + pad)]
        h, w = crop.shape[:2]
        if min(w, h) < 16:
            return None
        # A wide person may be easier to landmark when rotated upright.
        for turns in ((0, 1, -1) if box.width > box.height else (0,)):
            oriented = np.ascontiguousarray(np.rot90(crop, turns))
            result = self.model.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=oriented))
            for points in result.pose_landmarks:
                for point in points:
                    u, v = point.x, point.y
                    if turns == 1:
                        u, v = 1-v, u
                    elif turns == -1:
                        u, v = v, 1-u
                    point.x, point.y = (x + u*w)/width, (y + v*h)/height
                if turns == 0 and hand_up(points):
                    self.frame_hand = True  # 인사 신호(손 들기)
                if heads is not None:
                    head = head_box(points, width, height, person)
                    if head:
                        heads.append(head)
                pose = assess(points, width, height)
                if pose:
                    person_box = (max(0, box.origin_x), max(0, box.origin_y),
                                  min(width-1, box.origin_x+box.width), min(height-1, box.origin_y+box.height))
                    if overlap(person_box, pose[0]) >= .25:
                        return person_box, pose[1], pose[2]
        return None

    def process(self, received, wall_time, jpeg):
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        height, width = rgb.shape[:2]
        self._flame_step(image, rgb, received, wall_time, width, height)
        people = self.people.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)).detections
        # 사람 감지·인사(--monitor)용: 연속 2장에서 사람이 보이면 확정, 1장이면 보류(None). 1초 넘게 끊기면 다시 셈
        if received - self.people_last > 1:
            self.people_streak = 0
        self.people_last = received
        self.people_streak = self.people_streak + 1 if people else 0
        with self.lock:
            self.people_result = (received, None if self.people_streak == 1 else self.people_streak >= 2)
            if self.people_streak >= 2:
                # 관제 센터 요약: 사람이 새로 나타난 횟수(PEOPLE_COUNT_GAP_S 넘게 안 보였다가 다시 확정될 때만 1 증가)
                if received - self.people_seen_at > PEOPLE_COUNT_GAP_S:
                    today = date.today()
                    if self.people_day != today:
                        self.people_day, self.people_today = today, 0
                    self.people_today += 1
                self.people_seen_at = received
            self.people_now = (received, len(people))
        heads = [] if self.blur_faces else None
        self.frame_hand = False
        poses = [pose for person in people if (pose := self.person_pose(rgb, person.bounding_box, heads))]
        if heads is not None:
            with self.lock:
                # 한 장에서 잠깐 놓쳐도 1초 동안은 직전 머리 위치를 유지(블러가 깜빡이지 않게)
                if heads or received - self.faces[0] > 1:
                    self.faces = (received, heads)
        self.tracks = [t for t in self.tracks if received - t.seen <= 2 or received - t.last_event < 30]
        # Assign strongest overlaps first so two people cannot claim the same track.
        pairs = sorted(((overlap(p[0], t.box), i, j) for i, p in enumerate(poses)
                        for j, t in enumerate(self.tracks)), reverse=True)
        matched, used = {}, set()
        for score, i, j in pairs:
            if score >= .15 and i not in matched and j not in used:
                matched[i] = self.tracks[j]
                used.add(j)
        for j, track in enumerate(self.tracks):
            if j not in used:
                track.first = None
                track.upright_frames = 0
        fallen_boxes = []
        marked = None
        any_fallen = any(fallen for _, fallen, _ in poses)
        for i, (box, fallen, upright) in enumerate(poses):
            track = matched.get(i)
            if track is None:
                track = Track(box, received)
                self.tracks.append(track)
            if received - track.seen > 1:
                track.first = None
                track.upright_frames = 0
            track.box, track.seen = box, received
            track.upright_frames = track.upright_frames + 1 if upright else 0
            if track.upright_frames >= 2:
                track.reported = False
            if not fallen:
                track.first = None
                continue
            if track.reported or received - track.last_event < 30:
                if track.reported:
                    fallen_boxes.append(box)
                continue
            marked = self.annotated(rgb, [box])
            photo = (wall_time, width, height, box, marked)
            if track.first is None:
                track.first = photo
            else:
                if self.on_fall:
                    self.on_fall()  # 정지·경보·빨간 LED 명령
                # 두 번째 사진은 LED 가 바뀐 뒤(LED_PHOTO_DELAY_S 지난 첫 영상)에 찍음. 영상이 끊기면 확정 사진으로 대신 저장
                pending = {"kind": "fall", "slot": "pending", "box": lambda t=track: t.box,
                           "first": track.first, "fallback": photo, "due": received + LED_PHOTO_DELAY_S}
                with self.pending_lock:
                    self.pending = pending
                timer = Timer(LED_PHOTO_FALLBACK_S, self._flush_pending, args=(pending, None))
                timer.daemon = True
                timer.start()
                track.reported, track.last_event, track.first = True, received, None
                fallen_boxes.append(box)
        for pending in (self.pending, self.flame_pending):
            if pending and received >= pending["due"]:
                box = pending["box"]()
                self._flush_pending(pending, (wall_time, width, height, box,
                                              self.annotated(rgb, [box], pending["kind"])))
        # 같은 사람의 연속 두 자세를 확인한 프레임만 도움 요청에 사용합니다.
        person_boxes = []
        for person in people:
            b = person.bounding_box
            box = (max(0, b.origin_x), max(0, b.origin_y),
                   min(width - 1, b.origin_x + b.width), min(height - 1, b.origin_y + b.height))
            if all(overlap(box, f) < .3 for f in fallen_boxes):
                person_boxes.append(box)
        # 서 있는 사람: 직립 자세 두 장 연속, 또는 쓰러짐 박스와 겹치지 않는 세로로 긴 사람 박스(낮은 카메라라 몸 전체 관절이 안 잡힐 때)
        upright_now = any(t.seen == received and t.upright_frames >= 2 for t in self.tracks)
        tall_now = any((b[3] - b[1]) >= 1.3 * (b[2] - b[0]) for b in person_boxes)
        with self.lock:
            self.upright_at = received if upright_now else 0
            # 사람 인식이 한두 장 깜빡여도 끊기지 않게: 최근 HAND_WINDOW_S 안의 손 든 장면 수로 판단
            self.hand_times = [h for h in self.hand_times if received - h <= HAND_WINDOW_S]
            if self.frame_hand:
                self.hand_times.append(received)
            if any_fallen:
                self.fallen_seen = received
            if upright_now or tall_now:
                self.standing_seen = received
            self.boxes = (received, person_boxes, list(fallen_boxes))
        if fallen_boxes:
            preview = self.annotated(rgb, fallen_boxes)
            return "쓰러짐 의심", preview
        if not people:
            return "사람 미검출", jpeg
        return ("사람 확인" if poses else "사람 확인 · 자세 확인 불가"), jpeg

    def run(self):
        previous = 0
        try:
            while not self.feed.stop_event.wait(.03):
                seq, received, wall_time, jpeg = self.feed.latest()
                if seq == previous:
                    continue
                previous = seq
                if monotonic() - received > 1:
                    for track in self.tracks:
                        track.first = None
                        track.upright_frames = 0
                    with self.lock:
                        self.latest = 0, "감지 불가", None
                    continue
                try:
                    status, preview = self.process(received, wall_time, jpeg)
                except (RuntimeError, ValueError, cv2.error, OSError, sqlite3.Error) as error:
                    for track in self.tracks:
                        track.first = None
                    self.people_streak = 0
                    with self.lock:
                        self.people_result = None
                    status, preview = f"감지 처리 오류 · {error}", jpeg
                with self.lock:
                    self.latest = received, status, preview
        finally:
            self.close()

    def close(self):
        self.people.close()
        self.model.close()

    def people_stats(self):
        """관제 센터 요약: 지금 화면 속 사람 수(1초 넘게 묵으면 None), 오늘 사람이 새로 나타난 횟수."""
        with self.lock:
            (received, count), today, day = self.people_now, self.people_today, self.people_day
        return {"now": count if monotonic() - received <= 1 else None,
                "today": today if day == date.today() else 0}

    def person(self):
        """사람 감지·인사용 결과: True(연속 2장 확정)·False(없음)·None(보류·1초 넘게 묵음·감지 불가).
        영상이 고르지 않아 한두 장 놓쳐도 인사가 취소되지 않게, 마지막 확정 뒤 PERSON_HOLD_S 동안은 True 로 유지."""
        now = monotonic()
        with self.lock:
            result, seen_at = self.people_result, self.people_seen_at
        if now - seen_at <= PERSON_HOLD_S:
            return True
        return result[1] if result and now - result[0] <= 1 else None

    def box_font(self, width):
        """화면 박스 글씨: 영상 폭의 약 1/24(640px → 26px). 크기별로 한 번만 만듦."""
        size = max(18, width // 24)
        cache = self.__dict__.setdefault("_box_fonts", {})
        if size not in cache:
            try:
                cache[size] = ImageFont.truetype(str(Path(os.environ.get("WINDIR", "C:/Windows"))
                                                     / "Fonts/malgunbd.ttf"), size)
            except OSError:
                try:
                    cache[size] = ImageFont.truetype(str(Path(os.environ.get("WINDIR", "C:/Windows"))
                                                         / "Fonts/malgun.ttf"), size)
                except OSError:
                    cache[size] = ImageFont.load_default()
        return cache[size]

    def render(self, jpeg, boxes=True):
        """화면으로 내보낼 JPEG: 얼굴 블러(--blur-faces, 얼굴만) + 사람 바운딩 박스(에메랄드 '사람', 로즈 레드 '쓰러짐 의심').
        블러는 마지막으로 찾은 머리 위치를 3초까지 쓰고, 그보다 오래되면 흐리지 않음(시연용).
        박스는 1초 안의 감지 결과만 그림."""
        if jpeg is None:
            return None
        now = monotonic()
        with self.lock:
            face_time, heads = self.faces
            box_time, people, fallen = self.boxes
            flame_time, flames = self.flame_boxes
        heads = heads if self.blur_faces and heads and now - face_time <= 3 else []
        flames = flames if boxes and now - flame_time <= 1 else []
        if not (boxes and now - box_time <= 1):
            people, fallen = [], []
        fresh = bool(people or fallen or flames)
        if not heads and not fresh:
            return jpeg
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            return None
        h, w = image.shape[:2]
        if heads:
            soft_blur(image, [(max(0, x0), max(0, y0), min(w, x1), min(h, y1)) for x0, y0, x1, y1 in heads])
        if not fresh:
            ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 80])
            return data.tobytes() if ok else None
        picture = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        items = ([(b, PERSON_COLOR, "사람", False) for b in people]
                 + [(b, FALL_COLOR, self.label, True) for b in fallen]
                 + [(b, FLAME_COLOR, "불꽃 의심", True) for b in flames])
        picture = draw_boxes(picture, items, self.box_font(w))
        output = BytesIO()
        picture.save(output, format="JPEG", quality=90)
        return output.getvalue()

    def snapshot(self):
        with self.lock:
            received, status, jpeg = self.latest
        if monotonic() - received > 1:
            return "감지 불가", None
        return status, jpeg

    def _flame_step(self, bgr, rgb, received, wall_time, width, height):
        """불꽃 의심: 확정되면 on_flame(정지·주황 LED) → LED_PHOTO_DELAY_S 뒤 사진으로 사건 기록(쓰러짐과 같은 흐름)."""
        boxes, new = self.flame.update(bgr, received)
        with self.lock:
            self.flame_boxes = (received, boxes)
            if boxes:
                self.flame_seen = received
                self.flame_box = boxes[0]
        if not (new and boxes) or received - self.flame_last_event < FLAME_COOLDOWN_S:
            return
        self.flame_last_event = received
        photo = (wall_time, width, height, boxes[0], self.annotated(rgb, boxes[:1], "flame"))
        if self.on_flame:
            self.on_flame()
        pending = {"kind": "flame", "slot": "flame_pending", "box": lambda: self.flame_box,
                   "first": photo, "fallback": photo, "due": received + LED_PHOTO_DELAY_S}
        with self.pending_lock:
            self.flame_pending = pending
        timer = Timer(LED_PHOTO_FALLBACK_S, self._flush_pending, args=(pending, None))
        timer.daemon = True
        timer.start()

    def flame_now(self):
        """1초 안에 불꽃을 봤으면 True(LED 주황)."""
        with self.lock:
            return monotonic() - self.flame_seen <= 1.0

    def flame_gone_for(self):
        """마지막으로 불꽃을 본 뒤 지난 시간(초). 자동 해제 판단용."""
        with self.lock:
            return monotonic() - self.flame_seen

    def hand_raised(self):
        """최근 HAND_WINDOW_S 안에 손 든 장면이 HAND_FRAMES 장 이상이고 마지막이 1.5초 안이면 True(인사 신호)."""
        with self.lock:
            times = self.hand_times
            return (len(times) >= HAND_FRAMES and monotonic() - times[-1] <= 1.5
                    and times[-1] - times[-HAND_FRAMES] <= HAND_WINDOW_S)

    def release_evidence(self):
        """(마지막 쓰러짐 자세 시각, 마지막 서 있는 사람 시각) — monotonic. 경보 자동 해제 판단용."""
        with self.lock:
            return self.fallen_seen, self.standing_seen

    def scene_status(self):
        with self.lock:
            received, status, _ = self.latest
            if monotonic() - received > 1:
                return "감지 불가", False
            return status, received == self.upright_at and received > 0
