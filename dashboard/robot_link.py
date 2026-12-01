"""Transport-independent v0 command scheduler. No networking or hardware at import."""
from dataclasses import dataclass
import math
import re
import secrets
import time
from dashboard.roles import CODES, parse_role_status
from firmware.robot.python import config as settings, proto as wire

MAX_SEQ = wire.MAX_SEQ
WARN = set(wire.WARN_ORDER)


def integer(value):
    if not re.fullmatch(r"[0-9]+", value):
        raise ValueError("invalid unsigned integer")
    return int(value)


@dataclass(frozen=True)
class Telemetry:
    robot: str
    tseq: int
    last_seq: int
    state: str
    latched: bool
    reason: str
    battery_mv: int | None
    tilt: tuple
    uptime_ms: int
    boot_id: str
    warnings: frozenset
    sonar_mm: int | None = None  # 초음파 거리. None = NA
    has_sonar: bool = False      # TEL 에 초음파 필드가 있음 = LED 명령 지원(MicroPython 판)
    has_tone: bool = False
    tone_seq: int = 0


def parse_telemetry(data):
    start = data.find(b"TEL|")
    end = data.find(b"$", start)
    if start < 0 or end < 0 or end - start + 1 > wire.MAX_TEL_LEN:
        raise ValueError("invalid telemetry framing")
    text = data[start:end + 1].decode("ascii")
    if any(ord(c) <= 32 for c in text):
        raise ValueError("invalid whitespace")
    fields = text.split("|")
    if len(fields) < 14 or fields[-1] != "$":
        raise ValueError("invalid telemetry field count")
    _, robot, tseq, seq, state, latched, reason, battery, x, y, uptime, boot, warn = fields[:13]
    if robot not in ("A", "B") or state not in ("idle", "moving", "action", "stopped"):
        raise ValueError("invalid robot or state")
    if latched not in ("0", "1") or reason not in ("none", "boot", "estop", "link_lost", "low_battery", "bad_cmd"):
        raise ValueError("invalid latch")
    if (latched == "1") != (state == "stopped") or (latched == "0") != (reason == "none"):
        raise ValueError("inconsistent latch state")
    if boot != "-" and not re.fullmatch(r"[a-zA-Z0-9]{1,16}", boot):
        raise ValueError("invalid boot id")
    volts = None if battery == "NA" else integer(battery)
    if volts is not None and volts <= 0:
        raise ValueError("invalid battery")
    tilt = []
    for value in (x, y):
        if value == "NA":
            tilt.append(None)
        elif re.fullmatch(r"-?[0-9]+(?:\.[0-9])?", value) and math.isfinite(float(value)):
            tilt.append(float(value))
        else:
            raise ValueError("invalid tilt")
    warnings = frozenset() if warn == "none" else frozenset(warn.split(","))
    if not warnings <= WARN or integer(seq) > MAX_SEQ:
        raise ValueError("invalid warnings or sequence")
    has_sonar = len(fields) >= 15  # 선택 필드: 초음파 mm 또는 NA (예전 펌웨어·Arduino 판에는 없음)
    sonar = None if not has_sonar or fields[13] == "NA" else integer(fields[13])
    return Telemetry(robot, integer(tseq), integer(seq), state, latched == "1", reason,
                     volts, tuple(tilt), integer(uptime), boot, warnings, sonar, has_sonar,
                     len(fields) >= 17 and fields[14] == "tone",
                     integer(fields[15]) if len(fields) >= 17 and fields[14] == "tone" else 0)


class RobotLink:
    """Call step at >=10Hz. send(bytes) is injected; no implicit reset or movement."""
    def __init__(self, robot, send, *, clock=time.monotonic, boot_id=None, require_scan=True):
        if robot not in ("A", "B"):
            raise ValueError("unknown robot")
        self.robot, self.send, self.clock = robot, send, clock
        self.boot_id = boot_id or secrets.token_hex(8)
        if not re.fullmatch(r"[a-zA-Z0-9]{1,16}", self.boot_id):
            raise ValueError("invalid boot id")
        self.require_scan = require_scan
        self.latest = None
        self.last_seen = self.last_scan = -math.inf
        self.seq = 0
        self.next_send = self.next_hello = -math.inf
        self.intent = None
        self.emergency = False
        self.pending_reset = False
        self.reset_retry = None
        self.last_acked = 0
        self.ack_wait_since = None
        self.fault = None
        self.role_request = None
        self.role_ack = None
        self.role_seen = self.next_role = -math.inf
        self.pending_led = None
        self.led = None  # 마지막으로 보낸 LED 색 (r, g, b)

    def observe(self, data):
        if data.startswith(b"ROLE|"):
            value = parse_role_status(data)
            if (value.robot != self.robot or value.boot_id != self.boot_id or self.role_request is None
                    or (value.term, value.code) != self.role_request[:2]):
                return False
            if self.role_ack is not None and value.tseq <= self.role_ack.tseq:
                return False
            self.role_ack, self.role_seen = value, self.clock()
            return True
        value = parse_telemetry(data)
        if value.robot != self.robot:
            return False
        if value.boot_id != self.boot_id:
            self.latest = None
            self.role_ack = None
            self.intent = None
            self.pending_reset = False
            self.reset_retry = None
            return False
        if self.latest and value.tseq <= self.latest.tseq and value.uptime_ms < self.latest.uptime_ms:
            # 재부팅과 크게 지연된 옛 패킷을 확정 구별할 수 없으면 멈추고 새 세션으로 확인합니다.
            self._link_fault("robot_restarted")
            self.boot_id = secrets.token_hex(8)  # 인증 키가 아닌 공개 프로토콜 세션 ID
            self.latest = self.role_ack = None
            self.seq = self.last_acked = 0
            self.ack_wait_since = None
            self.last_seen = self.last_scan = -math.inf
            self.next_send = self.next_hello = self.next_role = -math.inf
            return False
        if self.latest and (value.tseq <= self.latest.tseq or value.uptime_ms < self.latest.uptime_ms):
            return False
        if value.last_seq > self.seq or value.last_seq < self.last_acked:
            self.intent = None
            return False
        now = self.clock()
        if self.latest is not None and now - self.last_seen >= settings.HOST_TEL_FRESH_MS / 1000:
            self._link_fault("telemetry_stale")
        if value.last_seq > self.last_acked:
            self.last_acked = value.last_seq
            self.ack_wait_since = None if value.last_seq == self.seq else now
        if self.reset_retry is not None and value.last_seq == self.seq:
            self.reset_retry = None
        self.latest, self.last_seen = value, self.clock()
        self.seq = max(self.seq, value.last_seq)
        return True

    def assign_role(self, term, role):
        if role not in CODES or isinstance(term, bool) or not isinstance(term, int) or not 1 <= term <= MAX_SEQ:
            raise ValueError("invalid role assignment")
        self.role_request = (term, CODES[role])
        self.role_ack = None
        self.next_role = -math.inf

    def confirmed_role(self):
        ack = self.role_ack
        age = self.clock() - self.role_seen
        if self.emergency or not self.fresh() or ack is None or not 0 <= age < min(settings.HOST_TEL_FRESH_MS / 1000, ack.remaining_ms / 1000):
            return "unknown"
        return next(name for name, code in CODES.items() if code == ack.code)

    def _link_fault(self, reason):
        if not self.emergency:
            self.estop()
        self.fault = reason

    def mark_scan(self, valid):
        self.last_scan = self.clock() if valid else -math.inf
        if not valid:
            self.intent = None

    def move(self, step, angle):
        if any(isinstance(v, bool) or not isinstance(v, int) for v in (step, angle)):
            raise ValueError("integer motion only")
        if not (-100 <= step <= 100 and -60 <= angle <= 60):
            raise ValueError("motion out of range")
        self.intent = (step, angle, self.clock() + settings.HOST_INTENT_MS / 1000)

    def estop(self):
        self.emergency = True
        self.intent = None
        self.pending_reset = False
        self.reset_retry = None
        self.next_send = -math.inf

    def stop(self):
        self.intent = None
        self.pending_reset = False
        self.reset_retry = None
        self.next_send = -math.inf

    def request_reset(self):
        if not self.fresh() or not self.latest.latched or self.latest.battery_mv is None or self.latest.battery_mv < settings.LOW_BATT_RESET_MV:
            raise ValueError("reset requires fresh latched telemetry and adequate battery")
        self.emergency = False
        self.intent = None
        self.pending_reset = True
        self.reset_retry = None
        self.next_send = -math.inf
        self.ack_wait_since = None
        self.fault = None

    def set_led(self, r, g, b):
        """초음파 센서 LED 색. 움직이지 않는 명령이라 잠김 중에도 보냄. 지원하는 펌웨어만."""
        rgb = (r, g, b)
        if any(isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 255 for v in rgb):
            raise ValueError("r, g, b 는 0~255 정수")
        if not self.fresh() or not self.latest.has_sonar:
            raise ValueError("로봇 연결·초음파 지원 펌웨어를 확인하세요")
        self.pending_led = rgb
        self.next_send = -math.inf

    def fresh(self):
        return self.latest is not None and 0 <= self.clock() - self.last_seen < settings.HOST_TEL_FRESH_MS / 1000

    def status(self):
        if self.latest is None or self.clock() - self.last_seen >= settings.HOST_TEL_UNKNOWN_MS / 1000:
            return "unknown"
        return self.latest.state

    def _command(self, name, *args):
        if self.seq >= MAX_SEQ:
            self.emergency = True
            name, args = "ESTOP", ()
        else:
            self.seq += 1
        return ("CMD|%s|%s|%d|%s" % (name, self.robot, self.seq,
                "|".join(str(v) for v in args) + ("|" if args else "")) + "$").encode("ascii")

    def _hello(self):
        self.next_hello = self.clock() + settings.HOST_HELLO_RETRY_MS / 1000
        return ("CMD|HELLO|%s|%s|%d|$" % (self.robot, self.boot_id, wire.PROTO_VERSION)).encode()

    def _idle_command(self):
        return self._command("STOP")

    def step(self):
        now = self.clock()
        if now < self.next_send:
            return
        self.next_send = now + settings.HOST_COMMAND_PERIOD_MS / 1000  # No catch-up bursts.
        if self.latest is not None and not self.fresh():
            self._link_fault("telemetry_stale")
        if self.ack_wait_since is not None and now - self.ack_wait_since >= settings.LINK_TIMEOUT_MS / 1000:
            self._link_fault("ack_stalled")
        if self.emergency and self.pending_led is not None and self.fresh():
            # LED 는 움직이지 않는 명령이라 비상 정지 중에도 한 번 끼워 보냄(본체는 잠김 중에도 LED 를 받음).
            # 다음 주기부터 다시 ESTOP 을 보냄. 비상 정지 직전 색(예: 초록)이 남아 있던 문제 수정
            payload = self._command("LED", *self.pending_led)
            self.led, self.pending_led = self.pending_led, None
        elif self.emergency:
            payload = self._command("ESTOP")
        elif not self.fresh():
            self.intent = None
            self.pending_reset = False
            self.reset_retry = None
            if now >= self.next_hello:
                payload = self._hello()
            else:
                payload = self._command("STOP")
        elif self.pending_reset:
            self.pending_reset = False
            payload = self._command("RESET")
            self.reset_retry = payload
        elif self.reset_retry is not None:
            payload, self.reset_retry = self.reset_retry, None
        elif self.role_request is not None and now >= self.next_role:
            term, code = self.role_request
            payload = self._command("ROLE", self.boot_id, term, code, settings.ROLE_LEASE_MS)
            self.next_role = now + settings.ROLE_RENEW_MS / 1000
        elif self.pending_led is not None:
            payload = self._command("LED", *self.pending_led)  # 한 번만. 이동 중이면 다음 주기에 MOVE 계속
            self.led, self.pending_led = self.pending_led, None
        elif self.latest.latched:
            self.intent = None
            payload = self._command("PING")
        elif (self.intent and now < self.intent[2] and self.latest.state != "action"
              and self.latest.battery_mv is not None and self.latest.battery_mv >= settings.LOW_BATT_WARN_MV
              and not self.latest.warnings.intersection({"batt_unknown", "batt_low", "lidar_uart", "lidar_backlog", "proto"})
              and (not self.require_scan or 0 <= now - self.last_scan < settings.HOST_SCAN_FRESH_MS / 1000)):
            payload = self._command("MOVE", *self.intent[:2])
        else:
            self.intent = None
            payload = self._idle_command()
        messages = [payload]
        if self.emergency and not self.fresh() and now >= self.next_hello:
            messages.append(self._hello())  # ESTOP을 먼저 보내고, 래치를 유지하며 TEL 목적지만 확인
        failure = None
        for message in messages:
            try:
                self.send(message)
                # Discovery STOPs can be sent before anyone has accepted HELLO.
                if (self.last_seen != -math.inf and b"|HELLO|" not in message
                        and self.ack_wait_since is None):
                    self.ack_wait_since = now
            except Exception as error:
                failure = error  # 첫 송신 실패도 다음 정지/핸드셰이크 시도를 막지 않음
        if failure is not None:
            self._link_fault("send_failed")
            self.latest = None
            raise failure

    def close(self):
        self.intent = None
        self.send(self._command("STOP"))


def main():
    import argparse
    from dashboard.udp_transport import UdpTransport
    parser = argparse.ArgumentParser(description="Status-only v0 link: HELLO/STOP, never RESET/MOVE")
    parser.add_argument("--robot", choices=("A", "B"), required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--receive-port", type=int, default=settings.TEL_PORT)
    parser.add_argument("--allow-real", action="store_true")
    args = parser.parse_args()
    transport = UdpTransport(args.host, receive_port=args.receive_port, allow_real=args.allow_real)
    link = RobotLink(args.robot, transport.send)
    try:
        while True:
            for data in transport.receive():
                try:
                    if link.observe(data):
                        print(link.robot, link.status(), "latched=", link.latest.latched)
                except ValueError:
                    link.intent = None
            link.step()
            time.sleep(0.02)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            link.close()
        finally:
            transport.close()


if __name__ == "__main__":
    main()
