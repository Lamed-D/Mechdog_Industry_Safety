# 로봇 ↔ 노트북 통신 규약 v0

로봇(MechDog 메인 ESP32)과 그 로봇을 맡은 Windows 노트북(호스트) 사이의 메시지 규약입니다. **코드가 따르는 명세**입니다.
규약을 바꿀 때는 이 문서를 먼저 고치고, 로봇·노트북 코드를 같은 PR에서 맞춥니다.

| 쪽 | 구현 |
| --- | --- |
| 로봇 MicroPython | [`firmware/robot/python/`](../firmware/robot/python/) (`proto.py` 와이어 상수·파서, `core.py` 처리·래치, `comm.py` 네트워크, `roles.py` 역할, `lidar_bridge.py` 라이다 중계) |
| 로봇 Arduino 판 | [`firmware/robot/arduino/`](../firmware/robot/arduino/) — 같은 규약([firmware.md](firmware.md)) |
| 호스트(노트북) | [`dashboard/robot_link.py`](../dashboard/robot_link.py)(명령 스케줄러·TEL 파서), [`dashboard/udp_transport.py`](../dashboard/udp_transport.py), [`dashboard/roles.py`](../dashboard/roles.py), [`dashboard/lidar/`](../dashboard/lidar/) |
| 공통 설정 | [`firmware/robot/python/config.py`](../firmware/robot/python/config.py)가 단일 출처. 호스트도 이 순수 모듈과 같은 폴더 `proto.py`만 import(하드웨어 모듈 import 금지). 시간은 ms로 두고 호스트 경계에서 초로 변환 |

현재 구성은 **로봇 1대 + 노트북 1대**입니다. 로봇 ID `A`/`B`와 역할(12절)은 앞으로 두 대 협업용으로 규약·코드에 들어 있습니다.
실물 로봇마다 명령을 보내는 프로세스는 **하나**만 둡니다(두 프로세스가 같은 로봇에 HELLO하면 세션이 충돌).

관련: [mechdog-api.md](mechdog-api.md)(공식 API·통신 예외), [hardware.md](hardware.md)(배선·전원), [dashboard.md](dashboard.md)(PC 화면), [lidar-frozen.md](lidar-frozen.md)

표기: **[가정]** 실측 전 초기값(실물에서 재고 고칩니다). **[확인 필요]** 실물에서 동작 확인이 필요한 것.

---

## 1. 한눈에 보기

| 채널 | 방향 | 방식 | 포트 | 주기 |
| --- | --- | --- | --- | --- |
| 명령 | 노트북 → 로봇 | UDP, 텍스트 한 줄 | 9100 | **10 Hz 고정**(변화 없어도 보냄) |
| 텔레메트리 | 로봇 → 노트북 | UDP, 텍스트 한 줄 | 9101 | 10 Hz |
| 역할 ACK | 로봇 → 노트북 | UDP, 텍스트 한 줄 | 9101 | 역할 명령을 받을 때(12절) |
| 라이다 원시 데이터 | 로봇(서버) ↔ 노트북(클라이언트) | TCP, 바이트 그대로 양방향 | 20108 | 연속 |
| 카메라 영상 | 비전 모듈(서버) → 노트북 | HTTP MJPEG·JPEG·JSON(11절) | 81, 80 | 연속 / 요청 시 |

핵심 원칙

1. **판단은 노트북, 동작과 정지는 로봇.** 로봇은 받은 명령을 공식 API로 실행만 하고, 명령이 끊기면 스스로 멈춥니다.
2. **멈추는 쪽이 기본값.** 모르는 메시지, 범위 밖 값, 통신 끊김, 낮은 배터리는 모두 정지 쪽으로 처리합니다.
3. **노트북은 텔레메트리만 믿습니다.** "정지시켰다", "래치를 풀었다"는 노트북의 기억이 아니라 로봇이 보고한 값으로 판단합니다.

## 2. 공통 형식 (명령·텔레메트리)

제조사 시리얼 통신 예제와 같은 **"시작어 `|` 필드 … `|` `$`"** 형식입니다.

```text
명령:        CMD|<이름>|<robot_id>|<seq>|<인자...>|$
텔레메트리:  TEL|<robot_id>|<tseq>|...|<warn>|$
```

- 시작어는 명령 `CMD`, 텔레메트리 `TEL`(역할 ACK는 `ROLE`, 12절). 마지막 필드는 항상 `$`.
- 명령의 둘째 필드가 명령 이름(`MOVE`, `STOP`, …, 대문자). 숫자 기능 코드 대신 이름을 씁니다.
- UDP 데이터그램 하나에 메시지 **하나**. 인코딩 ASCII. `$` 뒤의 `\n`(또는 `\r\n`)은 있어도 없어도 됩니다.
- 받는 쪽은 **처음 나오는 시작어부터 그 뒤 처음 나오는 `$`까지** 잘라 `|`로 나눕니다. 앞뒤 바이트는 무시. 시작어나 `$`가 없으면 잘못된 메시지.
- 필드 안에 `|`, `$`, 공백을 쓰지 않습니다(텔레메트리 `warn`만 쉼표로 여러 값).
- 명령 최대 **64바이트**, 텔레메트리 최대 **160바이트**, 역할 ACK 최대 96바이트(`$`까지). 넘으면 잘못된 메시지.
- 정수는 10진수 ASCII(부호 `-` 허용, `+`·소수점·앞뒤 공백 불가). 실수는 소수점 아래 1자리까지(`-12.5`).
- 값을 모를 때(센서 읽기 실패)는 숫자 대신 `NA`. `0`으로 바꾸지 않습니다.

### 2.1 로봇 ID

| ID | 뜻 |
| --- | --- |
| `A`, `B` | 로봇 A, 로봇 B. 로봇별로 `config.py`의 `ROBOT_ID`에 고정(업로드 파일 생성기가 로봇별로 씀) |
| `*` | 모든 로봇. **`STOP`·`ESTOP`에서만** 허용(전체 정지) |

- 자기 ID가 아닌 메시지는 조용히 버립니다(정지·래치 없음).
- `STOP`·`ESTOP` 외의 명령에 `*`를 쓰면 잘못된 명령(4.4절).

### 2.2 순번 `seq`와 `boot_id`

- `seq`: 노트북이 붙이는 0 이상 정수(최대 2147483647), 로봇마다 따로 **1씩 단조 증가**. 같은 seq를 두 번 쓰지 않습니다.
- 로봇은 마지막으로 받아들인 seq(`last_cmd_seq`) **이하인 명령을 버립니다**(늦게 온 옛 명령 차단). 버린 명령은 감시 타이머를 갱신하지 않습니다.
  예외: `STOP`·`ESTOP`은 seq가 낮아도 실행합니다.
- `boot_id`: 노트북 프로그램이 시작할 때마다 새로 만드는 값(영문·숫자 1~16자). seq 넘침은 다루지 않습니다(10 Hz로 약 6.8년).

**노트북 재시작 절차 (`HELLO`)**

1. 노트북 프로그램이 시작하면 새 `boot_id`를 만들고 `CMD|HELLO|<robot_id>|<boot_id>|0|$`을 보냅니다(`0`은 규약 버전).
   `HELLO`는 seq 자리에 `boot_id`가 들어가는 유일한 명령입니다.
2. 이동·동작·자세 처리 중 HELLO를 받으면 같은 ID라도 동작 중단과 이동 정지를 시도하고 `link_lost`로 래치합니다(기존 `estop` 사유는 유지).
   복구 HELLO가 실행 중 동작의 생존 신호로 쓰이지 않게 하려는 것입니다.
   `boot_id`가 다르면 `last_cmd_seq`를 0으로 되돌리고 새 ID를 기억하며 활성 역할도 버립니다.
   HELLO는 어떤 래치도 풀지 않으며, 같은 ID이면 순번을 되돌리지 않습니다.
3. 로봇은 다음 텔레메트리부터 새 `boot_id`를 보고합니다. 노트북은 텔레메트리의 `boot_id`가 자기 값과 같아진 것을 본 뒤
   seq 1부터 명령을 보냅니다. 같아질 때까지 `HELLO`를 0.5초(`HOST_HELLO_RETRY_MS`)마다 다시 보냅니다.
4. 로봇은 `boot_id`를 모르는 상태(부팅 직후)에서는 `HELLO` 외의 명령 중 `STOP`·`ESTOP`만 실행합니다.
5. 초기 ESTOP·단절 복구 때 호스트는 ESTOP을 먼저 시도하고, TEL이 없으면 0.5초 간격 HELLO도 보냅니다(TEL 목적지 확인용, 자동 RESET 없음).
   한쪽 송신 실패로 다른 쪽 송신을 생략하지 않습니다.
6. TEL 순번과 uptime이 함께 뒤로 가면 호스트는 로봇 재부팅/지연 패킷을 의심해 ESTOP을 래치하고 새 세션 ID를 정합니다.
   이전 ACK·스캔·역할 확인을 버리고, 새 세션의 신선한 래치 TEL을 받은 뒤 사람 RESET을 기다립니다.

규약 버전이 `0`이 아니면 로봇은 `HELLO`를 받아들이지 않고 `warn`에 `proto`를 남깁니다.

## 3. 명령 (노트북 → 로봇, UDP 9100)

| 명령 | 형식 | 로봇 동작 (공식 API) |
| --- | --- | --- |
| 이동 | `CMD\|MOVE\|<id>\|<seq>\|<step_mm>\|<angle_deg>\|$` | `mechdog.move(step, angle)` |
| 정지 | `CMD\|STOP\|<id>\|<seq>\|$` | `mechdog.move(0, 0)` |
| 동작 그룹 | `CMD\|ACTION\|<id>\|<seq>\|<name>\|$` | `mechdog.action_run(name)` (3.3절 허용 목록만) |
| 자세 | `CMD\|POSE\|<id>\|<seq>\|<pose>\|$` | 3.4절 |
| 비상 정지 | `CMD\|ESTOP\|<id>\|<seq>\|$` | `mechdog.move(0, 0)` + 래치(`estop`) |
| 래치 해제 요청 | `CMD\|RESET\|<id>\|<seq>\|$` | 5.3절 조건을 만족하면 래치 해제 |
| 생존 확인 | `CMD\|PING\|<id>\|<seq>\|$` | 동작 없음. 감시 타이머만 갱신 |
| 재시작 알림 | `CMD\|HELLO\|<id>\|<boot_id>\|<proto>\|$` | 2.2절 |
| 역할 | `CMD\|ROLE\|<id>\|<seq>\|<host_boot_id>\|<term>\|<P/S/N>\|<lease_ms>\|$` | 12절 |
| 초음파 LED 색 | `CMD\|LED\|<id>\|<seq>\|<r>\|<g>\|<b>\|$` (각 0~255) | `I2CSonar.setRGB(0, r, g, b)`. 움직이지 않음. 범위 밖·개수 틀림은 `bad_cmd`. MicroPython 판만(Arduino 판은 모름 → 노트북이 TEL 초음파 필드 없으면 보내지 않음) |

예: `CMD|MOVE|A|3381|40|-10|$`, `CMD|ESTOP|*|902|$`, `CMD|ACTION|B|17|nodding_motion|$`

아래에서는 `CMD|`·`|$`를 빼고 이름만(`MOVE`, `STOP` …) 적습니다.

### 3.1 보내는 규칙 (노트북)

- 로봇마다 **100 ms 간격으로 계속** 보냅니다(`HOST_COMMAND_PERIOD_MS`). 보낼 것이 없으면 현재 의도를 다시 보냅니다:
  걷는 중이면 같은 `MOVE`, 서 있으면 `STOP`, 래치 중이면 `PING`.
- 걷기를 계속하려면 **`MOVE`를 계속 보내야 합니다.** `PING`만 오면 로봇은 걷기를 멈춥니다(5.1절 이동 유효시간).
- 한 주기에 여러 명령이 필요하면 seq를 하나씩 올려 차례로 보냅니다.

### 3.2 `MOVE` 값 범위

| 필드 | 범위 | 단위·뜻 | 근거 |
| --- | --- | --- | --- |
| `step_mm` | -100 ~ 100 | 보폭 mm, 음수 = 후진 | [mechdog-api.md](mechdog-api.md) |
| `angle_deg` | -60 ~ 60 | 회전, 양수 = 왼쪽 | [mechdog-api.md](mechdog-api.md) |

- 범위 밖 정수는 로봇이 **경계값으로 잘라서** 실행하고 `warn`에 `clipped`를 남깁니다.
- 정수가 아닌 값(`12.5`, `abc`, 빈 칸)은 잘못된 명령(4.4절).
- `MOVE|A|<seq>|0|0`은 `STOP`과 같은 효과입니다.

### 3.3 `ACTION` 허용 목록

현장 기능 용도("기본·대기 / 정지·대기 / 확인 신호 / 사람 인식 시 신호")만 허용합니다(`proto.py`의 `ACTION_ALLOW`).

| 이름 | 용도 | 최대 소요 시간 [가정] |
| --- | --- | --- |
| `stand_four_legs` | 기본·대기 | 2000 ms |
| `normal_attitude` | 기본·대기 | 2000 ms |
| `sit_dowm` | 정지·대기 (문서 철자 그대로) | 3000 ms |
| `go_prone` | 정지·대기 | 3000 ms |
| `nodding_motion` | 확인 신호 | 3000 ms |
| `scrape_a_bow` | 사람 인식 시 신호 | 4000 ms |

- 목록에 없는 이름(시연용 `handshake`·`rotation_*`, 시연 전용 `stand_two_legs`·`boxing` 등, 오타)은 **실행하지 않고** 잘못된 명령(4.4절).
  목록을 늘리려면 이 문서를 고치는 PR에 이유를 적습니다.
- 동작 그룹은 끝날 때까지 기다리지 않는 호출이므로, 로봇은 소요 시간(`ACTION_DURATION_MS`) 동안 `state=action`으로 두고
  그동안 온 `MOVE`·`ACTION`·`POSE`는 실행하지 않습니다(`warn=busy`). `STOP`·`ESTOP`은 실행합니다.
- 동작이 끝난 뒤 첫 `MOVE` 전에 로봇이 `mechdog.set_default_pose()`를 먼저 부르고 `DEFAULT_POSE_SETTLE_MS`(600 ms **[가정]**) 기다립니다.
- 소요 시간은 **최대값**입니다. 시작 뒤 `ACTION_MIN_MS`(200 ms **[가정]**)가 지나면 `mechdog.action_is_over()`도 확인해
  끝났다고 나오면 일찍 `action`을 끝냅니다. 읽기 실패는 "끝나지 않음". 종료 확인은 참 또는 정수 1만 완료로 받아들입니다.
- 최대 시간이 지나도 끝났다고 확인되지 않으면 `mechdog.stop_action()`과 `mechdog.move(0, 0)`을 부르고 `action`을 끝내되,
  그 동작 그룹은 **끝났다고 확인될 때까지 계속 추적**합니다(그 사이 래치가 걸리면 다시 멈춤 시도). 확인 전까지는 `busy`를 유지해
  새 이동·자세·동작과 RESET을 허용하지 않습니다.
- 종료 확인 전에 래치(`ESTOP`·통신 끊김·저전압·잘못된 명령)가 걸리면 `stop_action()` + `move(0, 0)`. `stop_action()`이 바로 멈추는지
  **[확인 필요]** 이므로 이때 `RESET`은 `action_is_over()` 보고와 상관없이 **그 동작의 최대 시간이 지난 뒤에만** 됩니다.
  단순 `STOP`은 동작 그룹을 끊지 않고 `move(0, 0)`만 부릅니다.
- 모든 래치·루프 종료 경로에서 실행 상태 기록과 무관하게 `stop_action()`을 시도한 뒤 `move(0, 0)`을 부릅니다.
  동작 시작 호출 **전에** 추적 상태를 기록하므로 시작 직후 예외가 나도 최대 시간 전 RESET을 막습니다.
  `stop_action()` 예외가 `move(0, 0)` 시도를 막지 않습니다. 실제 정지 지연은 실물 확인 필요.

### 3.4 `POSE`

| `pose` | 로봇 동작 |
| --- | --- |
| `default` | `mechdog.set_default_pose()` (대시보드 "일어서기") |
| `sit` | `mechdog.action_run("sit_dowm")` |
| `prone` | `mechdog.action_run("go_prone")` |
| `bow` | 인사: `mechdog.transform([0,0,0], [0,15,0], 500)`로 앞으로 숙임 → `BOW_HOLD_MS`(500 ms) 뒤 `transform([0,0,0], [0,0,0], 500)`로 세움 → `BOW_RISE_MS`(700 ms) 뒤 끝 |

- `sit`·`prone`은 동작 그룹이므로 3.3절의 소요 시간·`busy` 규칙을 그대로 따릅니다.
- `bow`는 동작 그룹이 아닙니다. 실물(로봇 B)에서 `action_run("scrape_a_bow")`가 안에서 스레드를 못 만들어 실패해서, 스레드를 만들지 않는 공식 `transform`으로 바꿨습니다. 진행 중에는 `state=action`이며 3.3절과 같이 `MOVE`·`ACTION`·`POSE`는 `busy`, `STOP`·`ESTOP`은 그 자리에서 멈춥니다(세우기도 보내지 않음). 끝난 뒤 첫 `MOVE` 전에 기본 자세를 잡습니다. 숙이는 축(문서 안에서 Roll/앞으로 엇갈림)과 `transform`이 루프를 막는 시간은 실물 미검증입니다.
- 다른 값은 잘못된 명령(4.4절).

## 4. 로봇이 명령을 처리하는 순서

```text
수신 → 길이·인코딩 확인 → CMD~$ 잘라내기 → | 로 나누기 → 로봇 ID 확인(남의 것이면 버림)
     → ESTOP/STOP 이면 seq와 상관없이 즉시 실행
     → HELLO 면 2.2절
     → seq <= last_cmd_seq 이면 버림
     → last_cmd_seq 갱신, 감시 타이머 갱신
     → 래치 중이면 RESET·PING(·HELLO) 외에는 실행하지 않음(warn=latched)
     → 명령 실행
```

### 4.1 우선순위

`ESTOP` > `STOP` > `RESET` > `MOVE`·`ACTION`·`POSE` > `PING`

- `ESTOP`은 상태(동작 중, 래치 중, `boot_id` 모름)와 seq에 상관없이 **항상** 실행합니다.
- 데이터그램 하나에 명령 하나이므로 "동시에 온" 명령은 없습니다. 우선순위는 처리 순서와 래치 규칙으로 지켜집니다.

### 4.2 래치 중에 받는 명령

| 명령 | 래치 중 처리 |
| --- | --- |
| `ESTOP` | 실행(래치 사유를 `estop`으로 바꿈) |
| `STOP` | 실행(이미 정지 상태) |
| `RESET` | 5.3절 |
| `PING`, `HELLO` | 처리 |
| `LED` | 처리(움직이지 않으므로 래치 중에도 색 변경) |
| `MOVE`, `ACTION`, `POSE` | **실행하지 않음**, `warn=latched` |

### 4.3 텔레메트리 `last_cmd_seq`

로봇이 **받아들인**(버리지 않은) 마지막 명령의 seq. 노트북은 이 값으로 명령 도착을 확인합니다.
seq와 상관없이 실행한 늦은 `STOP`·`ESTOP`은 `last_cmd_seq`를 낮추지 않습니다.

### 4.4 잘못된 명령

**자기 ID(또는 `*`)가 붙은** 메시지가 아래에 해당할 때:

- 알 수 없는 메시지 종류, 필드 개수 틀림, 정수 아닌 값, 길이 초과, ASCII 아님
- `ACTION` 허용 목록 밖 이름, `POSE` 목록 밖 값, `STOP`·`ESTOP` 외 명령에 `*`

처리: `mechdog.move(0, 0)` → `latched=1`, `latch_reason=bad_cmd`. 풀려면 `RESET`.
로봇 ID 필드까지도 읽을 수 없는 메시지(빈 데이터그램, `CMD`나 `$` 없음, 필드 3개 미만)는 버리고 `warn=garbage`만 남깁니다.
(래치까지 거는 이유: 호스트 버그로 엉뚱한 값이 계속 오면 사람이 상황을 보고 풀게 하려는 것.)

## 5. 안전 규칙

### 5.1 감시 타이머 (로봇)

| 이름 | 값 | 조건 | 로봇 동작 |
| --- | --- | --- | --- |
| 통신 끊김 `LINK_TIMEOUT_MS` | **600 ms** [가정] | 받아들인 명령(종류 무관)이 600 ms 동안 없음 | `move(0, 0)` + 래치 `link_lost` |
| 이동 유효시간 `MOVE_HOLD_MS` | **600 ms** [가정] | 걷는 중인데 받아들인 `MOVE`가 600 ms 동안 없음(`PING`만 옴) | `move(0, 0)`, 래치 없음, `warn=move_stale` |
| Wi-Fi 끊김 | 즉시 | `wlan.isconnected()`가 거짓 | `move(0, 0)` + 래치 `link_lost`, `WIFI_RETRY_MS`(3000 [가정])마다 재접속 시도 |

- **동작 그룹 예외(인사)**: 로봇 B 실물에서 `action_run` 중에는 수신·TEL 전송이 멈춤을 확인했습니다(노트북 `telemetry_stale` 비상 정지, 본체 `link_lost`). 그래서 동작 그룹이 진행 중인 동안(`ACTION_DURATION_MS` 최대 시간까지)은 본체가 통신 끊김 래치를 미루고, 동작 호출이 돌아온 시점을 마지막 수신으로 봅니다. 노트북은 ACTION을 보낸 뒤 동작 최대 시간 + 0.5초 동안 TEL이 끊겨도 비상 정지·HELLO 대신 `PING`만 보냅니다. 그 시간이 지나면 원래대로 래치·비상 정지합니다. 이 사이에는 정지·비상 정지가 동작이 끝난 뒤에 적용될 수 있습니다(동작 그룹은 원래 중간에 멈출 수 없음).
- 600 ms는 10 Hz 명령 6개분. 너무 짧으면 무선 지연으로 걷다 서다를 반복하므로 실측 왕복 지연을 보고 조정합니다.
- 감시는 명령 수신과 **다른 스레드**(`Hiwonder.startMain`)에서 `WATCHDOG_PERIOD_MS`(20 ms, 50 ms 이하) 주기로 돌아, 수신 스레드가 멈춰도 정지합니다.
- 공식 정지 호출이 예외로 끝나면 다음 감시 주기에 정지를 다시 시도합니다. 정지 호출이 성공하기 전까지 이동·자세·RESET을 처리하지 않으며 기존 ESTOP 사유를 유지합니다.
- 로봇은 부팅 직후 `latched=1`, `latch_reason=boot`로 시작합니다. 사람이 상태를 본 뒤 `RESET`해야 움직입니다.

### 5.2 래치

래치는 "사람이 확인하기 전까지 움직이지 않는" 상태입니다.

| `latch_reason` | 언제 |
| --- | --- |
| `none` | 래치 아님 |
| `boot` | 로봇 부팅 직후 |
| `link_lost` | 통신 끊김, Wi-Fi 끊김, 동작 중 HELLO, 역할 변경·임대 만료(12절) |
| `estop` | `ESTOP` 받음 |
| `low_battery` | 저전압(5.4절) |
| `bad_cmd` | 잘못된 명령(4.4절) |

- 래치가 걸리는 순간 로봇은 `mechdog.move(0, 0)`을 부르고 `state=stopped`가 됩니다(`latched=1` ⇔ `state=stopped`, `latched=0` ⇔ `reason=none`. 호스트 파서는 어긋나면 거부).
- 이미 래치 중에 다른 사유가 생기면 사유를 새 것으로 바꿉니다. 단 `estop`은 `RESET` 전까지 다른 사유로 덮어쓰지 않습니다.

### 5.3 래치 해제 (`RESET`)

- 노트북은 **사람이 화면에서 잠금 해제를 누를 때만** `RESET`을 보냅니다. 자동으로 보내지 않습니다.
- 첫 전송 다음 주기까지 ACK가 없고 TEL이 신선하면 같은 순번으로 한 번만 재전송합니다. STOP, ESTOP 또는 세션 단절 시 재전송을 취소합니다. 본체가 이미 처리한 순번은 다시 실행하지 않습니다.
  호스트는 신선한 래치 TEL과 배터리 조건을 먼저 확인합니다.
- 로봇은 아래를 모두 만족할 때만 래치를 풉니다. 하나라도 아니면 래치를 유지하고 `warn=reset_denied`.
  1. Wi-Fi 연결됨
  2. 배터리를 읽을 수 있고 `LOW_BATT_RESET_MV` 이상(5.4절)
  3. 동작 그룹 실행 중이 아님(종료 미확인 동작은 최대 시간 경과 전까지 불가, 3.3절)
- 해제되면 `latched=0`, `latch_reason=none`, `state=idle`. **해제 자체로는 움직이지 않습니다.** 다음 `MOVE`(RESET보다 큰 seq)부터 움직입니다.
  호스트는 ESTOP·RESET 뒤 이전 이동 의도를 복원하지 않습니다.
- 노트북은 TEL에서 `latched=0`을 본 뒤에야 해제된 것으로 표시합니다. 1초 안에 안 바뀌면 "해제 실패"와 `warn`을 보여 줍니다.

### 5.4 저전압

배터리는 7.4 V 2셀 리튬(완충 8.4 V), 보드 입력 6~8.4 V([hardware.md](hardware.md)). `Hiwonder.Battery_power()`(mV)로 읽습니다.

| 이름 | 값 | 동작 |
| --- | --- | --- |
| `LOW_BATT_WARN_MV` | **7000 mV** (셀당 3.5 V) [가정] | `warn=batt_low`. 충전 권고 |
| `LOW_BATT_LATCH_MV` | **6600 mV** (셀당 3.3 V) [가정] | **`LOW_BATT_HOLD_MS`=2초 연속** 미만이면 `move(0, 0)` + 래치 `low_battery` |
| `LOW_BATT_RESET_MV` | **6800 mV** [가정] | 이 값 이상이어야 `RESET`으로 해제(오르내림 반복 방지) |
| 읽기 실패 | — | `battery_mv=NA`, `warn=batt_unknown`. **`BATT_UNKNOWN_HOLD_MS`=3초 연속** 실패하면 래치 `low_battery` |

- 걷는 동안 서보 전류로 전압이 순간적으로 떨어지므로 "연속 2초" 조건을 둡니다. 실측 후 조정.
- 실물(로봇 B): 걷는 중 `low_battery`로 스스로 잠긴 사례가 있었고, 쉬는 상태 약 7.2 V였습니다. 임계값은 여전히 가정값입니다.
- 모르는 배터리 값을 "충분함"으로 보지 않습니다.

### 5.5 전체 정지

전체 정지는 `CMD|ESTOP|*|<seq>|$`를 **각 로봇 주소로** 보냅니다(브로드캐스트 하나에만 의존하지 않음).
seq는 로봇별로 따로 관리합니다. 로봇은 seq와 상관없이 실행합니다(4.1절). 현재 1대 구성에서는 그 로봇의 ESTOP과 같습니다.

### 5.6 호스트 쪽 안전 (`dashboard/robot_link.py`)

로봇의 600 ms 감시가 최종 안전장치이고, 호스트는 그 앞에서 새 이동을 막습니다. 값은 `config.py`의 `HOST_*`.

| 조건 | 호스트 처리 |
| --- | --- |
| `move()` 값이 정수가 아니거나 범위(-100~100, -60~60) 밖 | 호출 거부(`ValueError`). 호스트는 자르지 않음 |
| 이동 의도가 `HOST_INTENT_MS`(300 ms) 안에 갱신되지 않음(버튼을 놓음·화면 끊김) | 의도 폐기, `STOP` |
| 배터리 `NA` 또는 `LOW_BATT_WARN_MV` 미만, `warn`에 `batt_unknown`·`batt_low`·`lidar_uart`·`lidar_backlog`·`proto`, `state=action` | `MOVE` 대신 `STOP` |
| 스캔이 `HOST_SCAN_FRESH_MS`(300 ms) 넘게 끊김 (`require_scan=True`일 때. 대시보드는 `False`) | `MOVE` 대신 `STOP`. 센서 유효성·신선도는 호출자가 판정해 `mark_scan`에 전달 |
| TEL이 `HOST_TEL_FRESH_MS`(400 ms) 넘게 지연 | ESTOP 래치(`telemetry_stale`) |
| 현재 세션의 첫 TEL을 받은 뒤 명령 ACK(`last_cmd_seq`)가 `LINK_TIMEOUT_MS`(600 ms) 동안 진전 없음 | ESTOP 래치(`ack_stalled`) |
| 송신 예외 | ESTOP 래치(`send_failed`), 첫 실패도 이어지는 정지/HELLO 시도를 막지 않음 |
| TEL `tseq`·`uptime` 역행 | ESTOP 래치(`robot_restarted`) + 새 `boot_id`(2.2절 6항) |
| 보내지 않은 순번의 ACK, 역행 ACK, 중복·역행 TEL, 다른 `boot_id`의 TEL | 신선도 갱신 안 함 |
| TEL이 `HOST_TEL_UNKNOWN_MS`(1초) 이상 없음 | 상태 `unknown`. 로봇이 멈췄다고 추정하지 않음 |
| 신선한 TEL 없음(최초 연결 전 포함) | `HELLO`(0.5초마다)/`STOP`만 보냄. ESTOP 중이면 ESTOP + HELLO |
| 래치 중 | `PING` |
| 종료(`close`) | `STOP` 한 번 |

연결 복구만으로 ESTOP을 풀지 않습니다. 신선한 로봇 래치 TEL을 본 뒤 사람 RESET이 필요합니다. 실제 RESET 허용과 정지는 로봇이 최종 판단합니다.

## 6. 텔레메트리 (로봇 → 노트북, UDP 9101)

```text
TEL|<robot_id>|<tseq>|<last_cmd_seq>|<state>|<latched>|<latch_reason>|<battery_mv>|<tilt_x>|<tilt_y>|<uptime_ms>|<boot_id>|<warn>|<sonar_mm>|$
```

| 필드 | 형식 | 뜻 |
| --- | --- | --- |
| `robot_id` | `A`/`B` | 보낸 로봇 |
| `tseq` | 정수 | 텔레메트리 순번. 로봇 부팅 때 0부터 1씩 증가 |
| `last_cmd_seq` | 정수 | 4.3절. 아직 없으면 `0` |
| `state` | `idle`/`moving`/`action`/`stopped` | 서 있음 / 걷는 중 / 동작 그룹 중 / 래치로 정지 |
| `latched` | `0`/`1` | 래치 여부 |
| `latch_reason` | 5.2절 | |
| `battery_mv` | 양의 정수 또는 `NA` | `Hiwonder.Battery_power()` 값 |
| `tilt_x`, `tilt_y` | 실수(도) 또는 `NA` | `Hiwonder_IIC.MPU(...).read_angle()`의 0번·1번 값 |
| `uptime_ms` | 정수 | 로봇 부팅 후 시간(`time.ticks_ms()` 기준, 넘침은 로봇이 보정) |
| `boot_id` | 문자열 또는 `-` | 로봇이 기억한 노트북 `boot_id`. 모르면 `-` |
| `warn` | `none` 또는 쉼표로 이은 낱말 | 6.1절 |
| `sonar_mm` | 양의 정수 또는 `NA` (선택 필드) | 초음파 `getDistance()`(cm로 보고 ×10). 실패·20 mm 미만·5000 mm 초과는 `NA` [범위 가정]. **표시용, 안전 판단에 쓰지 않음.** MicroPython 판만 보내며, 이 필드가 있으면 노트북은 `LED` 명령을 지원한다고 봄 |

- `tilt_x`·`tilt_y`가 롤·피치 중 어느 것인지는 제조사 자료 안에서 엇갈립니다. 실물 확인 전에는 `roll`/`pitch`로 이름 붙이지 않습니다 **[확인 필요]**.
  실물 B에서는 `imu_unknown`이 나왔습니다(시작 코드의 IMU 생성 인자 차이로 보임, 이동과 무관).
- 보내는 곳: `config.py`의 `PI_HOST`(이름은 옛 구성의 흔적, 의미는 "고정 호스트 주소")가 정해져 있으면 그 주소,
  없으면(`None`, 기본) **마지막으로 받아들인 `HELLO`를 보낸 주소**의 9101 포트. 둘 다 없으면 보내지 않습니다.
- 래치 상태가 바뀌거나 `ESTOP`을 받으면 10 Hz 주기를 기다리지 않고 **즉시 한 번 더** 보냅니다.
- 필드는 앞으로 **`$` 바로 앞에만** 추가합니다. 노트북은 아는 필드 뒤의 남는 필드를 무시합니다.
- TEL 길이 제한 때문에 덜 급한 `warn` 낱말이 생략될 수 있습니다(`proto.py`의 `WARN_ORDER` 순).

예:

```text
TEL|A|5120|3381|moving|0|none|7650|1.2|-0.4|512034|6f3a91|none|412|$
TEL|B|88|0|stopped|1|boot|NA|NA|NA|8810|-|batt_unknown|NA|$
TEL|A|5131|3390|stopped|1|link_lost|7610|0.8|-0.2|513141|6f3a91|none|$
```

### 6.1 `warn` 낱말

`warn`은 **지난 텔레메트리 이후** 생긴 일과 지금 계속되는 상태를 함께 담습니다(`clipped,batt_low`).

| 낱말 | 뜻 |
| --- | --- |
| `clipped` | `MOVE` 값을 범위로 잘라냄 |
| `busy` | 동작 그룹 중이라 명령을 실행하지 않음 |
| `latched` | 래치 중이라 명령을 실행하지 않음 |
| `move_stale` | `MOVE`가 끊겨 걷기를 멈춤(5.1절) |
| `reset_denied` | `RESET` 조건 불충족. MicroPython은 거부 직후 TEL을 보내고 성공한 RESET 또는 재부팅까지 표시 |
| `garbage` | 누구 것인지 모를 메시지를 버림 |
| `proto` | 지원하지 않는 규약 버전의 `HELLO` |
| `batt_low` | `LOW_BATT_WARN_MV` 미만 |
| `batt_unknown` | 배터리 읽기 실패 |
| `action_failed` | 동작 그룹 시작 실패(제조사 `action_run`이 스레드를 못 만듦 등). 래치하지 않고 동작을 건너뜀 |
| `imu_unknown` | 기울기 읽기 실패 |
| `pm_on` | Wi-Fi 절전 끄기(`PM_NONE`)가 안 돼 절전이 켜져 있음 — 지연이 클 수 있음 |
| `lidar_uart` | 라이다 UART를 열지 못함(7절) |
| `lidar_backlog` | UART 관측 수위가 `LIDAR_RXBUF`의 75% 이상 또는 TCP 미송신 묶음이 `LIDAR_PENDING_WARN_MS`(100 ms) 이상. 호스트는 경고 중 새 `MOVE`를 막음. 임계는 [가정] |

### 6.2 노트북이 텔레메트리를 다루는 규칙

- 텔레메트리가 **1초 동안** 안 오면 "연결 끊김/상태 모름"으로 표시합니다. 로봇이 이미 멈췄다고 가정하지 않습니다.
- 정지·래치·해제 여부는 텔레메트리의 `state`·`latched`로만 판단합니다.
- `tseq`가 줄어들면(로봇 재부팅) `uptime_ms`도 확인하고, 로봇이 `boot` 래치 상태임을 보여 줍니다(2.2절 6항).

## 7. 라이다 원시 중계 (TCP 20108)

로봇은 라이다 UART 바이트를 **해석하지 않고** 그대로 넘깁니다(`firmware/robot/python/lidar_bridge.py`). 라이다 개발은 동결 상태입니다([lidar-frozen.md](lidar-frozen.md)).

| 항목 | 규칙 |
| --- | --- |
| 역할 | 로봇이 TCP 서버, 노트북이 클라이언트 |
| 방향 | 라이다 TX → 로봇 UART RX → TCP → 노트북 / 노트북 → TCP → 로봇 UART TX → 라이다 RX |
| 가공 | **없음.** 프레이밍·헤더·압축·변환 없이 받은 바이트를 같은 순서로 보냄 |
| UART | 115200 bps, 8N1, J5: IO32 = 로봇 RX, IO33 = 로봇 TX(제조사 예제로 확인, 첫 실물 응답으로 재확인 **[확인 필요]**). 배선은 [hardware.md](hardware.md) |
| 클라이언트 수 | **한 번에 하나.** 새 연결이 오면 기존 연결을 닫고 새 연결로 바꿈(반쯤 끊긴 옛 연결이 자리를 막지 않게) |
| 클라이언트 없을 때 | UART로 들어온 바이트는 읽어서 버림(연결 직후 오래된 데이터가 한꺼번에 가지 않게) |
| 연결 끊김 | 로봇은 소켓을 닫고 다음 연결을 기다림. 라이다에 따로 명령을 보내지 않음(모터는 CTRL_MOTO 상시 ON) |

- 라이다 중계는 **로봇을 움직이지 않으며 안전 래치와 무관**합니다. 라이다가 끊겨도 로봇은 정지하지 않습니다.
  라이다가 없을 때 멈출지는 노트북이 판단해 `STOP`을 보냅니다.
- 로봇은 바이트를 일부러 버리지 않습니다. 다만 TCP 전송이 밀리면 UART 수신 버퍼(`LIDAR_RXBUF` 4096바이트 **[가정]**)가 넘쳐
  바이트를 잃을 수 있고, 노트북 쪽 파서가 패킷 경계를 다시 찾습니다.
- **라이다에는 `machine.UART`를 씁니다**([mechdog-api.md](mechdog-api.md) 추가 센서 예외). 공식 `Hiwonder.UART`는 속도만 인자로 받고
  `CMD~$` 텍스트 명령용 메서드만 있어 바이너리(`0xA5 …`) 원시 중계에 쓸 수 없습니다.
- UART를 열지 못하면 TCP 서버는 열되 연결을 받자마자 닫고 `warn`에 `lidar_uart`를 남깁니다. 명령·텔레메트리는 그대로 동작합니다.
- 진단: `LidarBridge.metrics()`(REPL 읽기용, 새 UART·소켓을 열지 않음)가 UART 관측 수위·최대 수위, 미송신 바이트·나이, 양방향 총 바이트,
  연결 전 버린 바이트(`drained`, 오버런 손실과 구분), TCP 송신 정체 횟수, 1초 이상 구간의 bytes/s(표본 전/접속 종료 뒤 `None`)를 줍니다.
  UART 하드웨어에서 잃은 바이트는 세지 못합니다.

## 8. 설정값 (`firmware/robot/python/config.py`)

포트·임계값은 코드에 직접 쓰지 않고 설정 파일에 모읍니다. Wi-Fi 이름·비밀번호는 장치의 **`secrets.py`**(커밋 금지)에 두고,
저장소에는 예시 값만 있는 `firmware/robot/python/secrets.example.py`를 둡니다.

| 키 | 기본값 | 절 |
| --- | --- | --- |
| `ROBOT_ID` | `"A"` 또는 `"B"` | 2.1 |
| `CMD_PORT` / `TEL_PORT` / `LIDAR_TCP_PORT` | `9100` / `9101` / `20108` | 1 |
| `PI_HOST` | `None`(마지막 `HELLO` 보낸 주소 사용) | 6 |
| `TEL_PERIOD_MS` | `100` | 6 |
| `WATCHDOG_PERIOD_MS` / `BATT_READ_PERIOD_MS` / `WIFI_RETRY_MS` | `20` / `200` / `3000` [가정] | 5.1, 5.4 |
| `LINK_TIMEOUT_MS` / `MOVE_HOLD_MS` | `600` / `600` [가정] | 5.1 |
| `LOW_BATT_WARN_MV` / `LOW_BATT_LATCH_MV` / `LOW_BATT_RESET_MV` | `7000` / `6600` / `6800` [가정] | 5.4 |
| `LOW_BATT_HOLD_MS` / `BATT_UNKNOWN_HOLD_MS` | `2000` / `3000` [가정] | 5.4 |
| `ACTION_DURATION_MS` | 동작별 2000~4000 [가정] | 3.3 |
| `DEFAULT_POSE_SETTLE_MS` / `ACTION_MIN_MS` | `600` / `200` [가정] | 3.3 |
| `LIDAR_UART_ID` / `LIDAR_RX_PIN` / `LIDAR_TX_PIN` | `1` / `32` / `33` | 7 |
| `LIDAR_BAUD` / `LIDAR_RXBUF` / `LIDAR_PENDING_WARN_MS` | `115200` / `4096` [가정] / `100` [가정] | 7 |
| `HOST_COMMAND_PERIOD_MS` / `HOST_TEL_FRESH_MS` / `HOST_TEL_UNKNOWN_MS` | `100` / `400` / `1000` | 3.1, 5.6 |
| `HOST_INTENT_MS` / `HOST_SCAN_FRESH_MS` / `HOST_HELLO_RETRY_MS` | `300` / `300` / `500` | 5.6, 2.2 |
| `ROLE_LEASE_MS` / `ROLE_RENEW_MS` | `1000` / `300` | 12 |
| `VISION_HTTP_PORT` / `VISION_STREAM_PORT` | `80` / `81` | 11 |
| `VISION_RECOGNITION_ON_CAMERA` | `False`(맞춤 영상 펌웨어는 카메라 안에서 인식 안 함) | 11.2 |

## 9. 예시 흐름

**정상 시작**

```text
로봇 부팅                     TEL|A|0|0|stopped|1|boot|7900|0.3|0.1|1200|-|none|$
노트북 → CMD|HELLO|A|6f3a91|0|$
                              TEL|A|4|0|stopped|1|boot|7900|0.3|0.1|1600|6f3a91|none|$
(사람이 화면에서 잠금 해제)
노트북 → CMD|RESET|A|1|$
                              TEL|A|6|1|idle|0|none|7900|0.3|0.1|1800|6f3a91|none|$
노트북 → CMD|MOVE|A|2|40|0|$   (100 ms마다 seq 3, 4, ...)
                              TEL|A|7|2|moving|0|none|7820|0.9|-0.6|1900|6f3a91|none|$
```

**통신 끊김**

```text
노트북 → CMD|MOVE|A|57|40|0|$   (이후 Wi-Fi 지연으로 600 ms 동안 아무것도 안 옴)
로봇: move(0, 0), 래치        TEL|A|..|57|stopped|1|link_lost|...|$
노트북 → CMD|MOVE|A|58|40|0|$   (늦게 도착) → 래치 중이라 실행 안 함, warn=latched
사람이 확인 후 RESET → 해제 → 새 MOVE부터 다시 이동
```

**늦게 온 옛 명령**

```text
노트북 → CMD|MOVE|A|10|60|0|$, CMD|MOVE|A|11|0|0|$ 를 차례로 보냄
로봇에 11이 먼저, 10이 나중에 도착 → 10은 seq <= 11 이므로 버림 (로봇은 서 있음)
```

## 10. 한계와 열린 질문

- **인증이 없습니다.** 같은 Wi-Fi에 있는 누구나 `MOVE`를 보낼 수 있습니다. v0은 **전용 로봇망(WPA2, 외부 인터넷 라우팅 금지)** 을 전제로 합니다.
  출처 IP·포트 확인과 세션·세대 확인은 인증·암호화가 아닙니다. 공개망 제어에 쓰지 않습니다. 이후 공유 비밀값 기반 메시지 확인(예: HMAC)을 검토합니다.
- **세션 한계:** v0 명령 본문(HELLO·ROLE 제외)에는 `boot_id`가 없어, 이전 세션의 지연 UDP 명령을 로봇이 완전히 구별하지 못합니다.
  전용 네트워크와 명시적 RESET을 전제로 하며, 이를 재전송 방지 완료로 표현하지 않습니다. 배포 전 세션을 포함하는 규약 확장을 검토합니다.
- 600 ms 타임아웃, 저전압 임계, 동작 소요 시간은 모두 실측 전 값입니다.
- `stop_action()`·`move(0, 0)`이 실행 중인 동작 그룹을 바로 끊는지 **[확인 필요]**(3.3절).
- 넘어짐(기울기 큼) 감지 래치는 v0에 없습니다. 실물 `read_angle()` 값을 본 뒤 검토합니다.
- 전송 확장 여지: `dashboard/robot_link.py`는 전송 라이브러리를 import하지 않아(주입되는 `send`) UDP 대신 다른 전송(예: MQTT)을 붙일 수 있습니다.
  붙인다면 기존 CMD 내용을 유지하고, retained 금지·오프라인 큐 폐기·중복/지연 거부, 브로커 단절이 600 ms 감시를 리셋하지 않게 해야 합니다. 구현·검증된 것은 없습니다.

## 11. 비전 모듈 맞춤 펌웨어 (영상·I2C)

맞춤 카메라 펌웨어([`firmware/vision/`](../firmware/vision/), [firmware.md](firmware.md))가 쓰는 형식입니다.
영상은 메인 보드를 거치지 않고 비전 모듈 → 로봇망 → 노트북으로 바로 갑니다. **[확인 필요]** 는 실물 미검증입니다.
제조사 기본 영상 펌웨어(AP `HW_ESP32S3CAM`, `192.168.5.1`)도 `:81/stream`·`/status`를 제공하며 현재 대시보드 시험에 씁니다([dashboard.md](dashboard.md)).

### 11.1 HTTP (비전 모듈 = 서버)

| 주소 | 응답 | 비고 |
| --- | --- | --- |
| `http://<카메라>:81/stream` | `multipart/x-mixed-replace;boundary=mechdogframe`, 부분마다 JPEG 한 장 | 최신 프레임만. 동시 수신 최대 2(넘으면 `503`) |
| `http://<카메라>/capture` | `image/jpeg` 한 장 | 요청 **뒤에** 찍힌 프레임. 1.5초 안에 없으면 `503` |
| `http://<카메라>/status` | JSON(아래) | 상태 확인. 영상 없음 |
| `http://<카메라>/` | 사용법 텍스트 | |

- `<카메라>`: mDNS 이름 `mechdog-a-cam.local`·`mechdog-b-cam.local` 또는 로봇망에서 확인한 IP.
- 접근 키를 설정했으면 모든 요청에 `?key=<값>`(영문·숫자와 `. _ ~ -`만). 없거나 틀리면 `401`. 로봇망 밖 유출 방지 보조 수단이며 암호화(HTTPS)는 아닙니다.
- 스트림 부분 머리글: `Content-Type: image/jpeg`, `Content-Length`, `X-Frame-Seq`(1부터 증가), `X-Frame-Age-Ms`(보낼 때 프레임 나이),
  `X-Timestamp-Ms`(카메라 부팅 기준 촬영 시각). `/capture`도 같은 머리글과 `X-Robot`을 붙입니다.
- 수신자가 느리면 중간 프레임을 건너뜁니다(쌓지 않음). 3초 동안 새 프레임이 없으면 카메라가 연결을 끊습니다.
- 아무도 받지 않으면 10초 뒤 촬영을 쉬고, 다음 요청에서 다시 시작합니다(쉬는 동안의 옛 프레임은 버림).
- `/status` 주요 필드: `robot`, `fw`, `wifi.mode`(`sta`·`ap`·`sta+ap`·`none`), `wifi.rssi`, `camera.ok`, `camera.sensor`,
  `camera.width/height/fps/idle/frame_age_ms`(프레임 없으면 `-1`), `stream.clients/max_clients`, `memory.*`, `i2c.addr`,
  `recognition`(항상 `false`), `auth`.
- 맞춤 펌웨어 0.1.8은 USB 시리얼 `frame` 명령으로 JPEG 한 장(`MECHDOG_JPEG <길이>\n` + 본문, 최대 128 KB)을 줍니다(진단용, [dashboard.md](dashboard.md)).

노트북 쪽 영상 판단 규칙(현재 대시보드는 영상을 보여 주기만 하고 판단하지 않음. 판단을 붙일 때 따름):

1. 촬영 시각을 "부분 머리글 도착 시각 − `X-Frame-Age-Ms`"로 추정하고(본문 전송 지연도 나이에 포함),
   그로부터 1초가 지났거나 카메라가 알린 나이가 500 ms를 넘거나 나이 머리글이 없으면 **unknown** 입니다 **[가정]**.
   `/status`도 `camera.ok`가 거짓이거나 촬영 중인데 `frame_age_ms`가 1초를 넘으면 unknown입니다.
2. 영상이 없거나 오래됐거나 형식이 깨지면 "사람 없음"이 아니라 `unknown`(감지 불가)입니다.
3. `/status`의 `robot`이 기대한 로봇과 다르면 그 카메라를 쓰지 않습니다(A·B 뒤바뀜 방지).
4. 쓰러짐 검토를 켜면 사건별 박스 사진 두 장만 노트북 로컬 DB에 보관합니다. 일반 영상은 메모리에서 처리합니다.

### 11.2 I2C (비전 모듈 = 슬레이브, 메인 보드 = 마스터)

| 항목 | 값 |
| --- | --- |
| 주소 | `0x53`(기본). 빌드 설정 `CAM_I2C_ADDR`로 `0x52` 선택 가능 |
| 비전 모듈 쪽 핀 | SDA IO47, SCL IO48, 100 kHz (제조사 카메라 펌웨어와 같음) |
| 메인 보드 쪽 | 공식 `Hiwonder_IIC.ESP32S3Cam(Hiwonder_IIC.IIC(2))` (물리 IIC 포트 1, [mechdog-api.md](mechdog-api.md)) |
| 읽는 방식 | 메인 보드가 명령 1바이트를 쓰고 이어서 정해진 길이를 읽음 |

메인 보드가 쓰는 것은 공식 얼굴 읽기(`read_face` 우선, 없으면 `face_recognition`) 하나이며 **카메라 연결 확인** 용도뿐입니다.
이 펌웨어는 인식을 하지 않으므로(인식은 노트북이 영상으로) **어떤 명령에도 같은 "결과 없음" 7바이트**로 답합니다.
메인 보드가 요청한 길이만큼만 읽고, 남은 바이트는 읽기가 끝날 때 카메라가 버립니다.

| 주소 | 응답(명령과 무관) | 제조사 형식별 해석 |
| --- | --- | --- |
| `0x53` | `FF 00 00 00 00 00 00` | 얼굴 중심 `(FF,00)`: 둘 다 0이 아니어야 얼굴 → 없음 / 색 인식: 칸 값이 자기 번호여야 인식 → 없음 / 색·라인 추적: 첫 바이트가 색 번호(0~4)여야 인식 → 없음 / 명령형 `x,y,w,h`: `w=0` → 없음 |
| `0x52` | `00 00 00 00 00 00 00` | 명령형 `x,y,w,h` 모두 0 → 없음 |

- 응답을 명령과 상관없이 고정한 이유: 메인 보드가 명령을 쓰고 STOP 없이 바로 읽으면(반복 시작) 카메라 코어가 읽기 요청을
  명령 수신보다 먼저 알릴 수 있어 직전 명령 기준으로 답하게 됩니다. 응답이 하나면 순서와 상관없이 늘 "결과 없음"입니다.
- 진단용 상태 레지스터는 두지 않습니다(공식 라이브러리로 읽을 수 없고, 섞이면 "인식됨"으로 보일 수 있음). 카메라 상태는 HTTP `/status`로 봅니다.
- 로봇 `vision.py`는 공식 읽기가 성공하면 `camera_link: ok`로만 씁니다. 결과 없음은 "사람 없음"이 아닙니다(`fallen_person: unknown`).
  얼굴 검출 성공을 쓰러진 사람 검출로 보고하지 않습니다.
- 공식 라이브러리가 어느 주소를 쓰는지 **[확인 필요]**. 기본 `0x53`에서 오류 19(장치 없음)가 계속되면 `0x52` 빌드로 확인합니다.
  구입 당시 펌웨어에서 공식 얼굴 호출은 errno 19로 실패한 기록이 있습니다(영상 자체는 정상 표시).

## 12. 주·보조 역할 (두 대 확장용, 코드 있음)

협동 시나리오에서는 노트북이 지정한 본체 IP·명령 포트와 TEL 장치 ID·세션을 함께 확인합니다. 하나의 수신 소켓을 A/B에 분배합니다. 현장·안내는 사건별 노트북 역할로 관리합니다. MicroPython 본체가 초음파 다음 선택 필드로 `tone|<실행한 순번>`을 보고하면 `CMD|TONE|<id>|<seq>|alarm/call/arrive|$` 중 한 신호를 보낼 수 있습니다. 대기 중이고 잠금이 풀린 본체만 실행하며 `playTone` 호출이 성공한 뒤 순번을 보고합니다. 재생은 최대 500 ms이고 반복은 호스트에서 요청합니다. 실행 응답은 물리적 음량이나 청취 여부를 측정하지 않습니다.

> 현재는 로봇 1대라 쓰지 않습니다. 앞으로 A/B 두 대 협업을 위해 규약·코드(로봇 `roles.py`, `dashboard/roles.py`의 `RoleCoordinator`,
> `RobotLink.assign_role`)가 있습니다. 실제 두 로봇의 Wi-Fi 지연·스케줄링·정지 시간은 미검증입니다.

A/B는 고정 장치 ID이며 주종 관계가 아닙니다. 두 로봇은 같은 장비를 갖고, 역할 때문에 장치 구성이 달라지지 않습니다.
주 역할(P)과 보조 역할(S)은 **호스트의 단일 조정자**가 통신으로 배정합니다. 조정자 자체의 이중화는 없습니다.

### 12.1 배정 규칙

1. 조정자가 각 로봇과 서로 다른 세션 HELLO를 완료하고 신선한 TEL·배터리를 확인합니다.
2. 처음 두 로봇이 모두 가능하면 ID 순서로 주 역할을 정합니다. 이후 건강한 현재 주 역할을 유지합니다.
3. 주 로봇의 TEL이 400 ms 이상 지연되거나 ESTOP/송신 장애·낮은 배터리가 있으면 후보에서 제외합니다.
4. 남은 로봇에 새 세대(term)로 주 역할을 요청합니다. **일치하는 ACK 전에는 주 역할 미확인**입니다.
5. 이전 주 로봇이 복구돼도 역할을 빼앗지 않습니다. 사람 RESET과 상태 확인 뒤 보조로 합류합니다.

모든 역할은 조정자가 아는 현재 세대·세션의 응답으로만 유효합니다. 로봇끼리 독자적으로 주 역할을 선언하거나 움직이지 않습니다.
네트워크 분리로 옛 로봇에 옛 주 역할 표시가 잠시 남아도 조정자는 옛 세대 응답을 쓰지 않습니다. 이 표시를 자율 구동 허가로 쓰면 안 됩니다.
주·보조 역할은 사건별 임무와 별개이며, 역할 배정만으로 이동하지 않습니다.

### 12.2 와이어 형식

| 방향 | 형식 |
| --- | --- |
| 호스트 → UDP 9100 | `CMD\|ROLE\|<A/B>\|<seq>\|<host_boot_id>\|<term>\|<P/S/N>\|<lease_ms>\|$` |
| 로봇 → UDP 9101 | `ROLE\|<A/B>\|<host_boot_id>\|<term>\|<P/S/N>\|<remaining_ms>\|<tseq>\|$` |

- P=주, S=보조, N=미지정. `term` 1~2147483647, 임대 `lease_ms` 100~1000 ms.
- 호스트는 기본 1000 ms(`ROLE_LEASE_MS`) 임대를 약 300 ms(`ROLE_RENEW_MS`)마다 갱신합니다.
- 로봇은 다른 세션·낮은 세대·모순된 같은 세대·옛 명령 순번을 거부합니다.
- ACK의 중복/역행 `tseq`는 역할 신선도를 갱신하지 않습니다. ACK는 TEL의 신선도를 대신하지 않습니다.
- CMD 64바이트·TEL 160바이트 제한을 유지하려고 ACK를 별도 메시지(최대 96바이트)로 둡니다.

### 12.3 안전과 호환성

- 역할 배정은 `boot`·`estop`·`low_battery`·`link_lost` 래치를 풀지 않습니다.
- 이미 역할을 받은 로봇에서 역할이 바뀌거나 임대가 만료되면 `stop_action()`과 `move(0, 0)`을 시도하고 `link_lost`로 래치합니다.
- 600 ms 명령 감시와 이동 유효시간은 그대로입니다. 사람이 RESET하기 전 이전 이동을 복원하지 않습니다.
- HELLO 세션이 바뀌면 이전 역할을 버리고, 역할이 활성화돼 있던 로봇은 정지·래치합니다.
- `ROLE`을 모르는 구형 로봇 코드는 이를 잘못된 명령으로 보고 정지·래치합니다. 호스트와 로봇 코드를 함께 갱신해야 합니다.
- 실물 미검증: 배정·ACK·A 단절→B 승계·임대 만료 정지 모두 장치 업로드·구동으로 확인하지 않았습니다.
