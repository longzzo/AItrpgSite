"""공유용 실행 스크립트 (리슨 서버).

    python serve.py            # 0.0.0.0 바인딩 → 같은 와이파이의 다른 PC에서 접속 가능
    python serve.py --local    # 127.0.0.1 바인딩 → 이 PC에서만 (기본 개발용)

포트는 config.yaml 의 server.port 를 따른다. 시작하면 공유할 주소가 콘솔에 표시된다.
인터넷(다른 집)에서 접속하려면 터널이 필요하다 — docs/DEPLOY.md 참고.
"""

from __future__ import annotations

import argparse

import uvicorn

from app.config import load_config


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--local", action="store_true", help="127.0.0.1 로만 바인딩 (외부 접속 차단)")
    parser.add_argument("--port", type=int, default=None, help="config 의 포트를 덮어씀")
    args = parser.parse_args()

    cfg = load_config()
    host = "127.0.0.1" if args.local else "0.0.0.0"
    port = args.port or cfg.server.port
    # host="0.0.0.0" 로 바인딩하면 LAN의 다른 기기가 이 PC의 IP:port 로 접속할 수 있다.
    uvicorn.run("app.main:app", host=host, port=port, ws="auto")


if __name__ == "__main__":
    main()
