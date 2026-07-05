import pytest
import yaml

from app.config import load_config
from tests.conftest import PROJECT


def test_load_real_config():
    cfg = load_config(PROJECT / "config.yaml")
    assert cfg.llm.nvidia.base_url.startswith("https://integrate.api.nvidia.com")
    assert "narrative" in cfg.llm.roles and "util" in cfg.llm.roles
    assert cfg.llm.nvidia.rpm_limit == 40
    assert cfg.rules.resolved_path().exists()


def test_missing_file():
    with pytest.raises(FileNotFoundError):
        load_config(PROJECT / "no_such_config.yaml")


def test_invalid_config_rejected(tmp_path):
    # 필수 역할(narrative/util) 누락 → 검증 실패
    bad = {"llm": {"mode": "mock", "roles": {"narrative": {"backend": "mock"}}}}
    p = tmp_path / "bad.yaml"
    p.write_text(yaml.safe_dump(bad), encoding="utf-8")
    with pytest.raises(Exception):
        load_config(p)


def test_invalid_port_rejected(tmp_path):
    raw = yaml.safe_load((PROJECT / "config.yaml").read_text(encoding="utf-8"))
    raw["server"]["port"] = 99999
    p = tmp_path / "bad_port.yaml"
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(Exception):
        load_config(p)


def test_api_key_not_hardcoded():
    # 키는 환경변수 참조만 있어야 한다
    text = (PROJECT / "config.yaml").read_text(encoding="utf-8")
    assert "nvapi-" not in text
    cfg = load_config(PROJECT / "config.yaml")
    assert cfg.llm.nvidia.api_key_env == "NVIDIA_API_KEY"
