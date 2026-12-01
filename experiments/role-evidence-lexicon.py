#!/usr/bin/env python3
"""实验：用通用小说词库辅助角色原文证据检索。

只读桌面端 SQLite，不修改业务数据库，也不调用模型。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


APPEARANCE = {
    "外观": "容颜 面容 面庞 脸庞 小脸 俏脸 相貌 容貌 眉 眼眸 双眸 目光 眼神 瞳孔 眸子 鼻 唇 嘴角 发丝 长发 黑发 白发 肌肤 皮肤 身材 身躯 身形 体态 纤细 修长 高挑 窈窕 玲珑 衣裙 长裙 衣袍 袍服 服饰 玉手 皓腕 玉臂 美眸 冷艳 妖艳 妖娆 美丽 清丽 清冷 秀美 英俊 温婉".split(),
    "动作外观": "抬头 低头 凝望 侧目 斜靠 轻抚 握拳 拍了拍 转身 走来 站立 蹙眉 微笑 轻笑 苦笑 冷笑 嫣然一笑".split(),
}

PERSONALITY = {
    "情绪态度": "冷漠 冷淡 温柔 柔和 关切 体贴 担忧 紧张 警惕 戒备 骄傲 高傲 霸道 倔强 固执 嘴硬 俏皮 活泼 沉默 安静 淡然 平静 认真 严肃 无奈 愤怒 悲伤 忧虑 惊讶 害羞 心虚 得意 虚弱 坚定 果断 温和 疏远 亲近 信任".split(),
    "表达行为": "拒绝 答应 追问 反问 解释 安慰 劝说 承诺 威胁 讥讽 嘲笑 质问 保护 担心 帮助 让步 坚持 退让 回避 否认 认可 点头 摇头 叹息 沉默不语 不作回答 淡淡道 轻声道 冷声道 柔声道".split(),
}


def flatten(mapping: dict[str, list[str]]) -> list[str]:
    return list(dict.fromkeys(word for words in mapping.values() for word in words))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--role", default="美杜莎")
    parser.add_argument("--aliases", default="彩鳞")
    parser.add_argument("--work-id", default="")
    parser.add_argument("--limit", type=int, default=30)
    args = parser.parse_args()

    names = [args.role.strip(), *(x.strip() for x in args.aliases.replace("，", ",").split(","))]
    names = [x for x in dict.fromkeys(names) if x]
    appearance = flatten(APPEARANCE)
    personality = flatten(PERSONALITY)

    connection = sqlite3.connect(args.db)
    connection.row_factory = sqlite3.Row
    where = ["(" + " OR ".join("content LIKE ?" for _ in names) + ")"]
    params: list[str] = [f"%{name}%" for name in names]
    if args.work_id:
        where.append("work_id = ?")
        params.append(args.work_id)
    rows = connection.execute(
        "SELECT work_id, source_segment_order, source_title, chunk_order, content "
        "FROM rag_source_chunks WHERE " + " AND ".join(where),
        params,
    ).fetchall()

    results = []
    for row in rows:
        text = row["content"]
        appearance_hits = [word for word in appearance if word in text]
        personality_hits = [word for word in personality if word in text]
        role_hits = [name for name in names if name in text]
        if not appearance_hits and not personality_hits:
            continue
        results.append(
            {
                "workId": row["work_id"],
                "chapter": row["source_segment_order"],
                "title": row["source_title"],
                "chunk": row["chunk_order"],
                "score": len(appearance_hits) + len(personality_hits) + len(role_hits) * 2,
                "roleHits": role_hits,
                "appearance": appearance_hits,
                "personality": personality_hits,
                "content": text,
            }
        )
    results.sort(key=lambda item: (-item["score"], item["chapter"], item["chunk"]))
    print(json.dumps({
        "role": args.role,
        "aliases": names[1:],
        "candidateChunks": len(rows),
        "matchedChunks": len(results),
        "results": results[: args.limit],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
