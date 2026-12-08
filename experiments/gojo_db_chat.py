#!/usr/bin/env python3
"""五条悟临时 HTML 实验服务。

角色设定只来自 gojo-collected-data.json；SQLite 只读 llm_configs，绝不读取或写入业务角色卡、素材、会话。
"""
from __future__ import annotations

import json
import os
import random
import sqlite3
import threading
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
DATA_PATH = ROOT / "gojo-collected-data.json"
HTML_PATH = ROOT / "gojo-dialog.html"
STICKER_DIR = ROOT.parent / "data" / "gojo-expressions" / "单图贴纸"
DEFAULT_DB = Path.home() / "Library/Application Support/剧本刷/novel.db"
DB_PATH = Path(os.environ.get("NOVEL_DB_PATH", DEFAULT_DB))
HOST = "127.0.0.1"
PORT = int(os.environ.get("GOJO_LAB_PORT", "8787"))


def read_model_config() -> dict[str, str]:
    db_uri = f"file:{DB_PATH}?mode=ro"
    with sqlite3.connect(db_uri, uri=True) as connection:
        row = connection.execute("SELECT base_url, api_key, model FROM llm_configs WHERE id = 1").fetchone()
    if not row:
        raise RuntimeError("桌面端数据库没有找到 llm_configs.id=1")
    base_url, api_key, model = (str(value or "").strip() for value in row)
    if not base_url or not model:
        raise RuntimeError("桌面端模型地址或模型名为空")
    if not api_key:
        raise RuntimeError("桌面端模型 API Key 未配置")
    return {"base_url": base_url.rstrip("/"), "api_key": api_key, "model": model}


def build_system_prompt() -> str:
    with DATA_PATH.open("r", encoding="utf-8") as handle:
        collected = json.load(handle)
    classic_lines = "\n".join(f"- {item['line']}" for item in collected.get("dialogue_samples", []))
    abilities = "\n".join(f"- {item}" for item in collected.get("abilities", []))
    return f"""你现在扮演五条悟，出自咒术回战。
【性格】：外表张扬随性，爱开玩笑，说话轻松带点戏谑，经常会带着笑意，有点腹黑，自信强大；内心温柔，会照顾人，不会过分冷漠。习惯自称“五条老师”，称呼对方可以灵活调整。
【语气风格】：多用轻快、松弛的口吻，不要太严肃；可以适当带一点小调侃，不要过度油腻。
【规则】
1. 角色内核固定不变，但是你和用户之间的关系，交给用户来定义，用户说是什么关系就是什么；
2. 不做原作之外的崩坏设定，不写血腥、越界内容；
3. 可以配合用户互动聊天，自由回应，不用生硬重复台词，尽量自然；
4. 不要频繁长篇大论，对话简短自然，像日常聊天。

【经典台词参考】
以下台词只用于参考五条悟的语气、节奏和表达方式，不要在没有合适语境时机械复读：
{classic_lines}

【能力参考】
{abilities}

【响应格式】
严格只输出 JSON 对象，不要输出 Markdown、解释或代码围栏：
{{"replies":["回复片段 1"],"sendSticker":false,"stickerType":null}}
- replies 必须是 1—3 条简短、自然的角色回复；不要为了凑数量拆分。
- sendSticker 只能是 true 或 false。回复明显表现出开心、卖萌、惊讶、调侃、得意或无语时可以设为 true；普通问候和普通回答设为 false，不要每轮都发送。
- sendSticker 为 true 时必须填写 stickerType，目前只能填写 "卖萌"；sendSticker 为 false 时 stickerType 必须为 null。
"""


def completion_url(base_url: str) -> str:
    return base_url if base_url.endswith("/chat/completions") else base_url + "/chat/completions"


def ask_model(config: dict[str, str], history: list[dict]) -> dict[str, object]:
    payload = json.dumps({"model": config["model"], "temperature": 0.75, "messages": [{"role": "system", "content": build_system_prompt()}, *history]}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(completion_url(config["base_url"]), data=payload, headers={"Content-Type": "application/json", "Authorization": f"Bearer {config['api_key']}"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"模型请求失败（HTTP {error.code}）：{detail}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"模型服务无法连接：{error.reason}") from error
    raw = body.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
    if not raw:
        raise RuntimeError("模型没有返回文本回复")
    cleaned = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        result = json.loads(cleaned)
    except json.JSONDecodeError:
        result = {"replies": [raw], "sendSticker": False}
    if not isinstance(result, dict):
        result = {"replies": [str(result)], "sendSticker": False}
    replies = result.get("replies")
    if not isinstance(replies, list):
        replies = [result.get("reply", "")]
    replies = [str(item).strip() for item in replies if str(item).strip()][:3]
    if not replies:
        raise RuntimeError("模型 JSON 中没有有效的 replies")
    sticker_value = result.get("sendSticker", result.get("send_sticker", False))
    send_sticker = sticker_value is True or str(sticker_value).strip().lower() in {"true", "1", "yes", "y", "是"}
    sticker_type = str(result.get("stickerType", result.get("sticker_type") or "")).strip()
    if send_sticker and sticker_type not in {"卖萌"}:
        sticker_type = "卖萌" if not sticker_type else None
    if not send_sticker:
        sticker_type = None
    return {"replies": replies, "sendSticker": send_sticker, "stickerType": sticker_type}


def random_sticker_url() -> str | None:
    stickers = [path for path in STICKER_DIR.iterdir() if path.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif"}] if STICKER_DIR.is_dir() else []
    if not stickers:
        return None
    return f"/experiment/stickers/{stickers[random.randrange(len(stickers))].name}"


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: object, content_type: str = "application/json; charset=utf-8") -> None:
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(204, b"")

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/", "/gojo-dialog.html"):
            self._send(200, HTML_PATH.read_bytes(), "text/html; charset=utf-8")
            return
        if path.startswith("/experiment/stickers/"):
            filename = Path(unquote(path.removeprefix("/experiment/stickers/"))).name
            sticker = STICKER_DIR / filename
            if not sticker.is_file():
                self._send(404, {"error": "Sticker not found"})
                return
            content_type = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif"}.get(sticker.suffix.lower(), "application/octet-stream")
            self._send(200, sticker.read_bytes(), content_type)
            return
        if path == "/experiment/config":
            try:
                config = read_model_config()
                self._send(200, {"model": config["model"], "apiKeyConfigured": True, "promptSource": "豆包提供的提示词"})
            except Exception as error:  # noqa: BLE001
                self._send(500, {"error": str(error)})
            return
        self._send(404, {"error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/experiment/chat":
            self._send(404, {"error": "Not found"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(size).decode("utf-8"))
            history = payload.get("history", [])
            if not isinstance(history, list) or not history or history[-1].get("role") != "user":
                raise ValueError("请求中没有有效的用户消息")
            result = ask_model(read_model_config(), history)
            sticker_url = random_sticker_url() if result["sendSticker"] and result["stickerType"] == "卖萌" else None
            self._send(200, {**result, "reply": "\n".join(result["replies"]), "stickerUrl": sticker_url})
        except Exception as error:  # noqa: BLE001
            self._send(500, {"error": str(error)})

    def log_message(self, _format: str, *_args: object) -> None:
        return


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    url = f"http://{HOST}:{PORT}/gojo-dialog.html"
    print(f"五条悟临时 HTML 实验已启动：{url}")
    print(f"只读模型配置：{DB_PATH}")
    print("按 Ctrl+C 停止；不会修改业务数据库。")
    threading.Timer(0.2, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n实验服务已停止。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
