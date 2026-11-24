from __future__ import annotations
import json


def render_role_material_recognition_prompt():
    return '''请完整抽取这张聊天截图中可见的聊天消息，按视觉自上而下顺序返回严格 JSON：{"timeMarkers":[{"afterMessage":0,"time":"日期或时间分隔文字"}],"messages":[{"speaker":"发送者显示名，无法确认则空字符串","text":"消息文字；纯表情包填写[发送表情包]"}]}. timeMarkers 中的 afterMessage 是该时间分隔线前面已有的消息条数（截图顶部的时间为 0）；日期/时间分隔行只能放进 timeMarkers，绝不能写到 message。
规则：排除群名、顶部图标、未读提示、图片、文件、引用卡片和系统提示；纯表情包不再跳过，记录为一条消息，text 固定填写“[发送表情包]”，不要描述表情包画面或猜测含义；语音消息只有在气泡中已经显示可见转写文字时才记录，并且只记录转写文字，未显示转写文字的语音消息跳过；普通文字只转录可见原文，不补写、不总结；无法辨认的文字不要编造。'''


def render_role_material_draft_prompt(name:str,aliases:list[str],evidence:list[dict]):
    return f'''你是私人角色卡提炼助手。只依据用户确认的素材生成「{name}」的可编辑草稿，不得补写任何素材外的关系、经历或共同记忆；一次玩笑、争吵或孤立发言不能推导稳定人格。输出严格 JSON：{{"background":"","appearance":"","personality":"","speechStyle":"","dialogueExamples":[{{"text":"","context":""}}],"toConfirm":[]}}。别名只是用户输入，不要从素材生成或修改。background 仅写素材直接支持的背景事实；speechStyle 只提炼用词、句长、称呼、语气和节奏；dialogueExamples 保留必要上下文；不确定或冲突写入 toConfirm。\n用户设置的别名：{json.dumps(aliases,ensure_ascii=False)}\n确认素材：{json.dumps(evidence,ensure_ascii=False)}'''


def render_role_material_refresh_prompt(name:str,aliases:list[str],current:dict,batch:list[dict]):
    return f'''你是私人角色卡的滚动提炼助手。请只依据本批聊天素材和已有提炼结果，持续完善角色「{name}」的信息；不得用模型常识补齐、不得把玩笑或一次争吵推断为稳定人格、不得把他人发言当作该角色事实。输出严格 JSON：{{"background":"","personality":"","speechStyle":"","longTermMemory":"","dialogueExamples":[{{"text":"","context":""}}]}}。

字段要求：别名仅供识别匹配，模型不得生成或修改别名。background 只能保留素材直接支持的事实；personality 只描述反复出现、证据充分的行为倾向；speechStyle 提炼称呼、句长、语气词、标点与回复节奏；longTermMemory 只记录角色明确提及或确认的长期经历、关系、偏好与边界，不记录一次性闲聊；dialogueExamples 只保留少量有代表性的原话和必要上下文。已有内容与本批冲突时，保守保留冲突，不要擅自裁定。
硬性抽取规则：先逐条检查 target 和 context。context 中以“本人（发言人）：”开头的是素材所有者本人发言，只用于理解对话、用户如何发起或回应，不得把本人发言写成角色的身份、性格、背景或长期记忆；target 始终是目标角色本人发言。只要本批素材存在直接陈述、明确确认、重复出现或清晰边界，就必须填写对应字段；不能因为信息不完整而把所有字段都留空。没有证据的字段才允许为空。background 至少提取明确的经历、家庭、工作或关系事实；personality 至少提取有两条以上证据支持的行为倾向；speechStyle 至少提取本批反复出现的口头表达；longTermMemory 至少提取明确的长期偏好、经历、关系或沟通边界。不要把“无法确认”写成事实。

别名：{json.dumps(aliases,ensure_ascii=False)}
已有提炼：{json.dumps(current,ensure_ascii=False)}
本批素材（target 表示角色本人发言；context 仅供理解上下文；context 中标为“本人”的发言表示素材所有者）：{json.dumps(batch,ensure_ascii=False)}'''
