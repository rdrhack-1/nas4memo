# nas4me (Personal NAS AI Assistant)

개인 서버(시놀로지 NAS, 미니 PC, 라즈베리파이, 일반 PC Docker)에서 **50MB 미만 메모리**로 가볍게 띄워 쓰는 **개인 전용 AI 포스트잇 메모 & 자동화 비서**입니다.

## 주요 기능
- **포스트잇 메모 & 댓글 AI 채팅**: 1칸 입력창으로 메모를 남기면 AI가 자동 분류하고 폴더별 마크다운(`.md`)으로 저장합니다. 메모나 댓글에서 `@ai` 또는 체크박스로 질문하면 대화 맥락을 이어서 답장합니다.
- **멀티 AI 선택 지원**: `.env`에서 **Gemini / OpenAI(GPT·Ollama·Groq 호환) / Claude / AI 끄기(로컬 규칙)** 중 원하는 엔진을 자유롭게 선택할 수 있습니다.
- **사진 · 영수증 OCR**: 사진 첨부 또는 `Ctrl + V` 붙여넣기로 텍스트를 자동 인식해 메모에 기록합니다.
- **미니 지도 & 지도 앱 연동**: 메모/댓글에 장소가 있으면 카드 안에 미니 지도를 띄우고 **네이버 지도** 또는 **Google 지도** 바로가기 버튼을 생성합니다.
- **Google 캘린더 양방향 연동 (선택)**: 날짜·시간이 있는 메모를 자동 등록하고, 댓글 변경·메모 삭제 시 캘린더 일정도 함께 동기화합니다.
- **선택형 백그라운드 잡**: NAS 이상 로그 감시, 월간 시중은행 1년 예금 금리 브리핑(한국), 이메일/학회 자동화 템플릿(`apps_script_templates/`) 포함.

---

## 빠른 시작 (3단계)

### 1. 설정 파일 생성
```bash
cp .env.example .env
```
`.env` 파일을 열어 본인이 사용할 AI(`AI_PROVIDER`), API 키, 알림(`NOTIFY_PROVIDER`), 프리셋(`POSTIT_PROFILE`) 등을 입력합니다.

### 2. Docker 실행
```bash
docker compose up -d
```
*(프로젝트 이름: `nas4me`)*

### 3. 브라우저에서 열기
- `http://<내-서버-IP>:8765/memo`

---

## 주요 옵션 (`.env`)

| 옵션 | 선택값 | 설명 |
|---|---|---|
| `AI_PROVIDER` | `gemini` \| `openai` \| `claude` \| `none` | 사용할 AI 엔진 선택 (`openai`는 `OPENAI_BASE_URL`로 Ollama 등 로컬 LLM 호환) |
| `POSTIT_PROFILE` | `general` \| `medical` | `general`(업무/일정/아이디어/생활) 또는 `medical`(환자/일정/아이디어/생활 + 실명 마스킹) |
| `MAP_PROVIDER` | `naver` \| `google` \| `none` | 장소 감지 시 표시할 지도 서비스 선택 |
| `NOTIFY_PROVIDER` | `ntfy` \| `none` | 스마트폰 푸시 알림 사용 여부 (`NTFY_SERVER`, `NTFY_TOPIC`) |
| `ENABLE_CALENDAR_SYNC` | `true` \| `false` | Google 캘린더 양방향 연동 사용 여부 (`apps_script_templates/` 참고) |
| `ENABLE_LOG_MONITOR` | `true` \| `false` | NAS 시스템/보안 로그 감시 활성화 여부 |
| `ENABLE_BANK_RATES` | `true` \| `false` | 매월 한국 1금융권 정기예금 금리 브리핑 활성화 여부 |

---

## Gmail · Google 캘린더 연동 템플릿 (`apps_script_templates/`)
Gmail 학회 메일 자동 캘린더 등록, 오래된 메일 정리, 메모 앱 캘린더 웹훅이 필요하면 `apps_script_templates/`의 `.gs` 파일을 본인의 Google Apps Script 프로젝트에 붙여넣고, **프로젝트 설정 → 스크립트 속성**에 `GEMINI_API_KEY`, `CALENDAR_WEBHOOK_SECRET`, `NTFY_SERVER`, `NTFY_TOPIC`을 입력해 사용하세요.

## 라이선스
MIT License
