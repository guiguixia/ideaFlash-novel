from __future__ import annotations

import json


def render_work_role_extraction_prompt(name: str, aliases: list[str], evidence: dict[str, list[dict]] | list[dict]) -> str:
    """作品角色卡异步提取 Prompt；证据必须来自当前作品记忆范围。"""
    grouped = evidence if isinstance(evidence, dict) else {"general": evidence}
    category_labels = {
        "appearance": "外貌证据",
        "personality": "性格证据",
        "background": "背景证据",
        "dialogue": "实际对白证据",
        "general": "通用证据",
    }
    evidence_text = "\n\n".join(
        f"【{category_labels.get(category, category)}】\n{json.dumps(items, ensure_ascii=False)}"
        for category, items in grouped.items()
        if items
    ) or "（未检索到可用原文证据。）"
    return f'''你是小说角色卡提炼助手。只依据下面提供的、按字段召回的原文证据提炼角色「{name}」，不得使用模型已有知识、作品外资料或常识补齐。输出严格 JSON，不要 Markdown：{{"background":"","appearance":"","personality":"","speechStyle":"","dialogueExamples":[],"toConfirm":[]}}。

字段要求：
- background：只写原文直接支持的稳定身份、经历、关系或背景事实。
- appearance：只写原文明示的外貌、衣着、身体特征；没有直接证据就留空。
- personality：只写有重复行为或明确叙述支持的性格倾向；一次玩笑、争吵、孤立行为不能推导稳定人格。
- speechStyle：只根据角色实际对白提炼称呼、句长、语气、措辞和回复节奏。
- dialogueExamples：保留 1—8 条角色的实际原文对白，每条为 {{"text":"","context":"","sequence":0}}；不得改写成总结。context 只保留理解该对白所需的原文上下文。
- toConfirm：证据不足、来源冲突或无法确认的候选信息，写成简短字符串；不要把待确认内容写入其他字段。
别名仅用于检索，不得生成、修改或猜测别名：{json.dumps(aliases, ensure_ascii=False)}
原文证据（按章节范围筛选，可能包含其他人物发言；其他人物不能当成「{name}」的事实或对白。每条证据保留 category、chapter、title、chunk、content、score 等来源信息，仅用于判断证据强弱，不要把来源字段写入人物卡）：
{evidence_text}
每个文本字段不超过 1200 字，dialogueExamples 不超过 8 条。'''
