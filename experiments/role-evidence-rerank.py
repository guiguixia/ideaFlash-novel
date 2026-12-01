#!/usr/bin/env python3
"""实验：角色名附近窗口 + 词库分组 + 已有 RAG 向量的混合排序。"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import urllib.request


APPEARANCE = "容颜 面容 面庞 脸庞 小脸 俏脸 相貌 容貌 眉 眼眸 双眸 目光 眼神 瞳孔 眸子 发丝 长发 黑发 白发 肌肤 皮肤 身材 身躯 身形 纤细 修长 高挑 窈窕 衣裙 长裙 衣袍 袍服 服饰 玉手 皓腕 美眸 冷艳 妖艳 妖娆 美丽 清丽 清冷 秀美 英俊".split()
PERSONALITY = "冷漠 冷淡 温柔 柔和 关切 体贴 担忧 警惕 戒备 骄傲 高傲 霸道 倔强 固执 嘴硬 俏皮 活泼 沉默 安静 淡然 平静 认真 严肃 无奈 愤怒 悲伤 忧虑 惊讶 害羞 心虚 得意 坚定 果断 温和 疏远 亲近 信任 拒绝 答应 追问 解释 安慰 劝说 承诺 威胁 讥讽 嘲笑 保护 回避 否认 点头 摇头 叹息".split()


def cosine(left, right):
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    norm_left = math.sqrt(sum(a * a for a in left))
    norm_right = math.sqrt(sum(b * b for b in right))
    return dot / (norm_left * norm_right) if norm_left and norm_right else 0.0


def embedding(config, text):
    url = config["embedding_base_url"].rstrip("/") + "/embeddings"
    request = urllib.request.Request(
        url,
        data=json.dumps({"model": config["embedding_model"], "input": [text]}).encode(),
        headers={"Authorization": f"Bearer {config['embedding_api_key']}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)["data"][0]["embedding"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--work-id", required=True)
    parser.add_argument("--role", required=True)
    parser.add_argument("--aliases", default="")
    parser.add_argument("--limit", type=int, default=12)
    args = parser.parse_args()
    names = [args.role, *(x.strip() for x in args.aliases.replace("，", ",").split(","))]
    names = [x for x in dict.fromkeys(x for x in names if x)]
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    config = conn.execute("select embedding_base_url, embedding_model, embedding_api_key from llm_configs limit 1").fetchone()
    query_vector = embedding(config, f"角色：{args.role}；别名：{'、'.join(names[1:])}。寻找该角色的外貌、稳定行为性格、身份经历关系和实际对白证据。")
    rows = conn.execute("select source_segment_order, source_title, chunk_order, content, embedding from rag_source_chunks where work_id=?", (args.work_id,)).fetchall()
    results = []
    for row in rows:
        text = row["content"]
        windows = []
        for name in names:
            start = 0
            while True:
                index = text.find(name, start)
                if index < 0:
                    break
                windows.append(text[max(0, index - 280): index + 280])
                start = index + len(name)
        if not windows:
            continue
        window = max(windows, key=len)
        appearance = list(dict.fromkeys(word for word in APPEARANCE if word in window))
        personality = list(dict.fromkeys(word for word in PERSONALITY if word in window))
        if len(appearance) + len(personality) < 2:
            continue
        vector = json.loads(row["embedding"] or "[]")
        semantic = cosine(query_vector, vector)
        score = semantic * 5 + len(appearance) * 0.5 + len(personality) * 0.5
        if appearance and personality:
            score += 2
        results.append({"score": round(score, 4), "semantic": round(semantic, 4), "chapter": row["source_segment_order"], "title": row["source_title"], "chunk": row["chunk_order"], "appearance": appearance, "personality": personality, "content": window})
    results.sort(key=lambda item: (-item["score"], item["chapter"], item["chunk"]))
    print(json.dumps({"candidateChunks": len(rows), "matchedChunks": len(results), "results": results[: args.limit]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
