# ComfyUI + SDXL 준비 (이미지 생성)

이미지는 로컬 ComfyUI로 생성한다. 없으면 게임은 정상 동작하고 삽화만 "이미지 서버 꺼짐(프롬프트만 저장)"으로 표시된다. 켜면 그 시점부터 자동 생성된다.

## 1. 설치
- ComfyUI: https://github.com/comfyanonymous/ComfyUI (Windows portable 권장)
- SDXL 체크포인트를 `ComfyUI/models/checkpoints/` 에 배치. 기본 기대 파일명: `sd_xl_base_1.0.safetensors`
  - 다운로드: https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0 (`sd_xl_base_1.0.safetensors`)
  - 다른 파일명을 쓰면 `config.yaml`의 `imagegen.checkpoint`를 그 이름으로 바꾼다.

## 2. 실행 (API 모드)
```
python main.py --listen 127.0.0.1 --port 8188
```
- 기동 확인: 브라우저에서 http://127.0.0.1:8188 접속 또는 `curl http://127.0.0.1:8188/system_stats`
- TRPG 서버는 `config.yaml`의 `imagegen.comfyui_url`(기본 `http://127.0.0.1:8188`)로 자동 연결한다.

## 3. VRAM (12GB) 공존 메모
- 무거운 DM 서사는 NVIDIA 클라우드라 로컬 GPU를 쓰지 않는다 → SDXL이 GPU를 거의 독점.
- 로컬 유틸(qwen2.5:7b, 의도·개연성·이미지 프롬프트)이 함께 도는데, 빠듯하면:
  - 더 작은 유틸 모델로: `ollama pull qwen2.5:3b-instruct` (config의 ollama.preferred_models 상위에 이미 있음 → 자동 선택)
  - 또는 유틸을 CPU로: `OLLAMA_NUM_GPU=0` 환경변수로 Ollama 기동

## 4. 동작 확인
게임에서 한 턴 진행 → 우측 "삽화" 패널에 "삽화 생성 중…" → 완성 이미지 표시.
생성물은 `data/images/`에 저장되고 `/images/<파일명>`으로 서빙된다.

## 조정 (config.yaml `imagegen`)
- `every_n_turns`(주기 삽화), `min_gap_turns`(삽화 간 최소 간격), `steps`/`cfg_scale`(품질/속도), `width`/`height`, `style_suffix`(화풍), `negative_prompt`.
