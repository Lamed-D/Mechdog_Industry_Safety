# 부품 조립과 반복 루프. 하드웨어 모듈은 main.py 가 넘겨 줍니다.
# 실물(2026-11-22)에서 순정 펌웨어 + Wi-Fi 뒤에는 시스템 메모리(free heap 52 bytes)가 모자라 두 번째 스레드부터
# "can't create thread" 였습니다. 또 실물(2026-11-30, 로봇 B REPL)에서 제조사 action_run 이 안에서 스레드를 새로
# 만들다 같은 오류로 실패해 인사(동작 그룹)를 못 했습니다. 그래서 따로 띄우던 감시 스레드를 없애고, 감시(tick)를
# main.py 의 시작 스레드 run() 한 루프 안에서 WATCHDOG_PERIOD_MS 마다 돌려 동작 그룹용 스레드 자리를 비워 둡니다.
# 수신·전송은 막히지 않는(non-blocking) 호출이라 감시가 늦어지지 않는 것을 전제로 합니다(실물 미검증).

from comm import Link
from core import Robot
from motion import Motion

COMM_PERIOD_MS = 5
VISION_PERIOD_MS = 200
SONAR_PERIOD_MS = 100  # 제조사 예제는 80 ms


def make_lock():
    """동시 상태 변경을 직렬화합니다. 잠금을 만들 수 없으면 시작하지 않습니다."""
    try:
        import _thread
        return _thread.allocate_lock()
    except Exception as error:
        raise RuntimeError("safety lock unavailable") from error


def safe_reader(func):
    """읽기 함수가 None·예외를 내면 예외로 바꿔, core 가 '모름(NA)'으로 처리하게 합니다."""
    def read():
        value = func()
        if value is None:
            raise ValueError("no value")
        return value
    return read


class App:
    def __init__(self, cfg, dog, read_battery, read_tilt, network, socket, machine, clock,
                 ssid=None, password=None, lock=None, vision=None, sonar=None):
        self.cfg = cfg
        self.clock = clock
        self.motion = Motion(dog)
        self.lock = lock if lock is not None else make_lock()
        self.robot = Robot(cfg, self.motion, clock, read_battery, safe_reader(read_tilt), self.lock)
        self.link = Link(cfg, network, socket, clock, ssid, password)
        self.lidar = None  # 라이다 J5 중계(동결)는 LIDAR_RELAY_ENABLED 일 때만: UART 버퍼·TCP 서버가 메모리를 씀
        if getattr(cfg, "LIDAR_RELAY_ENABLED", False):
            from lidar_bridge import LidarBridge
            self.lidar = LidarBridge(cfg, machine, socket, clock)
        self.vision = vision
        self.next_vision_ms = None
        self.sonar = sonar
        self.next_sonar_ms = None
        self.next_watchdog_ms = None
        self.vision_status = {"status": "unknown", "reason": "not_read"}
        self.ready = False
        self.startup_failed = False

    def start(self, start_main):
        if self.ready or self.startup_failed:
            raise RuntimeError("startup already attempted; restart required")
        try:
            self.motion.stop()
            # 감시는 run() 루프 안에서 돌림(스레드를 만들지 않음). start_main 인자는 main.py 호환을 위해 받기만 함
            self.link.start()
            self._update_conditions()
            self.ready = True
        except BaseException:
            self.startup_failed = True
            try:
                self.robot.fail_safe()
            except Exception:
                pass
            raise

    def _update_conditions(self):
        lidar = self.lidar
        conditions = (("pm_on", self.link.pm_on),
                      ("lidar_uart", lidar is not None and not lidar.uart_ok()),
                      ("lidar_backlog", lidar is not None and lidar.backlogged()))
        with self.lock:
            for word, active in conditions:
                if active:
                    self.robot.conditions.add(word)
                else:
                    self.robot.conditions.discard(word)

    # --- 한 단계 (테스트가 직접 부름) ---
    def comm_step(self):
        self.link.service()
        self._update_conditions()
        for data, addr in self.link.poll():
            self.robot.handle(data, addr)
        if self.robot.telemetry_due():
            dest = self.robot.telemetry_dest()
            line = self.robot.telemetry()
            self.link.send(line, dest)
            role = self.robot.role_status()
            if role is not None:
                self.link.send(role, dest)

    def watchdog_step(self):
        self.robot.tick(self.link.connected())

    def lidar_step(self):
        self.lidar.service(self.link.connected())

    def vision_step(self):
        # IIC(2) camera read is outside the safety lock and never issues motion.
        self.vision_status = self.vision.read_face()

    def vision_failed(self):
        self.vision_status = {"status": "unknown", "reason": "camera_read_failed"}

    def main_step(self):
        """시작 스레드 한 바퀴: 명령·텔레메트리, (켜져 있으면) 라이다 중계, 200 ms 마다 비전 읽기.
        부분마다 실패 처리를 따로 해서, 라이다·비전 문제로 로봇을 멈추지 않습니다(통신 실패만 fail_safe)."""
        try:
            self.comm_step()
        except Exception as error:
            # 오류 내용을 편집기 화면(REPL)에 남김. 실물(로봇 B): 인사 동작 스레드가 뜬 직후 0.1초 만에 link_lost 래치
            # → 동작 중 메모리가 모자라 송수신이 실패하는 것으로 의심. 동작 그룹 진행 중에는 이번 주기만 건너뛰고,
            # 통신이 계속 죽어 있으면 동작 최대 시간 뒤 감시가 원래대로 link_lost 래치함
            print("comm_step error:", repr(error))
            if not self.robot.busy():
                self.robot.fail_safe()
        now = self.clock.ticks_ms()
        if self.next_watchdog_ms is None or self.clock.ticks_diff(now, self.next_watchdog_ms) >= 0:
            # 감시(통신 끊김·배터리·동작 종료·이동 유효시간)를 같은 루프에서 WATCHDOG_PERIOD_MS 마다
            self.next_watchdog_ms = self.clock.ticks_add(now, self.cfg.WATCHDOG_PERIOD_MS)
            try:
                self.watchdog_step()
            except Exception as error:
                print("watchdog error:", repr(error))
                self.robot.fail_safe()
        if self.lidar is not None:
            try:
                self.lidar_step()
            except Exception:
                self.lidar.stop()
        if self.sonar is not None:
            self.sonar_step()
        if self.vision is not None:
            now = self.clock.ticks_ms()
            if self.next_vision_ms is None or self.clock.ticks_diff(now, self.next_vision_ms) >= 0:
                self.next_vision_ms = self.clock.ticks_add(now, VISION_PERIOD_MS)
                try:
                    self.vision_step()
                except Exception:
                    self.vision_failed()

    def sonar_step(self):
        """LED 요청이 있으면 적용하고, 100 ms 마다 거리를 읽어 텔레메트리에 넣습니다(표시용)."""
        rgb, self.robot.led_request = self.robot.led_request, None
        if rgb is not None:
            self.sonar.set_rgb(*rgb)
        now = self.clock.ticks_ms()
        if self.next_sonar_ms is None or self.clock.ticks_diff(now, self.next_sonar_ms) >= 0:
            self.next_sonar_ms = self.clock.ticks_add(now, SONAR_PERIOD_MS)
            self.robot.sonar_mm = self.sonar.read_mm()  # 실패는 None(NA)

    def run(self):
        """start() 뒤 main.py 가 부릅니다. 돌아오지 않으며, 중단·예외 시 fail_safe 후 예외를 올립니다."""
        self._forever(self.main_step, COMM_PERIOD_MS, self.robot.fail_safe)

    # --- 반복 루프 ---
    def _forever(self, step, period_ms, on_error):
        try:
            while not self.startup_failed:
                try:
                    if self.ready:  # 모든 루프 등록 전에 명령 처리를 시작하지 않음
                        step()
                except Exception:
                    on_error()
                self.clock.sleep_ms(period_ms)  # 다른 루프에 차례를 넘김
        finally:
            self.robot.fail_safe()  # 동작 그룹도 정지하고 사람 RESET 전까지 래치

    def watchdog_loop(self):
        self._forever(self.watchdog_step, self.cfg.WATCHDOG_PERIOD_MS, self.robot.fail_safe)
