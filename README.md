# Agent_Kakao — 카카오톡 AI 챗봇 게이트웨이 · GCP 배포 기록

**AI_TOP_100 [2026] 예선**(2026.10.31)에서 카카오톡 AI 상담 챗봇을 만들고 운영할 때 쓴 **카카오 연동 코드와 클라우드 인프라** 기록입니다.

> **공개 범위**
> 대회 규정에 따라 문제 내용, 제공 데이터, 시스템 프롬프트, 지식베이스, 도구 정의, 평가 결과, 풀이 방식은 이 저장소에 없습니다.
> 실제 상담 로직 자리에는 같은 인터페이스를 따르는 **공개용 예시 핸들러**(`agent/__init__.py`)를 넣었습니다.
> 스크린샷의 대회 데이터와 응대 내용은 가렸습니다.

## 한눈에 보기

| 항목 | 내용 |
|---|---|
| 메시지 채널 | 카카오톡 채널 + 카카오 봇. **Bot Gateway(WebSocket, 아웃바운드)** 방식이라 웹훅 서버가 필요 없음 |
| 실행 환경 | GCP Compute Engine `e2-micro`(1GB RAM), Debian 12, systemd 상주 데몬 |
| LLM | Gemini. **API 키 → Vertex AI** 백엔드 체인, 403 차단 시 자동 전환 |
| 배포 | `git archive` → rsync over SSH → sha256 검증 → `uv sync --frozen` → systemd 재시작 → 연결 확인 |
| 개발 방식 | Claude Code·Codex 세션 7개 역할 분담. 공유 보드와 쓰기 권한 훅으로 조정 |

## 아키텍처

```mermaid
flowchart LR
    U[카카오톡 사용자] -->|메시지| K[Kakao Bot Gateway]
    subgraph GCP["GCP · e2-micro VM (인바운드는 SSH만)"]
        G["integ/gateway.py<br/>systemd: choonsik"]
        H["agent.handle_message<br/>(공개본: 예시 핸들러)"]
        G -->|세션별 큐| H
    end
    K <-->|"WSS (VM → 카카오, 아웃바운드)"| G
    H -->|"① API 키"| GA[Gemini API]
    H -.->|"② 403 시 폴백"| VX[Vertex AI]
    G -->|"POST /v1/bot/callback<br/>skillResponse · simpleText ≤3"| KA[kapi.kakao.com]
    KA --> U
```

VM이 카카오 게이트웨이로 **먼저 연결을 여는** 구조입니다. 그래서 방화벽에서 HTTP/HTTPS 인바운드를 전부 닫고 SSH만 열어 두었습니다.

## 1. GCP 환경 구성

| 구성 | 설정 | 이유 |
|---|---|---|
| 프로젝트 | 개인 결제 계정의 신규 프로젝트(무료 크레딧) | 대회 전용으로 격리하고 비용을 따로 추적 |
| gcloud | **이름 붙인 구성(named configuration)**을 별도로 만들고, 명령마다 `CLOUDSDK_ACTIVE_CONFIG_NAME`로 지정 | 평소 쓰던 기본 구성과 프로젝트를 건드리지 않음 |
| VM | `e2-micro`(공유 vCPU 2, 1GB), `us-central1-a`, Debian 12, 표준 PD 10GB | 상주 데몬 1개에 맞춘 최소 사양 |
| 네트워크 | 고정 외부 IP, 인바운드는 TCP 22만 | 게이트웨이가 아웃바운드 WSS라 공개 포트가 필요 없음 |
| IAM | 기본 Compute SA(Editor)를 **전용 서비스 계정**(`roles/aiplatform.user`만)으로 교체 | 최소 권한. 교체할 때 고정 IP는 유지 |
| Vertex 위치 | `global` | `us-central1`에서는 사용할 모델이 404였음(실측) |
| 비용 | 예산 알림(월 상한 대비 % 알림), Gemini API 키에는 AI Studio 지출 상한 | 예산 알림은 알림만 하므로, 실제 차단은 API 키 상한으로 |
| 정리 | 대회가 끝난 뒤 VM·부트 디스크·고정 IP·미사용 API 키 삭제 | 유휴 과금 방지 |

## 2. 카카오 봇 게이트웨이 (`integ/gateway.py`)

카카오 공식 에코봇 구조를 상시 운영용 데몬으로 확장했습니다.

- **프로토콜**
  - HELLO → IDENTIFY(또는 RESUME) → READY 순으로 연결합니다.
  - 하트비트는 서버 주기의 90%로 보냅니다. ACK가 끊기면 감시자가 4000으로 닫고 다시 연결합니다.
- **재연결**
  - 1001과 네트워크 단절은 RESUME으로 복구합니다. 백오프는 1→2→4…최대 30초이고, 60초 넘게 유지되면 초기화합니다.
  - 4009는 세션을 초기화합니다.
  - 4001·4004에서 공식 예제는 종료합니다. 상시 운영이 목적이므로 **60초 대기 후 새 IDENTIFY**로 바꿨고, CRITICAL 로그를 남깁니다.
- **재시작 단절 최소화**
  - `session_id`와 `seq`를 상태 파일에 저장해 두고, 240초 안에 재기동하면 RESUME합니다.
  - 그 결과 재시작해도 끊기는 시간이 약 2초입니다.
- **중복 연결 방지(4004)**
  - `flock` 파일 잠금으로 호스트당 1개만 실행되게 합니다.
  - 배포 스크립트는 로컬에서 게이트웨이가 돌고 있으면 배포를 거부합니다.
- **메시지 처리**
  - 메시지 ID를 LRU(20,000개)에 넣어 중복을 제거합니다.
  - `botGroupKey:botUserKey`별 큐를 둬서 같은 사용자 메시지는 순서대로, 다른 사용자끼리는 병렬로 처리합니다.
- **시간 예산**
  - 수신 시각부터 **50초 안전 타이머**가 핸들러와 경합합니다. 타이머가 이기면 핸들러를 취소하고 안내 문구를 보냅니다. 콜백은 메시지당 정확히 1회입니다.
- **출력 정리**
  - 말풍선은 최대 3개, 각 500자(UTF-16 단위로 보수 계산)로 맞춥니다.
  - 넘치면 문장 경계에서 나누거나 줄입니다. 퍼징 테스트는 `tests/test_gateway_format.py`에 있습니다.
- **콜드 스타트 완화**
  - 유휴 상태가 270초 이어지면 warmup LLM 호출을 합니다. 2회 연속 실패하면 warmup을 스스로 멈춥니다.
  - 유휴 상태가 20초를 넘으면 콜백 TLS 연결을 미리 엽니다.
- **종료**: SIGTERM을 받으면 새 메시지 수신을 멈추고, 처리 중인 메시지를 최대 25초 동안 마무리합니다.
- **관측**: 이벤트(`start`, `connected`, `disconnect`, `reply`, `alive`)를 JSON 한 줄로 stdout → journald에 남깁니다. `reply`에는 수신→콜백 지연, 큐 대기, 핸들러 시간이 들어갑니다.
- **미디어** (`integ/media.py`)
  - 본문 속 `image:`/`audio:` URL을 받아 LLM 입력에 첨부합니다.
  - SSRF를 막기 위해 사설·루프백·메타데이터 주소를 차단합니다. 크기 5MB, 10초, 리다이렉트 3회로 제한합니다.

## 3. LLM 백엔드 (`agent/llm.py`)

- `google-genai` SDK로 백엔드 두 개를 체인으로 묶었습니다.
  - ① Gemini API 키
  - ② Vertex AI(ADC)
- **403 `PERMISSION_DENIED` 처리**: 해당 백엔드를 300초 동안 건너뛰고 다음 백엔드로 넘어갑니다. 모두 막히면 재시도하지 않고 즉시 실패합니다.
  - 배경: 개발 중 한 프로젝트의 Vertex 호출이 403으로 막혔고, 그때 서비스를 끊지 않고 API 키 경로로 넘어가려고 만든 장치입니다.
- **429·5xx 처리**: 1초 후 1회만 재시도합니다.
- **기타 설정**
  - 호출마다 타임아웃을 둡니다.
  - temperature 0과 고정 seed로 출력 흔들림을 줄입니다.
  - 모델별 thinking 설정과 단계 타임아웃용 빠른 폴백을 둡니다.

## 4. 배포 파이프라인 (`deploy/`)

```bash
export VM_HOST=<VM 외부 IP> VM_INSTANCE_ID=<GCE 인스턴스 ID>   # gcloud가 만든 SSH 키·known_hosts 사용
deploy/deploy.sh echo            # 왕복 확인용 에코봇
deploy/deploy.sh agent <git-sha> # 그 커밋 내용을 그대로 배포(BUILD sha = VM 코드)
```

**`deploy.sh` 단계**
1. 로컬에서 게이트웨이 프로세스가 0개인지 확인합니다.
2. 스테이징: `git archive <sha>`로 뽑거나, 작업 트리라면 `-dirty`를 붙입니다. `MANIFEST.sha256`과 `RELEASE`(SHA, 내용 지문, 모드, 시각)를 생성합니다.
3. VM 초기 설정을 원격에서 sudo로 실행합니다. 멱등이라 매번 실행해도 안전합니다.
4. rsync로 `/opt/choonsik`에 올리고, 권한을 정리한 뒤 VM에서 `sha256sum -c`로 파일 일치를 검증합니다.
5. 서비스 사용자로 `uv sync --frozen --no-dev`를 실행합니다(시스템 Python 3.11, 다운로드 금지). 이어서 import 스모크 테스트를 합니다.
6. systemd 유닛을 설치하고 재시작한 뒤, 20초 안에 journald에서 `"connected"` 이벤트가 보이지 않으면 실패로 처리합니다.

**`vm_setup.sh`** (멱등)
- `rsync`와 `python3-venv`를 설치합니다.
- 시스템 사용자 `choonsik`(nologin)을 만듭니다.
- `uv` 버전을 고정합니다.
- **1GB 스왑**(`swappiness=10`)을 켭니다.
- journald를 영구 보관으로 설정합니다.

**`choonsik.service`**
- `Restart=always`, `StartLimitIntervalSec=0`
- `OOMScoreAdjust=-500`: 1GB VM에서 OOM이 나도 이 서비스를 마지막에 죽이게 합니다.
- `NoNewPrivileges`, `TimeoutStopSec=35`(드레인 시간 고려)
- `EnvironmentFile`로 비밀값이 아닌 설정을 분리합니다.

**`vm_env.sh`**: 재배포 없이 런타임 설정을 바꿉니다.
- `set`은 비밀값이 아닌 키만 허용합니다. 이름에 KEY·TOKEN·SECRET·PASSWORD가 들어가면 거부합니다.
- `push-dotenv`는 키 이름만 출력합니다. `.env`는 SSH stdin으로 넘겨 `umask 077` 임시 파일에 받은 뒤 `install -m 600`으로 설치합니다.
- 재시작 후 다시 연결될 때까지 걸린 시간을 측정합니다.

**`vm.sh`**: 운영 명령 모음입니다. `status`, `logs`, `replies`, `release`, `mem`.

## 5. 멀티 에이전트 개발 방식 (`coord/`)

Claude Code와 Codex 세션 7개에 역할을 나눴습니다(오케스트레이터, 지식, 연동, 에이전트, 테스트, 분석, 게이트). 모두 저장소 하나에서 동시에 작업했습니다.

- **쓰기 권한 훅**: `.claude/settings.json`의 PreToolUse 훅이 `coord.py hook-pre`를 호출합니다. 아래 경우에는 쓰기를 차단합니다.
  - 역할별 소유 경로(`coord/owners.json`) 밖에 쓰는 경우
  - 읽기 전용 원문에 쓰는 경우
  - 필독 문서의 sha256이 기록되기 전에 쓰는 경우
  - 경로는 대소문자, 유니코드, 심볼릭 링크로 우회하지 못하게 정규화합니다. 훅 내부 오류가 나면 차단합니다(fail-closed).
- **공유 보드**: `SHARED_BOARD.md` 하나에만 기록합니다.
  - `fcntl` 잠금 → 임시 파일 → `os.replace`로 원자 교체한 뒤 `chmod 444` 합니다.
  - 저장할 때마다 sha256을 남기고, `audit`이 coord를 거치지 않은 직접 편집을 찾아냅니다.
- **실행 장부**: `log add`로 기록합니다.
  - 실패 기록에는 원인과 재시도 금지사항이 필수입니다.
  - 실패한 작업을 다시 시도하려면 `--retry-of`와 `--change`(달라진 점)를 붙여야 합니다.
- **인계(HANDOFF)**: 세션이 끊겨도 다른 세션이 바로 이어받을 수 있게, 필수 항목을 검증한 인계 블록을 남깁니다.
- **알림**: PostToolUse 훅이 아직 읽지 않은 보드 이벤트를 다음 턴의 컨텍스트에 넣습니다.

```bash
cp coord/BOARD_TEMPLATE.md SHARED_BOARD.md && chmod 444 SHARED_BOARD.md
AGENT_ID=A2 python3 coord/coord.py log add --task "게이트웨이 왕복" --cmd "integ.gateway --mode echo" --evidence logs/x --result ok
AGENT_ID=A0 python3 coord/coord.py pull
```

## 화면

| 에코 모드 왕복 확인 | 에이전트 모드 응답 (대회 내용은 가림) | 대회 종료 |
|---|---|---|
| ![echo](docs/images/kakao_echo.png) | ![chat](docs/images/kakao_chat.png) | ![end](docs/images/contest_end.png) |

## 로컬 실행

```bash
uv sync
cp .env.example .env                                  # 값 채우기(커밋 금지)
uv run python -m integ.local_chat --echo              # 카카오 없이 REPL(에코)
uv run python -m integ.local_chat                     # 예시 핸들러 + Gemini
uv run python -m integ.gateway --mode echo            # 실제 카카오 게이트웨이 연결
uv run python -m integ.selftest_gateway              # 모의 WSS 서버로 게이트웨이 자체 검사(29항목)
uv run python tests/test_gateway_format.py            # 출력 형식 퍼징
```

## 구조

```text
integ/   gateway.py(카카오 WSS 데몬) · media.py(SSRF 방지 미디어 수집) · local_chat.py · selftest_gateway.py
agent/   llm.py(백엔드 체인) · format.py(말풍선 포맷터) · __init__.py(공개용 예시 핸들러)
deploy/  deploy.sh · vm_setup.sh · vm_env.sh · vm.sh · choonsik.service
coord/   coord.py(보드·훅·장부) · owners.json(예시) · BOARD_TEMPLATE.md
tests/   test_gateway_format.py
```
