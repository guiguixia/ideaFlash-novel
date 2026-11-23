from __future__ import annotations
import json


def render_role_material_recognition_prompt():
    return '''请完整抽取这张聊天截图中所有可见的文字消息，按视觉自上而下顺序返回严格 JSON：{"timeMarkers":[{"afterMessage":0,"time":"日期或时间分隔文字"}],"messages":[{"speaker":"发送者显示名，无法确认则空字符串","text":"气泡内可见文字原文"}]}. timeMarkers 中的 afterMessage 是该时间分隔线前面已有的消息条数（截图顶部的时间为 0）；日期/时间分隔行只能放进 timeMarkers，绝不能写到 message。规则：排除群名、顶部图标、未读提示、图片/文件/表情等非文字消息；只转录可见气泡内文字，不补写、不总结；无法辨认的文字不要编造。'''


def render_role_material_draft_prompt(name:str,aliases:list[str],evidence:list[dict]):
    return f'''你是私人角色卡提炼助手。只依据用户确认的素材生成「{name}」的可编辑草稿，不得补写任何素材外的身份、关系、经历或共同记忆；一次玩笑、争吵或孤立发言不能推导稳定人格。输出严格 JSON：{{"identity":"","background":"","appearance":"","personality":"","speechStyle":"","dialogueExamples":[{{"text":"","context":""}}],"toConfirm":[]}}。其中 background/identity 仅写直接支持的事实；speechStyle 只提炼用词、句长、称呼、语气和节奏；dialogueExamples 保留必要上下文；不确定或冲突写入 toConfirm。\n别名：{json.dumps(aliases,ensure_ascii=False)}\n确认素材：{json.dumps(evidence,ensure_ascii=False)}'''


def render_role_material_refresh_prompt(name:str,aliases:list[str],current:dict,batch:list[dict]):
    return f'''你是私人角色卡的滚动提炼助手。请只依据本批聊天素材和已有提炼结果，持续完善角色「{name}」的信息；不得用模型常识补齐、不得把玩笑或一次争吵推断为稳定人格、不得把他人发言当作该角色事实。输出严格 JSON：{{"identity":"","background":"","personality":"","speechStyle":"","longTermMemory":"","dialogueExamples":[{{"text":"","context":""}}]}}。

字段要求：identity/background 只能保留素材直接支持的事实；personality 只描述反复出现、证据充分的行为倾向；speechStyle 提炼称呼、句长、语气词、标点与回复节奏；longTermMemory 只记录角色明确提及或确认的长期经历、关系、偏好与边界，不记录一次性闲聊；dialogueExamples 只保留少量有代表性的原话和必要上下文。已有内容与本批冲突时，保守保留冲突，不要擅自裁定。

别名：{json.dumps(aliases,ensure_ascii=False)}
已有提炼：{json.dumps(current,ensure_ascii=False)}
本批素材（target 表示角色本人发言；context 仅供理解上下文）：{json.dumps(batch,ensure_ascii=False)}'''
