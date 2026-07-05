"""이미지 파이프라인 검증 — 트리거 규칙, 프롬프트 추출, ComfyUI mock 생성/폴백."""

import httpx
import pytest

from app.config import ImagegenConfig
from app.db.repo import Repos
from app.imagegen.comfy import ComfyClient, sdxl_workflow
from app.imagegen.service import ImageService


@pytest.fixture
def repos_with_session(repos, rules):
    from tests.conftest import make_character
    from app.engine.turn_loop import new_room_state
    ch = make_character(repos, rules)
    sid = repos.sessions.create(ch["campaign_id"], ch["id"], "t", new_room_state(rules))
    return repos, sid


def test_sdxl_workflow_shape():
    wf = sdxl_workflow("a knight", "blurry", "sd_xl_base_1.0.safetensors", 1024, 1024, 20, 7.0, 42)
    assert wf["4"]["inputs"]["ckpt_name"] == "sd_xl_base_1.0.safetensors"
    assert wf["6"]["inputs"]["text"] == "a knight"
    assert wf["3"]["inputs"]["seed"] == 42
    assert wf["9"]["class_type"] == "SaveImage"


async def test_trigger_rules(repos_with_session, mock_router):
    repos, sid = repos_with_session
    cfg = ImagegenConfig(enabled=True, every_n_turns=6, min_gap_turns=3)
    svc = ImageService(repos, mock_router, cfg)
    # 턴1 = scene
    assert svc._decide_trigger(sid, 1, {"type": "skill_check"}) == "scene"
    # 처치 요약 = kill
    assert svc._decide_trigger(sid, 2, {"type": "attack", "summary": "고블린 처치, XP +50"}) == "kill"
    # blocked = 없음
    assert svc._decide_trigger(sid, 3, {"type": "blocked"}) is None


async def test_prompt_extraction_with_mock(repos_with_session, mock_router):
    repos, sid = repos_with_session
    cfg = ImagegenConfig(enabled=True)
    svc = ImageService(repos, mock_router, cfg)
    prompt = await svc._extract_prompt("카이가 고블린을 베었다.", "combat")
    assert prompt and "goblin" in prompt.lower()
    assert cfg.style_suffix in prompt  # 스타일 접미사 부착


async def test_pipeline_unavailable_when_comfy_down(repos_with_session, mock_router):
    """ComfyUI가 없으면 프롬프트만 저장하고 status=unavailable."""
    repos, sid = repos_with_session

    def down_handler(request):
        raise httpx.ConnectError("no comfy")

    cfg = ImagegenConfig(enabled=True)
    svc = ImageService(repos, mock_router, cfg,
                       comfy=ComfyClient("http://fake:8188", transport=httpx.MockTransport(down_handler)))
    broadcasts = []
    svc.set_broadcast(lambda sid_, msg: broadcasts.append(msg) or _noop())
    await svc.on_narration(sid, 1, "폐허에 고블린이 나타난다", mechanics={"type": "skill_check"})
    await svc.wait_idle()
    img = repos.images.recent(sid, 1)[-1]
    assert img["status"] == "unavailable"
    assert img["prompt"], "프롬프트는 저장돼야 나중에 재사용 가능"


async def test_pipeline_generates_with_mock_comfy(repos_with_session, mock_router, tmp_path):
    """ComfyUI mock: prompt→history→view 왕복으로 PNG 저장까지."""
    repos, sid = repos_with_session
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"fakeimage"

    def comfy_handler(request: httpx.Request):
        path = request.url.path
        if path == "/system_stats":
            return httpx.Response(200, json={"system": {}})
        if path == "/prompt":
            return httpx.Response(200, json={"prompt_id": "abc"})
        if path == "/history/abc":
            return httpx.Response(200, json={"abc": {
                "status": {"status_str": "success"},
                "outputs": {"9": {"images": [{"filename": "trpg_0001.png", "subfolder": "", "type": "output"}]}},
            }})
        if path == "/view":
            return httpx.Response(200, content=png_bytes)
        return httpx.Response(404)

    cfg = ImagegenConfig(enabled=True, output_dir=str(tmp_path / "img"))
    svc = ImageService(repos, mock_router, cfg,
                       comfy=ComfyClient("http://fake:8188", transport=httpx.MockTransport(comfy_handler)))
    statuses = []
    svc.set_broadcast(lambda sid_, msg: statuses.append(msg["image"]["status"]) or _noop())
    await svc.on_narration(sid, 1, "폐허에 고블린이 나타난다", mechanics={"type": "skill_check"})
    await svc.wait_idle()
    img = repos.images.recent(sid, 1)[-1]
    assert img["status"] == "done"
    assert (tmp_path / "img" / img["path"]).read_bytes() == png_bytes
    assert "generating" in statuses and "done" in statuses


async def test_disabled_does_nothing(repos_with_session, mock_router):
    repos, sid = repos_with_session
    svc = ImageService(repos, mock_router, ImagegenConfig(enabled=False))
    await svc.on_narration(sid, 1, "무언가 나타난다", mechanics={"type": "skill_check"})
    await svc.wait_idle()
    assert repos.images.recent(sid, 5) == []


async def _noop():
    return None
