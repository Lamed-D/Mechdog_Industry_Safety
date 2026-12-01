# 로봇 설정값 (ai/protocol.md 8절). [가정] 표시 값은 실측 전 초기값.
# 로봇 B에 올릴 때는 ROBOT_ID 를 "B" 로 바꿉니다.
# Wi-Fi 이름·비밀번호는 secrets.py (커밋 금지, secrets.example.py 참고).

ROBOT_ID = "A"

CMD_PORT = 9100
TEL_PORT = 9101
LIDAR_TCP_PORT = 20108
PI_HOST = None          # None 이면 마지막으로 받아들인 HELLO 를 보낸 주소로 텔레메트리 전송

TEL_PERIOD_MS = 100
WATCHDOG_PERIOD_MS = 20  # 감시 주기, 50 ms 이하 (5.1절)
WIFI_RETRY_MS = 3000     # Wi-Fi 재접속 시도 간격 [가정]

LINK_TIMEOUT_MS = 600    # [가정]
MOVE_HOLD_MS = 600       # [가정]

# 호스트도 이 파일의 순수 상수를 가져옵니다. ms→초 변환은 호스트 경계에서만 합니다.
HOST_COMMAND_PERIOD_MS = 100
HOST_TEL_FRESH_MS = 400
HOST_TEL_UNKNOWN_MS = 1000
HOST_INTENT_MS = 300
HOST_SCAN_FRESH_MS = 300
HOST_HELLO_RETRY_MS = 500
ROLE_LEASE_MS = 1000
ROLE_RENEW_MS = 300
VISION_HTTP_PORT = 80
VISION_STREAM_PORT = 81

LOW_BATT_WARN_MV = 7000   # [가정] 셀당 3.5 V
LOW_BATT_LATCH_MV = 6600  # [가정] 셀당 3.3 V
LOW_BATT_RESET_MV = 6800  # [가정]
LOW_BATT_HOLD_MS = 2000   # [가정]
BATT_UNKNOWN_HOLD_MS = 3000  # [가정]
BATT_READ_PERIOD_MS = 200

# 동작 그룹 소요 시간 [가정]. 허용 목록(3.3절)에 있는 이름만.
ACTION_DURATION_MS = {
    "stand_four_legs": 2000,
    "normal_attitude": 2000,
    "sit_dowm": 3000,
    "go_prone": 3000,
    "nodding_motion": 3000,
    "scrape_a_bow": 4000,
}
DEFAULT_POSE_SETTLE_MS = 600  # [가정]
# 인사(POSE bow): 공식 transform 문서 예제 값(앞으로 15°, 500 ms)으로 숙임 → BOW_HOLD_MS 뒤 0° 로 세움 → BOW_RISE_MS 뒤 끝
BOW_PITCH_DEG = 15
BOW_MOVE_MS = 500
BOW_HOLD_MS = 500   # 숙인 채 머무는 시간(사용자 결정 0.9→0.5초)
BOW_RISE_MS = 700
ACTION_MIN_MS = 200           # 동작 시작 뒤 이 시간이 지나야 action_is_over() 를 믿음 [가정]

# 라이다 J5 -> TCP 중계(동결, 실물 미검증). 지금은 라이다를 노트북 USB에 꽂으므로 꺼 둡니다.
# 켜면 UART 버퍼 4 KB·TCP 서버만큼 메모리를 더 씁니다(본체는 Wi-Fi 뒤 여유가 거의 없음).
LIDAR_RELAY_ENABLED = False
LIDAR_UART_ID = 1
LIDAR_RX_PIN = 32
LIDAR_TX_PIN = 33
LIDAR_BAUD = 115200
LIDAR_RXBUF = 4096       # [가정]
LIDAR_PENDING_WARN_MS = 100  # [가정] TCP로 보내지 못한 묶음의 나이

# 비전 모듈 펌웨어가 카메라 안에서 인식을 하는지. 맞춤 영상 펌웨어(firmware/vision)는 False:
# 메인 보드의 공식 읽기는 늘 "결과 없음"이고, 쓰러진 사람 판단은 노트북이 영상으로 합니다.
VISION_RECOGNITION_ON_CAMERA = False
