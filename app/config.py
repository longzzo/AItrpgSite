"""config.yaml 로딩·검증. 시작 시 한 번 로드하며 잘못된 값은 즉시 실패시킨다."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent

RoleName = Literal["narrative", "util", "embedding"]
BackendName = Literal["nvidia", "ollama", "mock"]


def load_dotenv(path: str | Path | None = None) -> None:
    """프로젝트 루트의 .env를 os.environ에 로드 (의존성 없이 최소 파서).

    이미 셸에 설정된 실제 환경변수가 우선한다(.env가 덮어쓰지 않음).
    형식: KEY=VALUE 한 줄, '#' 주석·빈 줄 무시, 값의 양쪽 따옴표 제거.
    """
    env_path = Path(path) if path else PROJECT_ROOT / ".env"
    if not env_path.exists():
        return
    # utf-8-sig: PowerShell 등이 붙이는 BOM을 자동으로 제거 (키 이름 앞 보이지 않는 문자 방지)
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(8000, ge=1, le=65535)


class DatabaseConfig(BaseModel):
    path: str = "data/trpg.db"

    def resolved_path(self) -> Path:
        p = Path(self.path)
        return p if p.is_absolute() else PROJECT_ROOT / p


class RulesConfig(BaseModel):
    path: str = "rules/ruleset.md"

    def resolved_path(self) -> Path:
        p = Path(self.path)
        return p if p.is_absolute() else PROJECT_ROOT / p


class GameConfig(BaseModel):
    language: str = "ko"
    context_turns: int = Field(8, ge=1, le=50)
    max_input_chars: int = Field(2000, ge=1)
    max_players: int = Field(5, ge=1, le=10)      # 방 최대 인원
    recover_turns: int = Field(12, ge=1, le=50)   # 재접속 시 복구할 최근 턴 수


class ImagegenConfig(BaseModel):
    enabled: bool = True
    comfyui_url: str = "http://127.0.0.1:8188"
    checkpoint: str = "sd_xl_base_1.0.safetensors"
    width: int = Field(1024, ge=256, le=2048)
    height: int = Field(1024, ge=256, le=2048)
    steps: int = Field(20, ge=1, le=100)
    cfg_scale: float = Field(7.0, gt=0)
    negative_prompt: str = "text, watermark, low quality, deformed, blurry"
    style_suffix: str = "fantasy illustration, detailed, dramatic lighting, concept art"
    every_n_turns: int = Field(6, ge=1)           # 주기 트리거
    min_gap_turns: int = Field(3, ge=0)           # 이미지 간 최소 턴 간격 (scene/kill 제외)
    timeout_s: float = Field(300, gt=0)
    output_dir: str = "data/images"

    def resolved_output_dir(self) -> Path:
        p = Path(self.output_dir)
        return p if p.is_absolute() else PROJECT_ROOT / p


class RagConfig(BaseModel):
    enabled: bool = True
    top_k: int = Field(3, ge=1, le=20)
    min_score: float = Field(0.30, ge=-1.0, le=1.0)
    chunk_chars: int = Field(1200, ge=200, le=8000)
    # 하이브리드 검색: score = (1-w)*코사인 + w*어휘겹침 — 로컬 임베딩의 한국어 약점 보완
    lexical_weight: float = Field(0.35, ge=0.0, le=1.0)
    sources: list[str] = Field(default_factory=lambda: ["data/lore", "rules/ruleset.md"])

    def resolved_sources(self) -> list[Path]:
        out = []
        for s in self.sources:
            p = Path(s)
            out.append(p if p.is_absolute() else PROJECT_ROOT / p)
        return out


class AuthoringConfig(BaseModel):
    lore_dir: str = "data/lore"

    def resolved_lore_dir(self) -> Path:
        p = Path(self.lore_dir)
        return p if p.is_absolute() else PROJECT_ROOT / p


class AuthConfig(BaseModel):
    enabled: bool = True
    invite_code_env: str = "TRPG_INVITE_CODE"   # 가입 초대 코드 (없으면 시작 시 자동 생성)
    session_ttl_hours: int = Field(720, ge=1)   # 로그인 유지 기간 (기본 30일)
    cookie_name: str = "trpg_session"

    @property
    def invite_code(self) -> Optional[str]:
        code = os.environ.get(self.invite_code_env, "").strip()
        return code or None


class NvidiaConfig(BaseModel):
    base_url: str = "https://integrate.api.nvidia.com/v1"
    api_key_env: str = "NVIDIA_API_KEY"
    rpm_limit: int = Field(40, ge=1)
    timeout_s: float = Field(120, gt=0)
    max_retries: int = Field(5, ge=0)
    backoff_base_s: float = Field(1.0, gt=0)
    preferred_models: list[str] = Field(default_factory=list)

    @property
    def api_key(self) -> Optional[str]:
        key = os.environ.get(self.api_key_env, "").strip()
        return key or None


class OllamaConfig(BaseModel):
    base_url: str = "http://localhost:11434"
    timeout_s: float = Field(90, gt=0)
    max_retries: int = Field(2, ge=0)
    backoff_base_s: float = Field(0.5, gt=0)
    preferred_models: list[str] = Field(default_factory=list)
    preferred_embedding_models: list[str] = Field(default_factory=list)


class RoleConfig(BaseModel):
    backend: BackendName
    fallback: Optional[BackendName] = None
    model: Optional[str] = None


class LLMConfig(BaseModel):
    mode: Literal["auto", "mock"] = "auto"
    nvidia: NvidiaConfig = Field(default_factory=NvidiaConfig)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    roles: dict[str, RoleConfig] = Field(default_factory=dict)

    @field_validator("roles")
    @classmethod
    def _required_roles(cls, v: dict[str, RoleConfig]) -> dict[str, RoleConfig]:
        missing = {"narrative", "util"} - set(v)
        if missing:
            raise ValueError(f"llm.roles에 필수 역할이 없음: {sorted(missing)}")
        return v


class AppConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    rules: RulesConfig = Field(default_factory=RulesConfig)
    game: GameConfig = Field(default_factory=GameConfig)
    rag: RagConfig = Field(default_factory=RagConfig)
    authoring: AuthoringConfig = Field(default_factory=AuthoringConfig)
    imagegen: ImagegenConfig = Field(default_factory=ImagegenConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    llm: LLMConfig


def load_config(path: str | Path | None = None) -> AppConfig:
    """config.yaml을 읽어 검증된 AppConfig를 반환. 파일/스키마 오류는 예외로 즉시 노출."""
    load_dotenv()  # .env가 있으면 NVIDIA_API_KEY 등을 환경변수로 올린다 (셸 값이 우선)
    cfg_path = Path(path) if path else PROJECT_ROOT / "config.yaml"
    if not cfg_path.exists():
        raise FileNotFoundError(f"설정 파일이 없음: {cfg_path}")
    with open(cfg_path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    if not isinstance(raw, dict):
        raise ValueError(f"설정 파일 형식이 잘못됨 (매핑이 아님): {cfg_path}")
    cfg = AppConfig.model_validate(raw)
    if not cfg.rules.resolved_path().exists():
        raise FileNotFoundError(f"룰셋 파일이 없음: {cfg.rules.resolved_path()}")
    return cfg
