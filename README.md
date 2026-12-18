# aitop100-kakao-gateway

> AI_TOP_100 [2026] 예선 · 카카오톡 아웃바운드 WebSocket 게이트웨이 및 GCP 최소권한 배포 인프라

- **수행 시기 / 형태**: `2026.10` · 개인 (`2026.04` AI_TOP_100 CAMPUS 본선 100인 선발 이후 참가한 `2026.10` 본대회 예선 인프라 공개 정제본 — 대회 규정상 문제·프롬프트·평가 데이터 제외)
- **핵심 스택**: `Python (asyncio)` · `WebSocket` · `GCP`

## 아키텍처
```mermaid
flowchart LR
    Kakao["Kakao Bot Gateway"] <-- "Outbound WSS (HELLO / RESUME)" --- Daemon["GCP e2-micro 상주 데몬 (Inbound HTTP 무개방)"]
    Daemon --> Primary["Gemini API"]
    Daemon -. "403 차단 시 자동 폴백" .-> Fallback["Vertex AI (global · 최소권한 SA)"]
```

## 핵심 기능
- **비동기 아웃바운드 WebSocket 게이트웨이(`integ/`)**: VM에서 카카오 봇 게이트웨이로 먼저 연결을 여는 역방향 WSS 데몬(`HELLO → IDENTIFY/RESUME → READY`), 하트비트 감시 루프와 메시지 핸들러 `asyncio` 태스크 분리로 이벤트 루프 블로킹 방지
- **인바운드 무개방 최소권한 인프라(`deploy/`)**: GCP `e2-micro` 방화벽 HTTP/HTTPS 인바운드 전면 차단(SSH 전용) 및 `roles/aiplatform.user` 단일 권한 서비스 계정 격리
- **이중 LLM 폴백 및 무결성 배포**: Gemini API 키 `403` 차단 시 Vertex AI(`global`) 자동 전환, `git archive` + `sha256` 대조 + `uv sync --frozen` + `systemd` 무중단 재시작

## 핵심 트러블슈팅 및 검증
- **장시간 상주 세션 순단(`1001`) 및 하트비트 무응답 유령 연결 복구**
  - **원인**: 네트워크 순단 또는 하트비트 ACK 누락 시 소켓이 반개방 상태로 고착되어 메시지 수신이 중단되는 현상 확인
  - **해결**: 서버 주기의 90% 하트비트 감시 태스크가 무응답 감지 시 `4000` 코드로 소켓을 닫고 지수 백오프(`1→30s`) `RESUME` 프로토콜로 세션 재개(60초 이상 안정 유지 시 백오프 초기화)
- **Vertex AI 리전 엔드포인트 `404` 및 예산 초과 방어**
  - **원인**: `us-central1` 리전 호출 시 대상 Gemini 모델 `404` 발생 및 클라우드 예산 알림의 하드 차단 불가 확인
  - **해결**: 실측 검증 후 `global` 엔드포인트로 전환하고 API 키 지출 상한과 대회 종료 후 리소스 회수 스크립트 결합
- **자동 시나리오 통과와 실제 상담 대화 원문 간 정합성 교차 감사**
  - **검증**: 공개 시나리오 15건 자동 통과 후 대화 로그 수동 감사에서 고객 발화 전 사유 선행 기입·긴급 배송 우선순위 미반영 한계를 식별·문서화

## 빠른 실행
```bash
uv sync --frozen
uv run pytest
```

## 디렉터리 구조
```text
├── integ/          # 카카오 아웃바운드 WSS 프로토콜·하트비트·RESUME 복구 게이트웨이
├── agent/          # 공개용 예시 비동기 메시지 핸들러 인터페이스
├── deploy/         # GCP systemd 유닛 및 sha256 무결성 검증 배포 스크립트
├── coord/          # 로컬 개발 작업 조율 유틸리티
└── tests/          # 게이트웨이 프로토콜·재연결 단위 테스트
```
