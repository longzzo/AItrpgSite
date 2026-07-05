# 잿불 공방 (Emberforge) — AI TRPG 플랫폼

AI와 세계관·룰북을 함께 만들고(저작), 그 세계로 친구들과 웹에서 함께 하는 D&D 5e 스타일 판타지 액션 TRPG. DM 두뇌는 클라우드 LLM(NVIDIA NIM), 유틸·임베딩·이미지 프롬프트는 로컬 Ollama, 삽화는 로컬 ComfyUI(SDXL).

> ⚠️ **GitHub Pages로는 실행할 수 없습니다.** 이 앱은 Python(FastAPI) 백엔드 + WebSocket + SQLite가 돌아가야 합니다. Pages는 정적 파일만 서빙합니다. 실제 플레이는 아래 "직접 호스팅"을 참고하세요. (이 저장소는 **소스 코드 배포**용입니다.)

## 기능
- **코어 엔진**: 룰셋(`rules/ruleset.md`, 사람이 편집)·주사위·개연성 검증·DM 턴 루프. 숫자 계산은 전부 서버, LLM은 서술만.
- **듀얼 LLM 라우팅**: 역할별로 NVIDIA(서사·저작)/Ollama(유틸·임베딩)를 자동 선택. 혼잡·장애 시 재시도→모델/백엔드 폴백→mock.
- **저작 모드 + RAG**: AI와 대화로 세계관·룰북 공동 제작 → `data/lore/*.md` 저장 → nomic 임베딩 색인 → 플레이 중 관련 설정을 DM 프롬프트에 주입.
- **웹 멀티플레이**: WebSocket 방(6자리 접속 코드), 이니셔티브 전투 순서, 실시간 브로드캐스트, 재접속 복구.
- **이미지 연동**: 서사 → 로컬 모델이 SDXL 프롬프트로 변환 → ComfyUI 생성(DM 서사와 병렬).
- **로그인**: 개인 계정(PBKDF2 해시) + 초대 코드 가입 + 쿠키 세션. 끄기 가능.

## 요구 사항
- Python 3.12+
- [Ollama](https://ollama.com) (로컬) + 모델: `ollama pull qwen2.5:7b-instruct` , `ollama pull nomic-embed-text`
- NVIDIA NIM API 키 (무료 티어, https://build.nvidia.com) — 없으면 서사도 로컬로 폴백(품질↓)
- (선택) [ComfyUI](https://github.com/comfyanonymous/ComfyUI) + SDXL 체크포인트 — 삽화용. 없으면 프롬프트만 저장

## 설치 & 실행
```bash
pip install -r requirements.txt

# NVIDIA 키 설정 (프로젝트 루트에 .env 파일)
echo NVIDIA_API_KEY=nvapi-발급받은키 > .env

# 로컬 실행
python -m uvicorn app.main:app --port 8000        # http://127.0.0.1:8000

# 테스트
python -m pytest -q
```

## 친구들과 함께 (직접 호스팅)
내 PC가 호스트가 되고 친구는 브라우저로 접속합니다("리슨 서버").
```bash
python serve.py           # 0.0.0.0 바인딩 + 공유 주소·초대코드 콘솔 출력
```
- **같은 와이파이**: 콘솔에 뜨는 `http://192.168.x.x:8000` 을 공유 (방화벽 허용 필요).
- **인터넷**: 터널 사용 — `cloudflared tunnel --url http://localhost:8000` → 나오는 https 주소 공유.
- 자세히: [docs/DEPLOY.md](docs/DEPLOY.md) · 이미지: [docs/COMFYUI_SETUP.md](docs/COMFYUI_SETUP.md)

## 로그인
`config.yaml`의 `auth.enabled`(기본 true). 서버 시작 시 콘솔에 **가입 초대 코드**가 표시됩니다(또는 `TRPG_INVITE_CODE` 환경변수로 고정). 첫 가입자가 관리자. 로컬 단독으로 쓰려면 `auth.enabled: false`.

## 구조
```
app/
  config.py        설정 로딩·검증 (.env 자동 로드)
  llm/             듀얼 백엔드 클라이언트·역할 라우터·mock
  rules/           룰셋 파서·엔진·주사위
  engine/          DM 턴 루프·개연성·프롬프트
  rag/             청커·벡터 스토어(하이브리드 검색)
  authoring/       세계/룰북 빌더·정합성
  multiplayer/     방·이니셔티브 전투 상태 기계
  imagegen/        ComfyUI 클라이언트·이미지 파이프라인
  auth/            계정·세션
  api/             auth·authoring·play 라우터
  hooks/           확장 훅 (turn_loop이 호출하는 지점)
web/               정적 프론트 (로그인·홈·저작·플레이)
rules/ruleset.md   사람이 편집하는 룰 문서
config.yaml        런타임 설정
```

## 라이선스
개인 프로젝트.
