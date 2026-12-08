import os
from datetime import datetime
from unittest.mock import AsyncMock, patch

os.environ["NOVEL_DATABASE_URL"] = "sqlite:////tmp/ideaFlash-story-test.db"

from fastapi.testclient import TestClient

from main import PROACTIVE_MINUTES, QWEN3_VL_BASE_URL, QWEN3_VL_MODEL, _material_sticker, _proactive_schedule, app, recognition_times
from wechat_channel import WeChatChannel
from prompts.role_chat import dialogue_reference_lines, player_dialogue_reference_lines, render_role_proactive_decision_prompt
from prompts.role_material import render_role_material_recognition_prompt


def test_recognition_prompt_keeps_stickers_and_only_transcribed_audio():
    prompt = render_role_material_recognition_prompt()
    assert "[发送表情包]" in prompt
    assert "未显示转写文字的语音消息跳过" in prompt
    assert "图片、文件、引用卡片和系统提示" in prompt


def test_role_material_library_is_singleton_and_not_a_normal_work():
    client = TestClient(app)
    first = client.get("/api/role-material-library")
    second = client.get("/api/role-material-library")
    assert first.status_code == second.status_code == 200
    assert first.json()["data"]["work"]["id"] == second.json()["data"]["work"]["id"]
    works = client.get("/api/works").json()["list"]
    assert all(work["workType"] != "role_material_library" for work in works)


def test_material_sticker_requires_supported_type_and_uses_current_moe_category():
    sticker_type, sticker_url = _material_sticker("卖萌")
    assert sticker_type == "卖萌"
    assert sticker_url and sticker_url.startswith("/uploads/gojo-stickers/")
    assert sticker_url.endswith((".png", ".gif"))
    assert _material_sticker("未知类型") == (None, None)


def test_wechat_channel_sends_gif_as_separate_image_message(tmp_path):
    channel = WeChatChannel(tmp_path, AsyncMock())
    bot = AsyncMock()
    channel.runtime.bot = bot
    gif = b"GIF89a-test"
    gif_path = tmp_path / "gojo.gif"
    gif_path.write_bytes(gif)

    import asyncio
    asyncio.run(channel.send_reply("user-1", {"text": "给你。", "imagePath": str(gif_path)}))
    bot.send.assert_awaited_once_with("user-1", "给你。")
    bot.send_media.assert_awaited_once_with("user-1", {"image": gif})


def test_wechat_channel_sends_reply_parts_as_separate_messages(tmp_path):
    channel = WeChatChannel(tmp_path, AsyncMock())
    bot = AsyncMock()
    channel.runtime.bot = bot

    import asyncio
    asyncio.run(channel.send_reply("user-1", {"texts": ["第一句", "第二句"]}))
    assert [call.args for call in bot.send.await_args_list] == [("user-1", "第一句"), ("user-1", "第二句")]



def test_gojo_preset_is_first_and_immutable():
    client = TestClient(app)
    library = client.get("/api/role-material-library").json()["data"]
    assert library["roles"][0]["name"] == "五条悟"
    role = library["roles"][0]
    assert role["isPreset"] is True
    role_path = f"/api/works/{library['work']['id']}/roles/{role['id']}"
    payload = {"name": "改名", "aliases": [], "identity": "", "personality": "", "speech_style": "", "appearance": "", "background": "", "memory_chapter": 0, "dialogue_examples": []}
    assert client.patch(role_path, json=payload).status_code == 403
    assert client.delete(role_path).status_code == 403
    assert client.patch(f"/api/role-material-roles/{role['id']}/sets", json={"set_ids": []}).status_code == 403


def test_role_sticker_categories_support_multiple_uploads_and_single_delete():
    client = TestClient(app)
    role = client.get("/api/role-material-library").json()["data"]["roles"][0]
    endpoint = f"/api/role-material-roles/{role['id']}/stickers"
    first = client.post(endpoint, data={"category": "卖萌"}, files={"file": ("one.png", b"one", "image/png")})
    second = client.post(endpoint, data={"category": "卖萌"}, files={"file": ("two.png", b"two", "image/png")})
    assert first.status_code == second.status_code == 200
    first_id = first.json()["data"]["id"]
    second_id = second.json()["data"]["id"]
    listed = client.get(endpoint).json()["data"]["categories"]
    images = next(item["images"] for item in listed if item["id"] == "卖萌")
    assert {item["id"] for item in images} >= {first_id, second_id}
    deleted = client.delete(f"{endpoint}/{first_id}")
    assert deleted.status_code == 200
    remaining = client.get(endpoint).json()["data"]["categories"]
    assert all(image["id"] != first_id for category in remaining for image in category["images"])
    client.delete(f"{endpoint}/{second_id}")


def test_time_markers_are_assigned_locally_to_following_messages():
    messages = [{"text": "一"}, {"text": "二"}, {"text": "三"}, {"text": "四"}]
    markers = [{"afterMessage": 0, "time": "11月8日 18:35"}, {"afterMessage": 2, "time": "11月13日 10:30"}]
    assert recognition_times(messages, markers) == ["11月8日 18:35", "11月8日 18:35", "11月13日 10:30", "11月13日 10:30"]


def test_vision_provider_is_fixed_when_saving_settings():
    client = TestClient(app)
    response = client.patch(
        "/api/settings/llm",
        json={
            "base_url": "https://example.test/v1",
            "model": "example-model",
            "vision_base_url": "https://should-not-be-used.test/v1",
            "vision_model": "should-not-be-used",
            "vision_api_key": "test-key",
        },
    )
    assert response.status_code == 200
    config = client.get("/api/settings/llm").json()["data"]
    assert config["visionBaseUrl"] == QWEN3_VL_BASE_URL
    assert config["visionModel"] == QWEN3_VL_MODEL


def test_role_proactive_prompt_is_decision_only_and_interval_is_bounded():
    prompt = render_role_proactive_decision_prompt(role_name="林晚", profile_json="{}", player_setting="故人", recent_messages="用户：在吗", current_time="2026-11-24 11:40", count_today=0)
    assert '"should_send"' in prompt
    assert "15 到 30" in prompt
    delay = (_proactive_schedule(datetime.now()) - datetime.now()).total_seconds() / 60
    assert PROACTIVE_MINUTES[0] - 1 <= delay <= PROACTIVE_MINUTES[1] + 1


def test_role_chat_dialogue_reference_keeps_person_context():
    rendered = dialogue_reference_lines('[{"text":"我记得","context":"本人：你还记得吗？"}]')
    assert "本人：你还记得吗？" in rendered
    assert "角色：" in rendered
    assert "我记得" in rendered


def test_role_chat_player_reference_distinguishes_aliases_and_both_speakers():
    rendered = player_dialogue_reference_lines('[{"selfSpeaker":"屿哥","selfText":"你还记得吗？","roleSpeaker":"林晚","roleText":"我记得"}]')
    assert "本人（屿哥）：你还记得吗？" in rendered
    assert "林晚：我记得" in rendered


def test_role_chat_player_reference_keeps_material_message_order():
    rendered = player_dialogue_reference_lines('[{"orderedMessages":[{"speaker":"角色","displayName":"林晚","text":"你到公司了吗？"},{"speaker":"本人","displayName":"周屿","text":"刚到楼下，你呢？"}]}]')
    assert rendered.index("林晚：你到公司了吗？") < rendered.index("本人（周屿）：刚到楼下，你呢？")


def test_material_image_recognition_keeps_other_messages_and_links_are_independent():
    client = TestClient(app)
    material_set = client.post("/api/role-material-sets", json={"name": "群聊截图"}).json()["data"]
    recognized = {
        "timeMarkers": [{"afterMessage": 0, "time": "11月13日 10:30"}],
        "messages": [
            {"speaker": "王学彤", "side": "left", "type": "text", "text": "我们旧的测试 ecs 我释放了吧", "uncertain": False},
            {"speaker": "王学彤", "side": "left", "type": "text", "text": "这个降为2核4G", "uncertain": False},
            {"speaker": "董家成", "side": "left", "type": "quote", "text": "【群收款，你需支付】", "uncertain": False},
        ],
    }
    with patch("main.recognize_role_material_image", new=AsyncMock(return_value=recognized)):
        response = client.post(
            f"/api/role-material-sets/{material_set['id']}/images",
            files={"file": ("chat.png", b"not-a-real-png", "image/png")},
        )
    assert response.status_code == 200
    material = response.json()["data"]
    assert material["images"][0]["recognitionStatus"] == "succeeded"
    assert "imageUrl" not in material["images"][0]
    excerpts = material["excerpts"]
    assert len(excerpts) == 3
    assert excerpts[1]["occurredAt"] == "11月13日 10:30"
    assert excerpts[2]["messageType"] == "text"

    work_id = client.get("/api/role-material-library").json()["data"]["work"]["id"]
    first_role = client.post("/api/role-material-roles", json={"name": "王学彤", "excerpt_ids": [excerpts[0]["id"]]}).json()["data"]
    second_role = client.post("/api/role-material-roles", json={"name": "董家成", "excerpt_ids": [excerpts[0]["id"]]}).json()["data"]
    first_link = client.post(f"/api/role-material-roles/{first_role['id']}/links", json={"excerpt_id": excerpts[0]["id"], "usages": ["speech_style"], "confirmed": True, "note": ""})
    second_link = client.post(f"/api/role-material-roles/{second_role['id']}/links", json={"excerpt_id": excerpts[0]["id"], "usages": ["background"], "confirmed": True, "note": ""})
    assert first_link.status_code == second_link.status_code == 200
    assert client.get(f"/api/role-material-roles/{first_role['id']}/links").json()["data"][0]["usages"] == ["speech_style"]
    assert client.get(f"/api/role-material-roles/{second_role['id']}/links").json()["data"][0]["usages"] == ["background"]

    changed = client.patch(f"/api/role-material-excerpts/{excerpts[0]['id']}", json={"text": "手工修正后的内容", "observed_speaker_name": "王学彤", "side": "left", "occurred_at": "11月13日 10:30", "message_type": "text", "uncertain": False, "confirmed": True})
    assert changed.status_code == 200
    dirty_roles = client.get(f"/api/works/{work_id}/roles").json()["data"]
    assert all(role["materialDirty"] for role in dirty_roles if role["id"] in {first_role["id"], second_role["id"]})

    deleted = client.delete(f"/api/role-material-sets/{material_set['id']}")
    assert deleted.status_code == 200
    roles = client.get(f"/api/works/{work_id}/roles").json()["data"]
    persisted = next(role for role in roles if role["id"] == first_role["id"])
    assert persisted["sourceKind"] == "material"
    assert persisted["materialDirty"] is True


def test_material_role_chat_skips_rag_and_returns_a_blocking_reply():
    client = TestClient(app)
    work = client.get("/api/role-material-library").json()["data"]["work"]
    material_set = client.post("/api/role-material-sets", json={"name": "试聊素材"}).json()["data"]
    with patch("main.recognize_role_material_image", new=AsyncMock(return_value={"messages": [{"speaker": "五条悟", "side": "left", "type": "text", "text": "你好"}]})):
        material = client.post(f"/api/role-material-sets/{material_set['id']}/images", files={"file": ("chat.png", b"not-a-real-png", "image/png")}).json()["data"]
    role = client.post("/api/role-material-roles", json={"name": "五条悟", "excerpt_ids": [material["excerpts"][0]["id"]]}).json()["data"]
    assert client.post(f"/api/works/{work['id']}/roles/{role['id']}/chat", json={"user_setting": "陌生人"}).status_code == 200

    async def reply(*_args, **_kwargs):
        return ["这是一条素材角色回复。"], "test-model", "卖萌"

    with patch("main.work_role_material_chat_reply", new=reply):
        response = client.post(f"/api/works/{work['id']}/roles/{role['id']}/chat/turn", json={"message": "你好"})
    assert response.status_code == 200
    assert "这是一条素材角色回复。" in response.text
    history = client.get(f"/api/works/{work['id']}/roles/{role['id']}/chat").json()["data"]["history"]
    assistant = history[-1]
    assert assistant["sendSticker"] is True
    assert assistant["stickerType"] == "卖萌"
    assert assistant["stickerUrl"].startswith("/uploads/gojo-stickers/")
    assert assistant["stickerUrl"].endswith((".png", ".gif"))
    assert client.delete(f"/api/works/{work['id']}/roles/{role['id']}").status_code == 200
    assert client.get(f"/api/works/{work['id']}/roles/{role['id']}/chat").status_code == 404
