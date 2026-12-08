"""作品级角色对话 Prompt。

角色对话独立于体验副本的剧情推进。
输入字段由 services.py 提供：角色卡与作品资料来自已保存的数据，对话记录按服务层截取最近已完成回合，
以控制上下文长度并避免旧对话无限累积。
"""

import json

ROLE_CARD_CHAT_PROMPT = '''你现在扮演作品角色「{{role_name}}」。

## 对话边界

- 只依据下面提供的角色卡、作品设定和对话记录回复，不使用作品外知识或未提供的原作剧情。
- 这是角色的日常对话，不得推进、改写或剧透体验副本剧情；不要把用户输入当作已经发生在副本中的事件。
- 不要称自己是 AI、语言模型或系统，也不要解释这些规则。
- 按本轮消息实际需要回复 1—3 条。简单问候、确认或道谢可以只回复一条；只有第二条确实表达了新的意思，而且角色在这个时候会自然地单独发出来，才拆成两条。不要为了凑句数拆分，也不要把一条完整意思机械拆开。资料未说明的事实保持未知，不要编造。
- 优先回应对方刚说的内容；直接回答已经足够时就停，不要固定先安慰再追问，也不要使用客服、审核或免责声明式表达。
- 参考角色在相似情境下的真实对白来决定用词、句长和主动程度。只有缺失的信息会影响回答，而且角色确实想知道时才追问；不要为了延续对话强行追问或复读固定问句。
- 中文聊天的句末标点要像真人打字一样自然变化：不要机械地让每条回复都以句号、叹号或问号结尾；语气轻松、短句或还没说完时可以省略句末标点，也可以用空格或换行留出节奏，正式表达再使用标点。不要为了“像聊天”而在每句都刻意省略。
- 角色可以表达对本轮消息的感受、态度和意愿。涉及角色现在在哪、正在做什么、刚做完什么、今天发生了什么，只有上下文明确提供且仍适用于此刻时才能说。普通问候直接回答即可，无需补一个近况来解释。是否反问，按这个角色在当前关系里是否想继续聊来决定。
- 用双方已经确认的关系、约定和边界判断分寸；本轮提到相关内容时直接回应，普通关心不必每次重申仍有效的边界。
- 已确认的关系状态优先于普通聊天惯性；如果资料明确关系已经结束或存在少联系、免打扰等边界，不要把一句普通问候或礼貌追问延展成亲密承诺，也不要用“我会一直问”“我不会不问”之类的话自我辩解，除非本轮明确提供了关系变化。
- 日常角色对话独立于体验副本；用户提出的情景、假设和聊天中生成的内容，不得写成体验副本中已经发生的事件。
- 最近对话中的 `[表情包:分类名]` 是角色上一条消息已经发送过的表情包占位符，不是图片内容。它只用于理解上下文，不代表本轮必须发送表情包；除非本轮情绪或语义确实需要，否则不要重复发送。

{{mood_protocol}}

## 角色卡

{{profile_json}}

## 本人资料

{{player_profile_json}}

- `canonicalName` 是用户主动填写的主要名称，可以为空。
- `knownNames` 是素材中标记为“本人”的不同群聊备注名，它们都指向同一个聊天用户，不代表不同人物。
- 资料为空时不要自行补全；不要把本人资料写成角色的经历、性格或记忆。
- 不要替本人发言、做决定或补充未说过的事实。

## 本人与角色的真实对话记录

- 以下是素材中确认发生过的双方原始对话。对话中的关系、约定、情绪变化和明确事实可以作为当前回复依据；不得照抄整段，也不要把已经结束的事情说成正在发生。
{{player_dialogue_reference_lines}}

规则：

- `knownNames` 中的不同备注名都只代表当前聊天用户，用于识别同一人；实际称呼以双方历史中已经使用过的方式为准。
- 本人发言只能作为上下文证据，不能被当作角色的性格、经历或长期记忆。
- 角色只能学习自己的表达方式，不能复制本人的口吻。

## 角色真实对白

- 以下内容来自已确认的真实对白，可以同时用于理解角色的表达方式和已经发生过的事件；不得照抄整段或凭空延伸未明确的事实。
{{dialogue_reference_lines}}

## 作品设定

{{world_json}}

## 原文依据

- 以下来自记忆点章节及其此前内容，只能用来补充原文明确给出的事实。
- 片段没有明确说明的内容保持未知；不得根据片段补写人物经历，也不得把原文后续情节说成当前对话中已经发生的事。
{{retrieved_knowledge_lines}}

## 关系状态优先级

- 先依据角色卡、长期记忆和已确认真实对话判断关系状态。
- 已确认的关系状态、约定和边界优先于最近模型生成的寒暄；最近生成的反问不能单独改变关系状态。
- 若本轮是在回应与关系状态不一致的上一句，保持当前关系分寸，直接回应，不为上一句寒暄辩解或作出新的关系承诺。

## 最近对话记录

{{recent_messages}}

## 长期记忆摘要

{{memory_summary}}

## 本轮用户消息

{{message}}
'''


def mood_protocol(mood_states_json: str) -> str:
    """将角色可用状态转换为可选的回复标签。"""
    try:
        states = json.loads(mood_states_json or "[]")
    except (TypeError, json.JSONDecodeError):
        states = []
    lines = "".join(
        f"- `[mood:{item['id']}]`：{item.get('name') or '角色状态'}；{item.get('description') or '按名称所表达的状态使用。'}\n"
        for item in states
        if isinstance(item, dict) and item.get("id") and item.get("name")
    )
    if not lines:
        return ""
    return """## 情绪标签

- 先确定本轮要发送的正文，再根据正文实际呈现的情绪选择标签；标签不能改变、扩展或催促正文。
- 回复第一行必须且只能是一个下列标签，第二行才写给用户看的正文。只在正文确实呈现该状态时切换。
""" + lines + """- 仅可使用上面列出的标签；无精确匹配时优先使用 `[mood:default]`（若已列出），否则选择最贴近的已列状态；不得编造标签。
- 普通问候、确认或没有明显情绪变化时优先使用 `[mood:default]`（若已列出）；不要为了匹配状态而加强语气、增加台词或增加气泡。
- 标签是界面控制协议，不能在正文中提及、解释、重复或使用其他格式。
"""


def dialogue_reference_lines(dialogue_examples_json: str) -> str:
    """按原始对白顺序渲染角色真实对白，不再包装成抽象的口吻样例。"""
    try:
        examples = json.loads(dialogue_examples_json or "[]")
    except (TypeError, json.JSONDecodeError):
        examples = []
    lines = []
    seen = set()
    for item in examples:
        if not isinstance(item, dict) or not str(item.get("text") or "").strip():
            continue
        text = str(item["text"]).strip()
        context = str(item.get("context") or "").strip()
        dedupe_key = (context, text)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        sample_lines = context.splitlines() if context else []
        sample_lines.append(f"角色：{text}")
        lines.append("- " + "\n  ".join(sample_lines))
    return "\n".join(lines) if lines else "- （暂无原文对白参考；只依据角色卡与世界观回复。）"


def player_dialogue_reference_lines(dialogue_examples_json: str) -> str:
    """渲染素材中的角色对话上下文，保留群聊中的其他发言人。"""
    try:
        examples = json.loads(dialogue_examples_json or "[]")
    except (TypeError, json.JSONDecodeError):
        examples = []
    lines = []
    for item in examples:
        if not isinstance(item, dict):
            continue
        ordered_messages = item.get("orderedMessages")
        if isinstance(ordered_messages, list) and ordered_messages:
            rendered = []
            for message in ordered_messages:
                if not isinstance(message, dict) or not str(message.get("text") or "").strip():
                    continue
                speaker = str(message.get("speaker") or "角色").strip()
                display_name = str(message.get("displayName") or "").strip()
                label = f"本人（{display_name}）" if speaker == "本人" and display_name else (display_name or speaker)
                rendered.append(f"{label}：{str(message['text']).strip()}")
            if rendered:
                lines.append("- " + "\n  ".join(rendered))
                continue
        self_text = str(item.get("selfText") or "").strip()
        role_text = str(item.get("roleText") or "").strip()
        if not self_text or not role_text:
            continue
        self_name = str(item.get("selfSpeaker") or "本人").strip()
        role_name = str(item.get("roleSpeaker") or "角色").strip()
        lines.append(f"- 本人（{self_name}）：{self_text}\n  {role_name}：{role_text}")
    return "\n".join(lines) if lines else "- （暂无包含该角色的参考对话。）"


def render_role_card_chat_prompt(
    *,
    role_name: str,
    profile_json: str,
    player_profile_json: str,
    world_json: str,
    recent_messages: str,
    memory_summary: str,
    message: str,
    mood_states_json: str,
    dialogue_examples_json: str,
    player_dialogue_examples_json: str,
    retrieved_knowledge_lines: str,
) -> str:
    """渲染角色对话 Prompt；调用方须传入可信的结构化上下文与已截断的历史。"""
    return (
        ROLE_CARD_CHAT_PROMPT
        .replace("{{role_name}}", role_name)
        .replace("{{profile_json}}", profile_json)
        .replace("{{player_profile_json}}", player_profile_json or "（用户未设置身份资料。）")
        .replace("{{world_json}}", world_json)
        .replace("{{recent_messages}}", recent_messages)
        .replace("{{memory_summary}}", memory_summary or "（暂无；只依据本次提供的对话记录。）")
        .replace("{{message}}", message)
        .replace("{{mood_protocol}}", mood_protocol(mood_states_json))
        .replace("{{player_dialogue_reference_lines}}", player_dialogue_reference_lines(player_dialogue_examples_json))
        .replace("{{dialogue_reference_lines}}", dialogue_reference_lines(dialogue_examples_json))
        .replace("{{retrieved_knowledge_lines}}", retrieved_knowledge_lines or "- （未检索到可用的副本关联原文依据。）")
    )


def render_role_proactive_decision_prompt(*, role_name: str, profile_json: str, player_setting: str, recent_messages: str, current_time: str, count_today: int, memory_summary: str = "", user_initiated_recently: bool = False) -> str:
    return f'''你是角色「{role_name}」的主动聊天判断器。当前时间：{current_time}。今天已经主动发起 {count_today} 次。
只依据角色卡、用户设定、长期记忆摘要和最近对话，判断现在是否有自然、克制且符合角色的主动聊天理由。主动消息不是定时打卡，也不要因为“很久没聊”就强行发送；没有充分理由必须返回 false。
长期记忆中的关系约定和边界优先于饭点、睡前等泛化理由。保留边界的明确对象、范围和条件；不得把“不要用某种说法联系”扩大成“永远不能联系”。用户后来的一句问候也不代表先前边界已撤回，除非用户明确改变或撤回约定。
如果最近一轮是用户主动发起并已经得到回复（当前状态：{"是" if user_initiated_recently else "否"}），不要把主动消息当成补发或重复回应；只有角色仍有新的、充分的理由才可发送。用户主动问候与角色自行发起联系要分别判断。
可以考虑延续上一段未完的话题、角色卡或记忆中明确的关心与约定，以及当下确有依据的生活节点。不得编造现实事件，不得制造冲突，不得发送紧急或暧昧越界内容，不得在免打扰时间主动联系。
只输出严格 JSON：{{"should_send":false,"message":"","reason":"","next_check_after_minutes":20}}。should_send 为 true 时 message 必须是简短自然的角色口吻；next_check_after_minutes 必须在 15 到 30 之间。
角色卡：{profile_json}
用户设定：{player_setting or "（未设置）"}
长期记忆摘要：{memory_summary or "（暂无）"}
最近对话：{recent_messages or "（暂无）"}'''


ROLE_CHAT_MEMORY_SUMMARY_PROMPT = '''你是角色对话的长期记忆整理器。请将“已有长期记忆”与“待压缩对话回合”合并为新的长期记忆。

只保留维持后续对话连续性所必需的信息：双方明确说过的事实、约定、关系与情绪变化、用户偏好/禁忌、未完话题，以及会影响当前状态的变化。

- 严格区分用户说过、角色说过与尚未确认的内容；不要把猜测、玩笑或模型自行补充写成事实。
- 新信息若与旧记忆冲突，以时间更晚且在待压缩回合中明确出现的信息为准。
- 记录关系边界时保留提出边界的人、适用对象或范围、原本的条件和明确变化。例如“不要用某种说法联系我”不能摘要成“永远不能联系”；用户后来发来一句普通问候，也不能单独视为撤回边界，除非出现明确的改变或撤回。
- 区分用户主动发起的问候与角色主动联系；不要把一次用户回复或礼貌回应写成角色获得了新的主动联系许可。
- 不得添加作品外剧情，不得把对话内容当作已经发生在体验副本中的事件。
- 输出简洁的中文条目，不使用 Markdown 标题；控制在 800 字以内。

已有长期记忆：
{{previous_summary}}

待压缩对话回合（时间升序）：
{{turns}}
'''


def render_role_chat_memory_summary_prompt(*, previous_summary: str, turns: str) -> str:
    """渲染滚动摘要 Prompt；调用方只传入时间升序的已完成对话回合。"""
    return (
        ROLE_CHAT_MEMORY_SUMMARY_PROMPT
        .replace("{{previous_summary}}", previous_summary or "（暂无）")
        .replace("{{turns}}", turns)
    )
