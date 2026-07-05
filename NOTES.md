# TRPG 플랫폼 노트 — 1(코어)·2(저작+RAG)·3(플레이 멀티+이미지) 완료 (2026-07-06)

## 실행
```
pip install -r requirements.txt
python -m uvicorn app.main:app --port 8000     # 서버 → http://127.0.0.1:8000 (웹 UI)
python -m pytest -q                            # 테스트 (86개)
```
의존성: fastapi, uvicorn, **websockets**(멀티플레이 필수), httpx, pydantic, PyYAML (+pytest). 프론트는 빌드 없는 정적 파일(web/).
키: 프로젝트 루트 `.env`에 `NVIDIA_API_KEY=...` (시작 시 자동 로드, utf-8-sig). OS: Windows 11, Python 3.12.
플레이 진입: 웹에서 (로그인 후) 홈 → 플레이 → 방 만들기(캠페인·캐릭터 선택) → 6자리 접속 코드 공유 → 친구가 참가.
공유/원격 접속: `python serve.py`(0.0.0.0 바인딩, 시작 시 공유 URL·초대코드 콘솔 출력). 상세 docs/DEPLOY.md.

## 로그인 (친구 서버 인증)
- `config.yaml` `auth.enabled`(기본 true). false면 무인증(로컬 단독/테스트).
- 계정: 아이디+비밀번호(**PBKDF2-SHA256 해시**, 평문 저장 안 함, 새 의존성 없음). 첫 가입자=관리자.
- 가입은 **초대 코드** 필요: `TRPG_INVITE_CODE` 환경변수, 미설정 시 시작할 때 자동 생성해 콘솔에 표시(호스트가 친구에게 공유).
- 세션: httponly 쿠키(원본 토큰), DB엔 sha256만. `/v1/*`·`/ws/*` 전부 보호(미로그인 → /login.html 리다이렉트). 정적 파일·`/v1/auth/*`·`/health`는 공개.
- 파일: app/auth/service.py, app/api/auth.py, web/login.html, web/js/auth.js(가드+상단바 사용자칩).

## 모델 라우팅 (config.yaml `llm.roles`)
- narrative/authoring → NVIDIA `meta/llama-3.3-70b-instruct` (자동 선별, 스트리밍)
- util(의도·개연성) → Ollama `qwen2.5:7b-instruct`
- embedding → Ollama `nomic-embed-text` (전용 임베딩 모델만 허용, 없으면 해시 폴백)
- 장애 대응: 429/타임아웃 재시도(지수 백오프) → 모델 폴백(1개) → **호출 시점 백엔드 폴백**(예: NVIDIA 혼잡 → 로컬로 서사 계속) → mock. 무료 티어 혼잡 시간대엔 턴당 1~5분 걸릴 수 있음.

## 룰셋 (rules/ruleset.md — 사람 편집, 시작 시 검증)
능력치 6종(3~20) · 수정치 `(score-10)//2` · 5e XP 표 · 아이템 5티어(legendary=레벨15+dm_grant) · 무기/DC/CR 표. 저작 모드로 저장 시 파싱 검증→백업→핫스왑.

## 2단계에서 붙인 것
```
app/rag/            청커(헤딩 단위) + RagStore(임베딩 색인·하이브리드 검색)
app/authoring/      AuthoringService(세계/룰북 빌더·정합성·저장) + prompts
app/api/authoring.py  /v1/authoring/* 라우터
web/                웹 앱 뼈대: index.html(허브) + authoring.html(저작 화면) + js/css
```
- **RAG**: `data/lore/*.md` + `rules/ruleset.md` → 청킹 → nomic 임베딩(문서/질의 프리픽스) → SQLite `rag_chunks`(BLOB). 검색 = 코사인 65% + 어휘겹침 35%(한국어 조사 대응 바이그램). mtime 증분 색인. 매 턴 개연성·서사 프롬프트에 `[세계관 참고자료]` 주입, "문서가 룰셋과 충돌하면 문서 우선" 지시 포함.
- **저작**: 세션(DB `authoring_sessions`) 기반 대화 → AI가 전체 초안(JSON) 반환 → 섹션별 직접 편집 → 저장. 세계=`data/lore/{tone,geography,factions,history,magic,npcs}.md`, 룰북=`rules/ruleset.md`(검증 실패 시 저장 거부, `.bak-타임스탬프` 백업, 런타임 핫스왑). 기존 문서 import(`/v1/authoring/import`) 후 확장 가능 — 새 세션 초안은 저장된 lore에서 로드됨.
- **정합성**: `/v1/authoring/consistency` — lore↔룰셋 모순을 LLM이 JSON 경고 목록으로. 최종 결정은 사람.

## 3단계용 인터페이스 메모
- 플레이 화면: `web/` 에 play.html 추가, 기존 REST(`/v1/sessions/{id}/turn`) 또는 WebSocket 랩핑(`TurnEngine.run_turn`은 순수 async — `hooks/multiplayer.broadcast_turn_result`가 방송 지점).
- 캠페인별 lore 스코프: `rag_chunks`에 campaign_id 컬럼 추가 + `retrieve_context(query, campaign_id)` 필터 (시그니처는 이미 campaign_id를 받음).
- 이미지: `hooks/imagegen.on_narration()`이 서사 확정마다 호출됨 — 여기서 util 모델로 프롬프트 추출→SDXL 큐.
- 저작 산출물 형식: lore는 자유 마크다운(헤딩 권장 — 청킹 단위), 룰셋은 파서 형식(`- key: value` + 표) 준수 필수.

## 검증 결과 (2단계)
- pytest **72/72**: RAG(청킹·증분색인·순위·min_score·턴 주입), 저작(생성→수정→저장 전 흐름, 깨진 룰셋 저장 거부, 핫스왑, 정합성 경고, import, 입력 검증, LLM 장애 503), LLM(빈 스트림 재시도, 호출 시점 백엔드 폴백) + 1단계 전체 회귀.
- 라이브(실모델): NVIDIA 70B로 세계 초안 생성(6섹션)→채팅 수정(사용자 지시 반영)→저장(6파일+색인 24청크) 완주 / 정합성: 심어둔 모순("활 없는 세계"↔룰셋 활)을 **high 경고로 정확 감지** / nomic 실색인·하이브리드 검색 순위 확인 / **플레이 턴 서사가 저작 lore(로만 자르코·몰락항 통행세)를 RAG로 인용** / UI: 세션 복원·프리뷰·모바일 반응형·콘솔 무에러.
- 고친 것: rag_chunks FK 순서, mock 한국어 임베딩(바이그램), mock 정합성 오탐, nomic 프리픽스+하이브리드 점수(순위 품질), 빈 스트림 재시도, NVIDIA 혼잡 대응(타임아웃 75s·재시도 1회·백엔드 폴백), extract_json 문자열 내 중괄호.

## 3단계에서 붙인 것
```
app/multiplayer/rooms.py   RoomManager — 방·파티·이니셔티브 전투 상태 기계, 코어 run_turn 랩핑
app/api/play.py            /v1/rooms, /v1/campaigns/{id}/characters, WS /ws/rooms/{code}, /v1/sessions/{id}/images
app/imagegen/comfy.py      ComfyUI SDXL 클라이언트 (prompt→history 폴링→view PNG)
app/imagegen/service.py    트리거 판정 + 로컬 유틸로 SDXL 프롬프트 추출 + 병렬 생성 파이프라인
web/play.html + play.css + js/play.js   로비·캐릭터 생성 모달·4분할 게임 화면
db: session_players / turn_images 테이블, sessions.room_id 활용
```
- **멀티플레이**: 방=세션1개(room_id=6자리 코드)+파티(session_players)+WS 목록. 방마다 asyncio.Lock으로 행동 직렬화. WS 이벤트: joined/party_update/turn_started/turn_progress/turn_result/combat_state/image_status/error. 재접속=client_token(localStorage)으로 슬롯+최근 로그 복구.
- **전투 상태 기계**: 적대 엔티티 공격 시 자동 시작 → 파티 전원 이니셔티브(서버 d20+DEX) 정렬 → 순서 강제(순서 밖 행동 거부)·라운드 진행·죽은 파티원 건너뜀 → 적 전멸 시 종료. 다중 적 지원(new_room_state).
- **이미지**: 서사 확정 시 트리거(scene 첫턴/kill 처치/combat 공격+간격/interval N턴) → 로컬 util 모델이 한국어 서사→영어 SDXL 프롬프트 → ComfyUI 생성(DM 서사와 병렬, create_task). ComfyUI 꺼지면 status=unavailable로 프롬프트만 저장(켜면 재사용).
- **40 RPM**: NVIDIA 클라이언트의 요청 큐(min_interval 1.5s)로 계층에서 강제 + 방 Lock으로 동시 행동 직렬화.

## 검증 결과 (3단계)
- pytest **86/86**: 멀티(방 생성/조회, 2인 접속·브로드캐스트, 이니셔티브 순서 강제, 재접속 복구, 방 만원 거부) + 이미지(트리거 규칙, 프롬프트 추출, ComfyUI mock 생성/다운 폴백) + 1·2단계 전체 회귀.
- 라이브(실서버, 실 NVIDIA/Ollama): **2 WS 클라이언트 동시 접속→P1 공격→양쪽 turn_result 브로드캐스트→실 서사→이니셔티브(카이22/라라9)→순서 밖 행동 거부** 완주. 이미지: 한국어 서사→로컬 모델이 영어 SDXL 프롬프트 생성("knight, dungeon, goblins, sword clash…")→ComfyUI 미가동이라 unavailable. 프론트: 로비·캐릭터 생성·게임 3분할(시트 HP바/능력치, 파티 이니셔티브, 주사위, 삽화)·참가 흐름·모바일 반응형·콘솔 무에러.
- 고친 것: **uvicorn WS 라이브러리 누락(websockets 설치)**, **CSS [hidden]가 display:flex에 무시되던 버그(뷰/모달 겹침) → [hidden]{display:none!important}**, NVIDIA 혼잡 시 형제 모델 순회로 폴백 5분 걸리던 것 → 혼잡(retryable) 감지 시 곧장 백엔드 폴백.

## 추가 기능 (2026-07-06, "다 해" 요청으로 전부 구현)
| 기능 | 내용 | 위치 |
|---|---|---|
| 서사 스트리밍 | 토큰을 도착하는 대로 WS로 흘려보냄(narration_token). client.chat_stream/router.chat_stream/turn_loop on_token | llm/client·router, engine/turn_loop, multiplayer/rooms, web/play.js |
| 되묻기(clarify) | 의도가 모호하면 상태 변화 없이 DM이 되물음 | engine/schemas Intent.clear/question, turn_loop |
| 긴 세션 요약 | context_turns마다 지난 진행을 util 모델로 요약해 state.summary에 압축, 서사에 주입 | turn_loop._maybe_update_summary, prompts.summary_messages |
| 인카운터 생성기 | CR 표 기반 적 생성(validate_monster 검증) + 방 방송. POST /v1/rooms/{code}/encounter | engine.build_encounter, multiplayer.spawn_encounter |
| 턴 롤백 | turn_log에 snapshot 저장 → 마지막 턴 취소·상태 복원. WS "rollback" | repo TurnLog.snapshot, turn_loop.rollback_last_turn |
| OOC 채팅 | 방 잡담(게임 무관). WS "chat" | multiplayer.handle_chat, web/play.js |
| 캐릭터 소유·삭제·종족 | owner_user_id/race 컬럼, DELETE /v1/characters/{id}(본인+미사용만) | db migrate, repo, api/play |
| 캠페인별 lore | data/lore/c<id>/ 문서는 그 캠페인에서만 검색(전역 lore와 병합) | rag/store campaign_id, hooks/rag |
| 보안 | 로그인 5회 실패 시 5분 잠금, IP 로깅, HTTPS(터널)면 secure 쿠키 | auth/service rate limit, api/auth |
| 주사위 연출 | 등장 애니메이션 + 크리티컬 펄스/실패 흔들림 | web/css/play.css |

DB 마이그레이션: 기존 data/trpg.db도 시작 시 자동으로 새 컬럼 추가(database._migrate). 테스트 105개.

## 알려진 한계
- **NVIDIA 무료 티어 혼잡(특히 야간)**: 서사/저작이 분 단위 지연 후 로컬 폴백(품질↓). 낮 시간 권장.
- **ComfyUI 미설치**: 이미지는 프롬프트 생성까지만(unavailable). 설치·SDXL 배치 후 자동 생성(아래 안내).
- 스크린샷 자동화 도구는 play 화면의 25초 하트비트 타이머로 idle 대기 불가(제품 무관) — 실사용엔 영향 없음.
- nomic 한국어 임베딩 중간 수준(어휘 하이브리드로 보완, bge-m3로 교체 가능).
- 저작 UI 동시 편집 미지원.
