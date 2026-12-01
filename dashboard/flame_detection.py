"""카메라 영상에서 불꽃(촛불·라이터 크기) 의심 영역을 찾습니다. 시연용이며 화재 감지기가 아닙니다.

판단(실물 미검증, 값은 [가정]):
- 색: 밝고(V≥180) 채도 있는(S≥70) 빨강~노랑(H≤35 또는 ≥170) 픽셀 + 그 옆의 하얀 심지(V≥245, S<70)
- 모양: 덩어리 넓이가 작은 화면(가로 320) 기준 6픽셀 이상, 화면의 4% 이하, 색 픽셀이 20% 이상
- 깜빡임: 같은 자리(가까운 중심)에서 0.8초 넘게, 4장 이상 보이고, 넓이 변동(표준편차/평균)이 0.06 이상
  → 전등·주황색 물건처럼 가만히 있는 것은 넓이가 거의 안 바뀌어 걸러짐
연기·화면 밖 불·열은 감지하지 못합니다.
"""
from math import hypot

import cv2
import numpy as np

WORK_WIDTH = 320
MIN_AREA = 6
MAX_AREA_RATIO = .04
COLOR_RATIO = .2
CONFIRM_S = .8
CONFIRM_FRAMES = 4
FLICKER_CV = .06
HISTORY_S = 2.0
FORGET_S = 1.0
BOX_SCALE = 2.0  # 화면·사진의 불꽃 박스 크기(감지한 덩어리의 2배)


def flame_blobs(bgr):
    """(작은 화면 기준 박스, 넓이, 중심) 목록과 원래 크기로 돌리는 배율."""
    h, w = bgr.shape[:2]
    scale = WORK_WIDTH / w if w > WORK_WIDTH else 1.0
    small = cv2.resize(bgr, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA) if scale != 1 else bgr
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    colored = (val >= 180) & (sat >= 70) & ((hue <= 35) | (hue >= 170))
    core = (val >= 245) & (sat < 70)
    near = cv2.dilate(colored.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
    mask = (colored | (core & near)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
    max_area = MAX_AREA_RATIO * mask.shape[0] * mask.shape[1]
    blobs = []
    for i in range(1, count):
        x, y, bw, bh, area = stats[i]
        if area < MIN_AREA or area > max_area:
            continue
        if colored[labels == i].mean() < COLOR_RATIO:
            continue
        blobs.append(((x, y, x + bw, y + bh), float(area), tuple(centroids[i])))
    return blobs, scale


class FlameTracker:
    """프레임마다 update(). 같은 자리의 덩어리를 이어 보고, 깜빡이며 계속 보이면 '불꽃'으로 확정."""

    def __init__(self):
        self.tracks = []  # dict(center, box, hist=[(t, area)], first, last, confirmed)

    def update(self, bgr, received):
        """(이번 장면의 확정 불꽃 박스 목록(원래 좌표), 새로 확정됐는지)."""
        blobs, scale = flame_blobs(bgr)
        full_h, full_w = bgr.shape[:2]
        used = set()
        for box, area, center in sorted(blobs, key=lambda b: -b[1]):
            size = max(box[2] - box[0], box[3] - box[1])
            best = None
            for i, track in enumerate(self.tracks):
                if i in used:
                    continue
                d = hypot(center[0] - track["center"][0], center[1] - track["center"][1])
                if d <= max(20, 1.5 * size) and (best is None or d < best[0]):
                    best = (d, i)
            if best is None:
                self.tracks.append({"center": center, "box": box, "hist": [(received, area)],
                                    "first": received, "last": received, "confirmed": False})
                used.add(len(self.tracks) - 1)
            else:
                track = self.tracks[best[1]]
                track.update(center=center, box=box, last=received)
                track["hist"].append((received, area))
                used.add(best[1])
        for track in self.tracks:
            track["hist"] = [h for h in track["hist"] if received - h[0] <= HISTORY_S]
        self.tracks = [t for t in self.tracks if received - t["last"] <= FORGET_S]
        new, boxes = False, []
        for track in self.tracks:
            if not track["confirmed"]:
                areas = [a for _, a in track["hist"]]
                if (received - track["first"] >= CONFIRM_S and len(areas) >= CONFIRM_FRAMES
                        and np.std(areas) / max(np.mean(areas), 1e-6) >= FLICKER_CV):
                    track["confirmed"] = new = True
            if track["confirmed"] and track["last"] == received:
                # 작은 촛불도 화면에서 잘 보이게 박스를 불꽃 중심 기준 가로·세로 BOX_SCALE 배로 키움(최소 12픽셀)
                x0, y0, x1, y1 = track["box"]
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                hw = max(x1 - x0, 12) * BOX_SCALE / 2
                hh = max(y1 - y0, 12) * BOX_SCALE / 2
                boxes.append((max(0, int((cx - hw) / scale)), max(0, int((cy - hh) / scale)),
                              min(full_w - 1, int((cx + hw) / scale)), min(full_h - 1, int((cy + hh) / scale))))
        return boxes, new
