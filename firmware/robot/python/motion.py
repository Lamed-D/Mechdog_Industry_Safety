# 로봇을 움직이는 호출은 모두 여기 모읍니다. 공식 MechDog API만 씁니다(ai/mechdog-api.md 3절).

STEP_MIN, STEP_MAX = -100, 100
ANGLE_MIN, ANGLE_MAX = -60, 60  # angle 프로젝트 상한 ±60 (ai/mechdog-api.md 3.1절)


class Motion:
    def __init__(self, dog):
        self.dog = dog

    def stop(self):
        self.dog.move(0, 0)  # 전용 정지 함수 없음. 정지는 항상 이 호출

    def move(self, step, angle):
        if not (STEP_MIN <= step <= STEP_MAX and ANGLE_MIN <= angle <= ANGLE_MAX):
            raise ValueError("move out of range")
        self.dog.move(step, angle)

    def action(self, name):
        # 실물(로봇 B REPL): action_run 은 안에서 스레드를 새로 만들고, 메모리가 모자라면
        # "OSError: can't create thread" 를 냄. 부르기 직전에 메모리를 한 번 정리함.
        try:
            import gc
            gc.collect()
        except Exception:
            pass
        self.dog.action_run(name)

    def lean(self, pitch_deg, time_ms):
        # 몸체 앞뒤 기울기(공식 transform, ai/mechdog-api.md 4.2 문서 예제: [0, 15, 0] 500 ms = 앞으로 기울기).
        # 축 방향이 문서 안에서 엇갈림(주석 Roll / 본문 앞으로) → 실물 확인 전 작은 값만. 0 이면 원래대로
        if not (-15 <= pitch_deg <= 15):
            raise ValueError("lean out of range")
        self.dog.transform([0, 0, 0], [0, pitch_deg, 0], time_ms)

    def stop_action(self):
        # 실행 중인 동작 그룹 멈추기(제조사 예제). 실물 확인 전이므로 항상 stop() 과 함께 부릅니다.
        self.dog.stop_action()

    def action_over(self):
        return self.dog.action_is_over()

    def default_pose(self):
        self.dog.set_default_pose()
