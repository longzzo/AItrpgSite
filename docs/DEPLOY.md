# 친구들과 함께 접속하기 (리슨 서버)

**구조**: 내 PC가 호스트다(Ollama·ComfyUI·NVIDIA 키를 가진 쪽). 친구들은 브라우저로 접속만 하면 된다. 게임의 "리슨 서버"와 같다. 프론트엔드가 접속 주소를 자동 인식하도록 만들어져 있어 **코드 수정은 필요 없다.**

> GitHub Pages로는 못 올린다 — Pages는 정적 파일만 되고, 이 앱은 Python 백엔드 + WebSocket이 돌아야 하기 때문.

---

## A. 같은 와이파이 (제일 간단)

친구가 같은 집/공간의 같은 네트워크에 있을 때.

1. 호스트 PC에서 실행:
   ```
   python serve.py
   ```
   시작하면 콘솔에 이렇게 나온다:
   ```
     같은 와이파이:  http://192.168.x.x:8000   ← 친구에게 공유
   ```
2. **Windows 방화벽 허용** (최초 1회). 관리자 PowerShell에서:
   ```
   New-NetFirewallRule -DisplayName "TRPG 8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow
   ```
   (또는 처음 실행 시 뜨는 방화벽 팝업에서 "개인 네트워크 허용")
3. 친구는 브라우저에 위 `http://192.168.x.x:8000` 을 입력 → 플레이 → 방 코드로 참가.

---

## B. 다른 집/외부 인터넷 (터널)

친구가 다른 네트워크에 있을 때. 공유기 포트포워딩 대신 **터널**이 가장 쉽고 안전하다.

### Cloudflare Tunnel (무료, 계정 불필요, WebSocket 지원)
1. `cloudflared` 설치: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/
2. 서버를 켠 상태에서:
   ```
   cloudflared tunnel --url http://localhost:8000
   ```
3. 출력되는 `https://<랜덤>.trycloudflare.com` 주소를 친구에게 공유. 끝.
   - HTTPS라 프론트가 자동으로 `wss://` WebSocket을 쓴다(이미 대응됨).

### 대안
- **Tailscale**(고정 친구 그룹): 서로 Tailscale 설치 → 호스트의 Tailscale IP(100.x.x.x)로 접속. 사설 VPN이라 외부 노출 없음. 제일 안전.
- **ngrok**: `ngrok http 8000` — 간단하지만 무료 티어에 세션 제한.

---

## 보안 주의 (외부 공개 시)
- 인터넷에 열면 **주소를 아는 누구나** 접속해 NVIDIA 무료 쿼터(40 RPM)를 쓸 수 있다. 터널 주소는 아는 친구에게만 공유.
- 방 참가는 6자리 코드로 게이팅되지만, 로비·저작 화면은 열려 있다. 공개 배포 전이라면 신뢰하는 사람에게만 주소를 주는 것으로 충분. (로그인/비번은 미구현 — 필요하면 추가 가능.)
- 오래 안 쓰면 서버를 끄자(`Ctrl+C`).

## 참고
- 포트 변경: `config.yaml` 의 `server.port` (serve.py가 이 값을 따름) 또는 `python serve.py --port 9000`.
- 이 PC에서만 쓰려면: `python serve.py --local`.
- 여러 친구가 같은 방에서 턴제로 진행 → SQLite 단일 연결로 충분(행동은 방마다 직렬화됨).
- ComfyUI 삽화는 호스트 PC의 GPU로 생성된다(친구 PC는 결과 이미지만 받음).
