from __future__ import annotations
import asyncio,base64,hashlib,io,json,mimetypes,re,zipfile
import httpx
from openai import AsyncOpenAI
from sqlalchemy.orm import Session
from models import ExperienceRoleCard,ExperienceScript,LLMConfig,RagSourceChunk,RoleMaterialExcerpt,RoleMaterialImage,RoleMaterialSet,RoleStickerAsset,RoleStickerCategory,SourceSegment,UserProfile,Work
from prompts.experience import render_experience_mood_protocol,render_experience_scene_prompt,render_experience_snapshot_extraction_prompt
from prompts.historical_question import render_historical_question_resolver_prompt
from prompts.role_chat import render_role_card_chat_prompt,render_role_chat_memory_summary_prompt
from prompts.role_material import render_role_material_recognition_prompt
from prompts.scenario_context import render_scenario_initial_context_analysis_prompt
from emotions import configured_emotion_states
from trace import logger

QWEN3_VL_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
QWEN3_VL_MODEL="qwen3-vl-plus"

def _llm_client(config:LLMConfig):return AsyncOpenAI(api_key=config.api_key,base_url=config.base_url or None,http_client=httpx.AsyncClient(trust_env=False,timeout=httpx.Timeout(90)),max_retries=0)
def _private_model_log(stage:str,model:str,status:str,error:str=""):
 """记录素材模型调用的状态元数据。"""
 logger.info("PRIVATE_MODEL_EVENT stage=%s model=%s status=%s error=%s",stage,model,status,error[:160])
def _private_model_exchange_log(stage:str,model:str,prompt:str|None=None,raw:str=""):
 """角色素材抽取需要可审计的完整文本输入输出，但不记录 API Key 或图片二进制。"""
 if prompt is not None:
  logger.info("PRIVATE_MODEL_REQUEST_BEGIN\nstage: %s\nmodel: %s\nprompt:\n%s\nPRIVATE_MODEL_REQUEST_END",stage,model,prompt)
 if raw:
  logger.info("PRIVATE_MODEL_RESPONSE_BEGIN\nstage: %s\nmodel: %s\ncontent:\n%s\nPRIVATE_MODEL_RESPONSE_END",stage,model,raw)
async def recognize_role_material_image(config:LLMConfig|None,image:bytes,mime_type:str):
 if not config or not config.vision_api_key:raise RuntimeError("请先在模型设置中填写图片识文的 DashScope API Key")
 if mime_type not in {"image/jpeg","image/png","image/webp"}:raise RuntimeError("图片识文仅支持 JPG、PNG 或 WebP")
 prompt=render_role_material_recognition_prompt()
 image_url=f"data:{mime_type};base64,{base64.b64encode(image).decode()}"
 payload={"model":QWEN3_VL_MODEL,"messages":[{"role":"user","content":[{"type":"image_url","image_url":{"url":image_url}},{"type":"text","text":prompt}]}],"temperature":.01,"response_format":{"type":"json_object"}}
 base_url=QWEN3_VL_BASE_URL
 endpoint=base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
 _private_model_log("role_material_recognition",QWEN3_VL_MODEL,"started")
 try:
  async with httpx.AsyncClient(timeout=httpx.Timeout(120),trust_env=False) as client:
   response=await client.post(endpoint,headers={"Authorization":f"Bearer {config.vision_api_key}","Content-Type":"application/json"},json=payload);response.raise_for_status();raw=response.json()["choices"][0]["message"]["content"]
  if isinstance(raw,str):
   raw=re.sub(r"^```(?:json)?\s*|\s*```$","",raw.strip());data=json.loads(raw)
  else:data=raw
  if not isinstance(data,dict) or not isinstance(data.get("messages"),list):raise RuntimeError("图片识文未返回消息列表")
  _private_model_log("role_material_recognition",QWEN3_VL_MODEL,"succeeded")
  return data
 except Exception as exc:
  _private_model_log("role_material_recognition",QWEN3_VL_MODEL,"failed",exc.__class__.__name__)
  raise RuntimeError(f"图片识文失败：{exc.__class__.__name__}: {exc}") from exc
def _model_request_options(config:LLMConfig):
 """按供应商官方 OpenAI 兼容参数关闭可选思考，未知供应商不传扩展字段。"""
 base_url=(config.base_url or "").lower();model=(config.model or "").lower()
 if "deepseek" in base_url or model.startswith("deepseek-"):
  return {"extra_body":{"thinking":{"type":"disabled"}}}
 if "dashscope" in base_url or model.startswith("qwen"):
  return {"extra_body":{"enable_thinking":False}}
 if "bigmodel" in base_url or "z.ai" in base_url or model.startswith("glm-"):
  return {"extra_body":{"thinking":{"type":"disabled"}}}
 return {}
def _require_narration_config(config:LLMConfig|None):
 if not config or not config.api_key:raise RuntimeError("未配置大模型 API Key，无法继续体验")
def _source_chunks(text:str,size:int=500,overlap:int=50):
 step=size-overlap
 return [text[index:index+size].strip() for index in range(0,len(text),step) if text[index:index+size].strip()]
def _cosine(left:list[float],right:list[float]):
 numerator=sum(a*b for a,b in zip(left,right));denominator=(sum(a*a for a in left)*sum(b*b for b in right))**.5
 return numerator/denominator if denominator else 0
def _query_keywords(message:str,role_name:str):
 text=re.sub(r"[，。！？、；：,.!?\s]","",message)
 ignored={"为什么","怎么","什么","是不是","可以","能够","一下","这个","那个","然后","请问","知道","事情","关于"}
 candidates={role_name} if role_name else set()
 for size in range(2,min(8,len(text))+1):
  candidates.update(text[index:index+size] for index in range(len(text)-size+1))
 return [word for word in candidates if word and word not in ignored]
async def retrieve_prior_knowledge(db:Session,script:ExperienceScript,message:str,role_name:str,limit:int=5):
 """检索副本选中章节及此前的原文证据；副本结束后的章节不参与。"""
 upper_bound=script.source_end or script.source_start
 if not upper_bound:return []
 rows=db.query(RagSourceChunk).filter(RagSourceChunk.work_id==script.work_id,RagSourceChunk.source_segment_order<=upper_bound).all()
 if not rows:return []
 config=db.get(LLMConfig,1)
 try:query=(await _embed(config,[message]))[0]
 except Exception:return []
 keywords=_query_keywords(message,role_name);ranked=[]
 for row in rows:
  semantic=_cosine(query,row.embedding or []);keyword=sum(1 for word in keywords if len(word)>=2 and word in row.content)
  score=semantic+min(keyword,4)*.08+(0.04 if role_name and role_name in row.content else 0)
  ranked.append((score,row))
 ranked.sort(key=lambda item:item[0],reverse=True)
 return [{"chapter":row.source_segment_order,"title":row.source_title,"content":row.content,"score":round(score,4)} for score,row in ranked[:limit]]
async def retrieve_work_role_knowledge(db:Session,work:Work,memory_chapter:int,message:str,role_name:str,limit:int=5):
 """作品级角色只记得其记忆点章节及此前的原文。"""
 if not memory_chapter:return []
 rows=db.query(RagSourceChunk).filter(RagSourceChunk.work_id==work.id,RagSourceChunk.source_segment_order<=memory_chapter).all()
 if not rows:return []
 config=db.get(LLMConfig,1)
 try:query=(await _embed(config,[message]))[0]
 except Exception:return []
 keywords=_query_keywords(message,role_name);ranked=[]
 for row in rows:
  semantic=_cosine(query,row.embedding or []);keyword=sum(1 for word in keywords if len(word)>=2 and word in row.content)
  ranked.append((semantic+min(keyword,4)*.08+(0.04 if role_name in row.content else 0),row))
 ranked.sort(key=lambda item:item[0],reverse=True)
 return [{"chapter":row.source_segment_order,"title":row.source_title,"content":row.content,"score":round(score,4)} for score,row in ranked[:limit]]


_ROLE_EXTRACTION_QUERIES = {
 "appearance": "角色的直接外貌描写、服饰、发型、体态、面容、身体特征和外观变化",
 "personality": "角色反复表现出的性格、态度、行为倾向、价值判断和处事方式",
 "background": "角色明确的身份、经历、家庭、关系、处境、目标和已经发生的事实",
 "dialogue": "角色本人实际说过的对白、称呼、语气、句式、口头表达和回复节奏",
}
_ROLE_EXTRACTION_LEXICON = {
 "appearance": "头发 发色 眼睛 目光 面容 脸 眉 身材 体态 皮肤 衣 袍 甲 裙 装束 容貌 长相 发型 身高",
 "personality": "性格 脾气 语气 冷淡 温柔 坚定 狡黠 冷漠 坚强 善良 嫉妒 生气 微笑 大笑 沉默 认真 嘲讽",
 "background": "身份 出身 家族 师父 师傅 父亲 母亲 朋友 伙伴 兄弟 姐妹 仇人 经历 曾经 来自 负责 关系 目的",
 "dialogue": "说道 说道： 说： 问道 回答 喊道 轻声 冷声 笑道 心道 传音 点头 摇头",
}


def _role_extraction_term_positions(content: str, terms: list[str]) -> list[int]:
    positions: list[int] = []
    for term in terms:
        if not term:
            continue
        start = 0
        while True:
            index = content.find(term, start)
            if index < 0:
                break
            positions.append(index)
            start = index + max(1, len(term))
    return positions


def _role_extraction_score(content: str, terms: list[str], category: str, semantic: float) -> float:
    """与 role-evidence-rerank 实验统一的混合评分公式。"""
    windows = []
    for term in terms:
        start = 0
        while term:
            index = content.casefold().find(term.casefold(), start)
            if index < 0:
                break
            windows.append(content[max(0, index - 280): index + len(term) + 280])
            start = index + len(term)
    window = max(windows, key=len) if windows else content
    role_hits = [term for term in terms if term and term.casefold() in window.casefold()]
    appearance_hits = [word for word in _ROLE_EXTRACTION_LEXICON["appearance"].split() if word in window]
    personality_hits = [word for word in _ROLE_EXTRACTION_LEXICON["personality"].split() if word in window]
    category_hits = [word for word in _ROLE_EXTRACTION_LEXICON[category].split() if word in window]
    score = semantic * 5 + len(appearance_hits) * 0.5 + len(personality_hits) * 0.5
    score += len(role_hits) * 2
    if appearance_hits and personality_hits:
        score += 2
    if category not in {"appearance", "personality"}:
        score += len(category_hits) * 0.5
    return score


async def retrieve_work_role_extraction_evidence_by_field(
    db: Session,
    work: Work,
    memory_chapter: int,
    name: str,
    aliases: list[str] | None = None,
    limit_per_category: int = 6,
) -> dict[str, list[dict]]:
    """按字段召回角色证据，供异步角色卡提取使用。

    召回范围严格限制在记忆章节以前。角色名/别名命中及其相邻 chunk 用来保证
    角色归属，embedding 负责字段相关性排序；未配置 embedding 时退化为同样的
    角色命中 + 通用字段词排序。该函数只返回原文证据，不生成或改写内容。
    """
    if not memory_chapter:
        return {key: [] for key in _ROLE_EXTRACTION_QUERIES}
    rows = (
        db.query(RagSourceChunk)
        .filter(
            RagSourceChunk.work_id == work.id,
            RagSourceChunk.source_segment_order <= memory_chapter,
        )
        .order_by(RagSourceChunk.source_segment_order, RagSourceChunk.chunk_order)
        .all()
    )
    empty = {key: [] for key in _ROLE_EXTRACTION_QUERIES}
    evidence_source = "rag"
    # RAG 尚未构建时直接使用章节切片。切片格式与 RagSourceChunk 保持一致，
    # 后续按字段排序不需要感知数据来自索引还是来源资料。
    if not rows:
        evidence_source = "source_segment"
        segments = (
            db.query(SourceSegment)
            .filter(
                SourceSegment.work_id == work.id,
                SourceSegment.sequence <= memory_chapter,
            )
            .order_by(SourceSegment.sequence)
            .all()
        )
        rows = [
            {
                "source_segment_order": segment.sequence,
                "source_title": segment.title or "",
                "chunk_order": chunk_order,
                "content": content,
                "embedding": [],
            }
            for segment in segments
            for chunk_order, content in enumerate(_source_chunks(segment.content, size=900, overlap=120))
        ]
    if not rows:
        return empty
    terms = [name, *(aliases or [])]
    def value(row, key, default=""):
        return row.get(key, default) if isinstance(row, dict) else getattr(row, key, default)

    positions = [_role_extraction_term_positions(value(row, "content", "") or "", terms) for row in rows]
    hit_indexes = {index for index, item in enumerate(positions) if item}
    if not hit_indexes:
        return empty
    # 包含命中 chunk 的前后文，允许“他/她/该角色”这类紧邻描写参与证据排序。
    candidate_indexes = {
        neighbour
        for index in hit_indexes
        for neighbour in range(max(0, index - 1), min(len(rows), index + 2))
    }
    candidate_rows = [(index, rows[index]) for index in sorted(candidate_indexes)]
    config = db.get(LLMConfig, 1)
    query_vectors: dict[str, list[float]] = {}
    if config and config.embedding_api_key and config.embedding_base_url and config.embedding_model:
        try:
            vectors = await _embed(
                config,
                [f"角色：{name}\n寻找：{query}" for query in _ROLE_EXTRACTION_QUERIES.values()],
            )
            query_vectors = dict(zip(_ROLE_EXTRACTION_QUERIES, vectors))
        except Exception:
            # embedding 是增强排序，不应阻断角色卡草稿；下面会使用词法排序。
            logger.warning("ROLE_EXTRACTION_EMBEDDING_FALLBACK work_id=%s role=%s", work.id, name)
    result: dict[str, list[dict]] = {}
    for category in _ROLE_EXTRACTION_QUERIES:
        query_vector = query_vectors.get(category)
        ranked: list[tuple[float, int, RagSourceChunk]] = []
        for index, row in candidate_rows:
            content = value(row, "content", "") or ""
            semantic = _cosine(query_vector, value(row, "embedding", []) or []) if query_vector else 0.0
            score = _role_extraction_score(content, terms, category, semantic)
            ranked.append((score, index, row))
        ranked.sort(key=lambda item: (item[0], -item[1]), reverse=True)
        result[category] = [
            {
                "chapter": value(row, "source_segment_order", 0),
                "title": value(row, "source_title", ""),
                "chunk": value(row, "chunk_order", 0),
                "content": value(row, "content", ""),
                "score": round(score, 4),
                "source": evidence_source,
            }
            for score, _, row in ranked[: max(1, limit_per_category)]
        ]
    return result

def _retrieved_knowledge_lines(items:list[dict]):
 """把检索命中压缩为 Prompt 可引用的短原文证据。"""
 return "\n".join(f"- 第 {item['chapter']} 节《{item['title']}》：{item['content'][:500]}" for item in items) or "- （未检索到可用的副本前原文依据。）"

def _material_chat_context(db:Session,card,role_name:str,limit:int=8,preferred_excerpt_ids:list[str]|None=None):
 """汇总包含目标角色的素材对话；允许保留群聊中的其他发言人。"""
 set_ids=[str(item) for item in (card.material_set_ids or []) if str(item)]
 if not set_ids:return [],[]
 sets=db.query(RoleMaterialSet).filter(RoleMaterialSet.id.in_(set_ids)).all()
 self_names={item.id:(item.self_speaker_name or "").strip() for item in sets if (item.self_speaker_name or "").strip()}
 known_names=[]
 for name in self_names.values():
  if name not in known_names:known_names.append(name)
 rows=db.query(RoleMaterialExcerpt).join(RoleMaterialImage,RoleMaterialExcerpt.image_id==RoleMaterialImage.id).filter(RoleMaterialExcerpt.set_id.in_(set_ids)).order_by(RoleMaterialImage.sequence,RoleMaterialExcerpt.sequence).all()
 grouped={}
 for row in rows:grouped.setdefault(row.image_id,[]).append(row)
 role_names={role_name.strip().casefold(),*((str(item).strip().casefold() for item in (card.aliases or []) if str(item).strip()))}
 examples=[]
 candidates=[]
 if preferred_excerpt_ids:
  by_id={row.id:row for row in rows}
  candidates=[by_id[item] for item in preferred_excerpt_ids if item in by_id]
 else:
  candidates=[row for items in grouped.values() for row in items]
 row_order={row.id:index for index,row in enumerate(rows)}
 candidates.sort(key=lambda row:row_order.get(row.id,0))
 seen_images=set()
 for row in candidates:
   if row.image_id in seen_images:continue
   seen_images.add(row.image_id)
   items=grouped.get(row.image_id) or []
   index=next((position for position,item in enumerate(items) if item.id==row.id),-1)
   if index<0:continue
   if (row.observed_speaker_name or "").strip().casefold() not in role_names:continue
   window_start=max(0,index-5);window_end=min(len(items),index+6)
   ordered_rows=items[window_start:window_end]
   examples.append({"roleSpeaker":row.observed_speaker_name or role_name,"roleText":row.text,"orderedMessages":[{"speaker":"角色" if item is row or (item.observed_speaker_name or "").strip().casefold() in role_names else "其他发言人","displayName":item.observed_speaker_name or "未知发言人","text":item.text} for item in ordered_rows]})
   if len(examples)>=limit:return known_names,examples
 return known_names,examples

async def build_role_material_embeddings(db:Session,set_ids:list[str]):
 """仅为解析内容发生变化的素材图片建立带相邻上下文的向量。"""
 config=db.get(LLMConfig,1)
 if not config or not config.embedding_api_key or not config.embedding_base_url or not config.embedding_model:return 0
 rows=db.query(RoleMaterialExcerpt).join(RoleMaterialImage,RoleMaterialExcerpt.image_id==RoleMaterialImage.id).filter(RoleMaterialExcerpt.set_id.in_(set_ids)).order_by(RoleMaterialImage.sequence,RoleMaterialExcerpt.sequence).all()
 grouped={}
 for row in rows:grouped.setdefault(row.image_id,[]).append(row)
 images={}
 for row in rows:images.setdefault(row.image_id,[]).append(row)
 pending=[];changed_images=[]
 for image_id,items in images.items():
  image=db.get(RoleMaterialImage,image_id)
  signature=hashlib.sha256(json.dumps([{"text":item.text,"speaker":item.observed_speaker_name,"type":item.message_type} for item in items],ensure_ascii=False,separators=(",",":"),sort_keys=True).encode()).hexdigest()
  if image and image.embedding_source_hash==signature and all(row.embedding for row in items):continue
  changed_images.append((image,signature,items))
  for index,row in enumerate(items):
   neighbors=[item for item in (items[index-1] if index else None,items[index+1] if index+1<len(items) else None) if item]
   context="\n".join(f"{item.observed_speaker_name or '未知发言人'}：{item.text}" for item in [*neighbors,row])
   pending.append((row,context[:1800]))
 for start in range(0,len(pending),20):
  batch=pending[start:start+20];vectors=await _embed(config,[text for _,text in batch])
  for (row,_),vector in zip(batch,vectors):row.embedding=vector
 for image,signature,items in changed_images:
  if image and all(row.embedding for row in items):image.embedding_source_hash=signature
 db.commit();return len(pending)

async def retrieve_material_dialogue_examples(db:Session,card,role_name:str,recent:str,message:str,limit:int=5):
 """优先召回与本轮问题相关的角色素材对话；失败时回退到素材顺序。"""
 set_ids=[str(item) for item in (card.material_set_ids or []) if str(item)]
 if not set_ids:return _material_chat_context(db,card,role_name,limit)
 config=db.get(LLMConfig,1)
 if not config or not config.embedding_api_key or not config.embedding_base_url or not config.embedding_model:
  return _material_chat_context(db,card,role_name,limit)
 all_rows=db.query(RoleMaterialExcerpt).join(RoleMaterialImage,RoleMaterialExcerpt.image_id==RoleMaterialImage.id).filter(RoleMaterialExcerpt.set_id.in_(set_ids)).order_by(RoleMaterialImage.sequence,RoleMaterialExcerpt.sequence).all()
 rows=[row for row in all_rows if row.embedding]
 if not rows:return _material_chat_context(db,card,role_name,limit)
 try:query_vector=(await _embed(config,[f"角色：{role_name}\n上下文：{recent}\n本轮问题：{message}"]))[0]
 except Exception:return _material_chat_context(db,card,role_name,limit)
 role_names={role_name.strip().casefold(),*((str(item).strip().casefold() for item in (card.aliases or []) if str(item).strip()))}
 ranked=sorted((( _cosine(query_vector,row.embedding or []),row.id) for row in rows if (row.observed_speaker_name or "").strip().casefold() in role_names),reverse=True)
 if not ranked:return _material_chat_context(db,card,role_name,limit)
 # 语义召回可能漏掉最近发生的关系变化（例如分手）。始终补入按截图顺序
 # 排在最后、且由目标角色发言的那张素材，再交给 Prompt 按原始顺序展示。
 role_rows=[row for row in all_rows if (row.observed_speaker_name or "").strip().casefold() in role_names]
 selected_ids=[item[1] for item in ranked[:max(1,limit-1)]]
 if role_rows and role_rows[-1].id not in selected_ids:
  selected_ids.append(role_rows[-1].id)
 return _material_chat_context(db,card,role_name,len(selected_ids),selected_ids)
async def _embed(config:LLMConfig,texts:list[str]):
 if not config.embedding_base_url or not config.embedding_api_key or not config.embedding_model:raise RuntimeError("请先在大模型设置中配置 Embedding 服务")
 client=AsyncOpenAI(api_key=config.embedding_api_key,base_url=config.embedding_base_url,http_client=httpx.AsyncClient(trust_env=False,timeout=httpx.Timeout(90)),max_retries=0)
 try:
  response=await client.embeddings.create(model=config.embedding_model,input=texts,encoding_format="float")
  return [item.embedding for item in sorted(response.data,key=lambda item:item.index)]
 finally:await client.close()
def _work_rag_rows(db:Session,work:Work):
 segments=db.query(SourceSegment).filter_by(work_id=work.id).order_by(SourceSegment.sequence).all()
 return [(segment,order,text) for segment in segments for order,text in enumerate(_source_chunks(segment.content))]
def work_rag_index_progress(db:Session,work:Work):
 rows=_work_rag_rows(db,work);existing={(item.source_segment_order,item.chunk_order) for item in db.query(RagSourceChunk).filter_by(work_id=work.id).all()}
 completed=sum((segment.sequence,order) in existing for segment,order,_ in rows)
 return {"total":len(rows),"completed":completed,"remaining":len(rows)-completed}
async def build_work_rag_index(db:Session,work:Work):
 config=db.get(LLMConfig,1);rows=_work_rag_rows(db,work)
 completed={(item.source_segment_order,item.chunk_order) for item in db.query(RagSourceChunk).filter_by(work_id=work.id).all()};pending=[item for item in rows if (item[0].sequence,item[1]) not in completed]
 work.rag_status,work.rag_processed,work.rag_total,work.rag_error="building",len(rows)-len(pending),len(rows),"";db.commit()
 logger.info("RAG_INDEX_BUILD_BEGIN work_id=%s completed=%s total=%s remaining=%s embedding_model=%s embedding_base_url=%s",work.id,work.rag_processed,work.rag_total,len(pending),config.embedding_model if config else "",config.embedding_base_url if config else "")
 try:
  for start in range(0,len(pending),20):
   batch=pending[start:start+20];vectors=await _embed(config,[item[2] for item in batch])
   db.add_all([RagSourceChunk(work_id=work.id,source_segment_order=segment.sequence,source_title=segment.title,chunk_order=order,content=text,embedding=vector) for (segment,order,text),vector in zip(batch,vectors)])
   work.rag_processed=len(rows)-len(pending)+start+len(batch);db.commit()
  work.rag_status="ready";db.commit()
 except Exception as exc:
  work.rag_status,work.rag_error="failed",f"{exc.__class__.__name__}: {exc}";db.commit()
  logger.exception("RAG_INDEX_BUILD_FAILED work_id=%s processed=%s total=%s batch_start=%s batch_size=%s embedding_model=%s embedding_base_url=%s",work.id,work.rag_processed,work.rag_total,locals().get("start",0),len(locals().get("batch",[])),config.embedding_model if config else "",config.embedding_base_url if config else "")
  raise

def _log_llm_request(stage:str,config:LLMConfig,prompt:str,temperature:float,stream:bool=False,response_format:str="text"):
 logger.info("LLM_REQUEST_BEGIN\nstage: %s\nmodel: %s\nbase_url: %s\ntemperature: %s\nstream: %s\nresponse_format: %s\nprompt:\n%s\nLLM_REQUEST_END",stage,config.model,config.base_url,temperature,stream,response_format,prompt)

def _log_llm_response(stage:str,config:LLMConfig,content:str):
 logger.info("LLM_RESPONSE_BEGIN\nstage: %s\nmodel: %s\ncontent:\n%s\nLLM_RESPONSE_END",stage,config.model,content)

def _image_url_from_response(data:dict)->str:
 output=data.get("output") or data
 for choice in output.get("choices") or []:
  for part in choice.get("message",{}).get("content") or []:
   if part.get("type")=="image" and part.get("image"):return str(part["image"])
 raise RuntimeError("图片模型成功但未返回图片地址")

async def generate_role_image(config:LLMConfig,prompt:str,references:list[tuple[str,bytes]])->tuple[bytes,str]:
 """调用已配置的角色图片模型；调用者负责写入角色资源目录。"""
 if not config or not config.role_image_base_url or not config.role_image_model or not config.role_image_api_key:
  raise RuntimeError("请先在设置中完成角色图片生成模型配置")
 if not 1<=len(references)<=3:raise RuntimeError("角色图片生成需要 1—3 张参考图")
 content=[{"text":prompt}]
 for mime_type,raw in references:
  content.append({"image":f"data:{mime_type};base64,{base64.b64encode(raw).decode('ascii')}"})
 parameters={"watermark":False,"n":1,"size":"960*1280"}
 if config.role_image_model.startswith("wan2.6-"):
  parameters.update({"negative_prompt":"文字，水印，签名，标签，背景，场景，额外人物，裁切，残缺肢体，低清晰度","prompt_extend":True,"enable_interleave":False})
 headers={"Authorization":f"Bearer {config.role_image_api_key}","X-DashScope-Async":"enable"}
 base_url=config.role_image_base_url.rstrip("/")
 logger.info("LLM_REQUEST_BEGIN\nstage: role_image_generation\nmodel: %s\nbase_url: %s\nresponse_format: image\nreference_images: %s\nprompt:\n%s\nLLM_REQUEST_END",config.role_image_model,base_url,len(references),prompt)
 async with httpx.AsyncClient(timeout=httpx.Timeout(90),trust_env=False,follow_redirects=True) as client:
  response=await client.post(base_url,headers=headers,json={"model":config.role_image_model,"input":{"messages":[{"role":"user","content":content}]},"parameters":parameters})
  response.raise_for_status();submitted=response.json();task_id=(submitted.get("output") or {}).get("task_id") or submitted.get("task_id")
  if not task_id:
   image_url=_image_url_from_response(submitted)
  else:
   task_base=base_url.rsplit("/services/",1)[0] if "/services/" in base_url else base_url
   image_url=""
   for _ in range(90):
    await asyncio.sleep(2)
    status=await client.get(f"{task_base}/tasks/{task_id}",headers={"Authorization":f"Bearer {config.role_image_api_key}"})
    status.raise_for_status();data=status.json();output=data.get("output") or data;state=output.get("task_status") or data.get("status")
    if state=="SUCCEEDED":
     image_url=_image_url_from_response(data);break
    if state in {"FAILED","CANCELED"}:raise RuntimeError(f"角色图片生成失败：{output.get('message') or data.get('message') or '未知错误'}")
   if not image_url:raise TimeoutError("角色图片生成超过 180 秒仍未完成")
  image=await client.get(image_url);image.raise_for_status()
  return image.content,image.headers.get("content-type","image/png").split(";",1)[0]

async def generate_scene_image(config:LLMConfig,prompt:str,references:list[tuple[str,bytes]])->tuple[bytes,str]:
 """按当前剧情与角色参考图生成一张画面；始终由用户操作触发。"""
 if not config or not config.scene_image_base_url or not config.scene_image_model or not config.scene_image_api_key:
  raise RuntimeError("请先在设置中完成剧情图片生成模型配置")
 if not 1<=len(references)<=3:raise RuntimeError("请先为参与场景的角色准备 1—3 张默认形象图")
 content=[{"text":prompt},*[{"image":f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"} for mime,raw in references]]
 parameters={"watermark":False,"n":1,"size":"1280*960"}
 if config.scene_image_model.startswith("wan2.6-"):
  parameters.update({"negative_prompt":"文字，水印，签名，标签，对话框，额外人物，低清晰度","prompt_extend":True,"enable_interleave":False})
 headers={"Authorization":f"Bearer {config.scene_image_api_key}","X-DashScope-Async":"enable"};base_url=config.scene_image_base_url.rstrip("/")
 logger.info("LLM_REQUEST_BEGIN\nstage: scene_image_generation\nmodel: %s\nbase_url: %s\nresponse_format: image\nreference_images: %s\nprompt:\n%s\nLLM_REQUEST_END",config.scene_image_model,base_url,len(references),prompt)
 async with httpx.AsyncClient(timeout=httpx.Timeout(90),trust_env=False,follow_redirects=True) as client:
  response=await client.post(base_url,headers=headers,json={"model":config.scene_image_model,"input":{"messages":[{"role":"user","content":content}]},"parameters":parameters});response.raise_for_status();submitted=response.json();task_id=(submitted.get("output") or {}).get("task_id") or submitted.get("task_id")
  if task_id:
   task_base=base_url.rsplit("/services/",1)[0] if "/services/" in base_url else base_url;image_url=""
   for _ in range(90):
    await asyncio.sleep(2);status=await client.get(f"{task_base}/tasks/{task_id}",headers={"Authorization":f"Bearer {config.scene_image_api_key}"});status.raise_for_status();data=status.json();output=data.get("output") or data;state=output.get("task_status") or data.get("status")
    if state=="SUCCEEDED":image_url=_image_url_from_response(data);break
    if state in {"FAILED","CANCELED"}:raise RuntimeError(f"剧情图片生成失败：{output.get('message') or data.get('message') or '未知错误'}")
   if not image_url:raise TimeoutError("剧情图片生成超过 180 秒仍未完成")
  else:image_url=_image_url_from_response(submitted)
  image=await client.get(image_url);image.raise_for_status();return image.content,image.headers.get("content-type","image/png").split(";",1)[0]

async def _narration_completion(config:LLMConfig,prompt:str,temperature:float,stage:str,private:bool=False):
 client=_llm_client(config)
 try:
  if private:
   _private_model_log(stage,config.model,"started")
   _private_model_exchange_log(stage,config.model,prompt)
  else:_log_llm_request(stage,config,prompt,temperature)
  response=await client.chat.completions.create(model=config.model,messages=[{"role":"user","content":prompt}],temperature=temperature,**_model_request_options(config))
  content=(response.choices[0].message.content or "场景静待你的选择。").strip()
  if private:
   _private_model_exchange_log(stage,config.model,raw=content)
   _private_model_log(stage,config.model,"succeeded" if content else "empty")
  else:_log_llm_response(stage,config,content)
  return content,config.model
 except Exception as exc:
  if private:_private_model_log(stage,config.model,"failed",exc.__class__.__name__)
  else:logger.exception("LLM_REQUEST_FAILED stage=%s model=%s",stage,config.model)
  raise
 finally:await client.close()
async def _narration_stream(config:LLMConfig,prompt:str,temperature:float,stage:str,private:bool=False):
 """流式调用叙事模型；私人角色聊天同样记录完整文本请求与响应。"""
 client=_llm_client(config)
 chunks=[]
 try:
  if private:
   _private_model_log(stage,config.model,"started")
   _private_model_exchange_log(stage,config.model,prompt)
  else:_log_llm_request(stage,config,prompt,temperature,stream=True)
  response=await client.chat.completions.create(model=config.model,messages=[{"role":"user","content":prompt}],temperature=temperature,stream=True,**_model_request_options(config))
  async for item in response:
   content=item.choices[0].delta.content if item.choices else ""
   if content:
    chunks.append(content)
    yield content
 except Exception as exc:
  if private:_private_model_log(stage,config.model,"failed",exc.__class__.__name__)
  else:logger.exception("LLM_REQUEST_FAILED stage=%s model=%s",stage,config.model)
  raise
 finally:
  if private:
   if chunks:_private_model_exchange_log(stage,config.model,raw="".join(chunks))
   _private_model_log(stage,config.model,"succeeded" if chunks else "empty")
  elif chunks:_log_llm_response(stage,config,"".join(chunks))
  await client.close()
def split_source_document(filename:str,content:bytes):
 if filename.lower().endswith(".zip"):
  with zipfile.ZipFile(io.BytesIO(content)) as z:return sum((split_source_document(n,z.read(n)) for n in z.namelist() if n.lower().endswith((".txt",".md"))),[])
 text=content.decode("utf-8-sig",errors="ignore").replace("\r\n","\n").strip();marks=list(re.finditer(r"(?m)^(第[0-9一二三四五六七八九十百千零〇两]+[章节回卷].{0,80})$",text))
 if not marks:return [("导入资料",text)] if text else []
 return [(m.group(1)[:200],text[m.end():(marks[i+1].start() if i+1<len(marks) else len(text))].strip()) for i,m in enumerate(marks) if text[m.end():(marks[i+1].start() if i+1<len(marks) else len(text))].strip()]
def snapshot(work:Work,segments:list[SourceSegment],player:str):
 s=work.settings or {};return {"kind":work.work_type,"playerIdentity":player or s.get("playerIdentity") or "一名进入故事的旅人","openingScene":s.get("openingScene","") ,"world":s.get("world","") ,"tone":s.get("tone","") ,"sourceRange":[{"sequence":x.sequence,"title":x.title} for x in segments],"sourceText":"\n\n".join(f"{x.title}\n{x.content}" for x in segments)[:30000]}
async def _json_completion(db:Session,prompt:str,temperature:float=.1,stage:str="json_completion"):
 config=db.get(LLMConfig,1)
 if not config or not config.api_key:raise RuntimeError("未配置大模型 API Key，无法构建体验副本")
 if (config.base_url or "").rstrip("/").endswith("/chat/completions"):raise RuntimeError("大模型 Base URL 配置错误：请填写服务根地址，例如 https://api.deepseek.com 或 https://api.deepseek.com/v1，而不是 /chat/completions")
 client=_llm_client(config)
 try:
  _log_llm_request(stage,config,prompt,temperature,response_format="json_object")
  result=await client.chat.completions.create(model=config.model,messages=[{"role":"user","content":prompt}],temperature=temperature,response_format={"type":"json_object"},**_model_request_options(config))
  raw=(result.choices[0].message.content or "").strip()
  _log_llm_response(stage,config,raw)
  if not raw:raise RuntimeError(f"大模型 {config.model} 未返回内容")
  data=json.loads(raw)
  if not isinstance(data,dict):raise RuntimeError(f"大模型 {config.model} 未返回 JSON 对象")
  return data
 except RuntimeError:
  logger.exception("LLM_REQUEST_FAILED stage=%s model=%s",stage,config.model)
  raise
 except Exception as exc:
  logger.exception("LLM_REQUEST_FAILED stage=%s model=%s",stage,config.model)
  raise RuntimeError(f"大模型调用失败（{config.model}）：{exc.__class__.__name__}: {exc}") from exc
 finally:await client.close()
async def private_json_completion(db:Session,prompt:str,temperature:float=.1,stage:str="private_json_completion"):
 """用于私人素材；角色素材抽取阶段额外记录完整文本 Prompt 和模型输出。"""
 config=db.get(LLMConfig,1);_require_narration_config(config)
 client=_llm_client(config)
 try:
  _private_model_log(stage,config.model,"started")
  if stage.startswith("role_material_"):
   _private_model_exchange_log(stage,config.model,prompt)
  result=await client.chat.completions.create(model=config.model,messages=[{"role":"user","content":prompt}],temperature=temperature,response_format={"type":"json_object"},**_model_request_options(config))
  raw=(result.choices[0].message.content or "").strip()
  if stage.startswith("role_material_"):
   _private_model_exchange_log(stage,config.model,raw=raw)
  if not raw:raise RuntimeError(f"大模型 {config.model} 未返回内容")
  data=json.loads(raw)
  if not isinstance(data,dict):raise RuntimeError(f"大模型 {config.model} 未返回 JSON 对象")
  _private_model_log(stage,config.model,"succeeded")
  return data
 except Exception as exc:
  _private_model_log(stage,config.model,"failed",exc.__class__.__name__)
  raise RuntimeError(f"大模型调用失败（{config.model}）：{exc.__class__.__name__}: {exc}") from exc
 finally:await client.close()
EXTRACTION_SCHEMA_VERSION=2

async def extract_experience_chapter(db:Session,segment:SourceSegment):
 cached=segment.experience_extraction if isinstance(segment.experience_extraction,dict) else {}
 if cached.get("extractionSchemaVersion",1)>=EXTRACTION_SCHEMA_VERSION:return {**cached,"sourceSegmentOrder":segment.sequence,"chapterTitle":segment.title}
 prompt=render_experience_snapshot_extraction_prompt(segment.content[:18000])
 data=await _json_completion(db,prompt,stage=f"experience_chapter_extraction:{segment.sequence}")
 data["extractionSchemaVersion"]=EXTRACTION_SCHEMA_VERSION
 segment.experience_extraction=data
 db.commit()
 return {**data,"sourceSegmentOrder":segment.sequence,"chapterTitle":segment.title}
def _merge_named(rows:list[dict],key:str):
 merged={}
 for row in rows:
  for item in row.get(key) or []:
   if isinstance(item,dict) and item.get("name"):
    name=str(item["name"]);current=merged.setdefault(name,{**item,"sourceSegmentOrders":[]});current["sourceSegmentOrders"].append(row.get("sourceSegmentOrder"))
 return list(merged.values())
def _role_dialogue_examples(snapshot:dict,name:str,limit:int=8):
 """按来源片段汇总角色原文短对白，供角色对话时挑选少量口吻参考。"""
 examples=[];seen=set()
 for chapter in snapshot.get("chapterExtractions") or []:
  order=chapter.get("sourceSegmentOrder")
  for character in chapter.get("characters") or []:
   if not isinstance(character,dict) or str(character.get("name") or "")!=name:continue
   for row in character.get("dialogues") or []:
    if not isinstance(row,dict):continue
    text=str(row.get("text") or "").strip()
    if not text or text in seen:continue
    seen.add(text);examples.append({"text":text[:80],"scene":str(row.get("scene") or "")[:80],"tone":str(row.get("tone") or "")[:40],"sourceSegmentOrder":order})
    if len(examples)>=limit:return examples
 return examples

def experience_role_cards(snapshot:dict):
 first={}
 for chapter in snapshot.get("chapterExtractions") or []:
  for character in chapter.get("characters") or []:
   if isinstance(character,dict) and character.get("name"):first.setdefault(str(character["name"]),character)
 cards=[]
 for row in snapshot.get("extractedCharacters") or []:
  if not isinstance(row,dict) or not row.get("name"):continue
  attributes=dict(row.get("attributes") or {}) if isinstance(row.get("attributes"),dict) else {}
  initial=first.get(str(row["name"]),{})
  initial_attributes=initial.get("attributes") if isinstance(initial.get("attributes"),dict) else {}
  name=str(row["name"])
  cards.append({"name":name,"identity":str(attributes.get("identity") or attributes.get("身份") or ""),"affiliation":str(attributes.get("affiliation") or attributes.get("所属势力") or attributes.get("势力") or ""),"ability":str(attributes.get("ability") or attributes.get("能力") or attributes.get("实力") or attributes.get("修为") or ""),"appearance":str(row.get("appearance") or initial.get("appearance") or ""),"currentState":str(initial_attributes.get("currentState") or initial_attributes.get("current_state") or initial_attributes.get("当前状态") or ""),"attributes":attributes,"sourceSegmentOrders":row.get("sourceSegmentOrders") or [],"dialogueExamples":_role_dialogue_examples(snapshot,name),"roleMode":"replacement"})
 return cards
async def build_experience_snapshot(db:Session,work:Work,segments:list[SourceSegment],progress=None):
 # 兼容缓存字段上线前已经成功生成的副本：首次再次使用时，把其章节结果回填到资料片段。
 previous={}
 for script in db.query(ExperienceScript).filter(ExperienceScript.work_id==work.id,ExperienceScript.status=="ready").order_by(ExperienceScript.created_at.desc()).all():
  for chapter in (script.snapshot or {}).get("chapterExtractions") or []:
   if isinstance(chapter,dict) and isinstance(chapter.get("sourceSegmentOrder"),int):previous.setdefault(chapter["sourceSegmentOrder"],chapter)
 chapters=[]
 for index,segment in enumerate(segments,1):
  if not segment.experience_extraction and segment.sequence in previous:
   segment.experience_extraction={key:value for key,value in previous[segment.sequence].items() if key not in {"sourceSegmentOrder","chapterTitle"}}
   db.commit()
  chapters.append(await extract_experience_chapter(db,segment))
  if progress:await progress(index,"chapter_extraction")
 events=[{**item,"sourceSegmentOrder":row["sourceSegmentOrder"]} for row in chapters for item in row.get("events") or [] if isinstance(item,dict)]
 relations=[{**item,"sourceSegmentOrder":row["sourceSegmentOrder"]} for row in chapters for item in row.get("relations") or [] if isinstance(item,dict)]
 conflicts=[{**item,"sourceSegmentOrder":row["sourceSegmentOrder"]} for row in chapters for item in row.get("conflicts") or [] if isinstance(item,dict)]
 scenario_input={"startSourceSegment":segments[0].sequence,"endSourceSegment":segments[-1].sequence,"chapterExtractions":chapters,"extractedCharacters":_merge_named(chapters,"characters"),"factions":_merge_named(chapters,"factions"),"locations":_merge_named(chapters,"locations"),"entities":_merge_named(chapters,"entities"),"events":events,"relations":relations,"conflicts":conflicts}
 if progress:await progress(len(segments),"scenario_analysis")
 analysis=await _json_completion(db,render_scenario_initial_context_analysis_prompt(segments[0].sequence,segments[-1].sequence,json.dumps(scenario_input,ensure_ascii=False,separators=(",",":"))),stage=f"experience_scenario_analysis:{segments[0].sequence}-{segments[-1].sequence}")
 questions=analysis.get("historical_questions",[]) if isinstance(analysis.get("historical_questions"),list) else []
 resolved=[{**question,"status":"unresolved","accumulated_answer":"","remaining_need":"","evidence_chapters":[]} for question in questions[:8] if isinstance(question,dict) and question.get("id") and question.get("question")]
 history_rows=db.query(SourceSegment).filter(SourceSegment.work_id==work.id,SourceSegment.sequence<segments[0].sequence).order_by(SourceSegment.sequence.desc()).all()
 if progress:await progress(len(segments),"historical_backtracking")
 for row in history_rows:
  active=[question for question in resolved if question.get("status")!="resolved"]
  if not active:break
  answer=await _json_completion(db,render_historical_question_resolver_prompt(json.dumps(active,ensure_ascii=False,separators=(",",":")),row.sequence,row.content[:18000]),stage=f"experience_historical_backtracking:{row.sequence}")
  by_id={str(item.get("id")):item for item in answer.get("question_results",[]) if isinstance(item,dict)}
  for question in active:
   item=by_id.get(str(question["id"]))
   if not item:continue
   status=item.get("status")
   if status in {"resolved","partial","unresolved"}:question["status"]=status
   delta=str(item.get("answer_delta") or "").strip()
   if delta:question["accumulated_answer"]="；".join(filter(None,[str(question.get("accumulated_answer") or ""),delta]))
   question["remaining_need"]=str(item.get("remaining_need") or question.get("remaining_need") or "")
   if item.get("evidence"):question["evidence_chapters"].append({"sequence":row.sequence,"evidence":item["evidence"]})
 if progress:await progress(len(segments),"historical_backtracking")
 result={"mode":"experience_snapshot","startSourceSegment":segments[0].sequence,"endSourceSegment":segments[-1].sequence,"chapterRefs":[{"id":x.id,"sequence":x.sequence,"title":x.title} for x in segments],**scenario_input,"scenarioAnalysis":analysis,"confirmedPreload":analysis.get("confirmed_preload",[]),"historicalQuestions":resolved,"historicalBacktracking":{"searchedSegments":[x.sequence for x in history_rows]}}
 result["roleCards"]=experience_role_cards(result)
 return result
async def extract_character_names(db:Session,segments:list[SourceSegment]):
 text="\n\n".join(f"{x.title}\n{x.content}" for x in segments)[:40000];config=db.get(LLMConfig,1)
 if config and config.api_key:
  prompt="从以下小说或影视资料中抽取适合作为玩家身份的已命名角色。仅返回 JSON 字符串数组，例如 [\"萧炎\",\"药老\"]；最多 20 个；不含旁白、路人、你、我、他等泛称，也不要解释。\n\n"+text
  client=_llm_client(config)
  try:
   _log_llm_request("role_candidate_extraction",config,prompt,.1)
   reply=await client.chat.completions.create(model=config.model,messages=[{"role":"user","content":prompt}],temperature=.1,**_model_request_options(config))
   raw=(reply.choices[0].message.content or "").strip();_log_llm_response("role_candidate_extraction",config,raw);match=re.search(r"\[[\s\S]*\]",raw);names=json.loads(match.group(0) if match else raw)
   if isinstance(names,list):
    cleaned=[]
    for name in names:
     value=str(name).strip()
     if 1<len(value)<=20 and value not in cleaned:cleaned.append(value)
    if cleaned:return cleaned[:20]
  except Exception:logger.exception("LLM_REQUEST_FAILED stage=role_candidate_extraction model=%s",config.model)
  finally:await client.close()
 patterns=[r"([\u4e00-\u9fff]{2,4})[：:]",r"([\u4e00-\u9fff]{2,4})(?:说道|问道|笑道|喊道|答道)",r"(?:角色|人物)[：:]?\s*([\u4e00-\u9fff]{2,4})"]
 names=[]
 for pattern in patterns:
  for value in re.findall(pattern,text):
   if value not in {"这个","那里","他们","我们","自己","已经","不会","什么","一个","不是"} and value not in names:names.append(value)
 return names[:20]
async def _experience_scene_prompt(db:Session,script:ExperienceScript,history:list[dict],message:str,identity:str,mood_states:list[dict]):
 snap=script.snapshot or {}
 role_card=next((row for row in snap.get("roleCards",[]) if isinstance(row,dict) and row.get("name")==identity),{})
 context={"scenario":(snap.get("scenarioAnalysis") or {}).get("scenario",{}),"confirmedPreload":snap.get("confirmedPreload",[]),"events":snap.get("events",[]),"relations":snap.get("relations",[]),"conflicts":snap.get("conflicts",[]),"historicalQuestions":snap.get("historicalQuestions",[]),"roleCard":role_card}
 recent="\n".join(f"{'玩家' if x.get('role')=='user' else '叙事者'}：{x.get('content','')}" for x in history[-10:])
 knowledge=await retrieve_prior_knowledge(db,script,message or f"{identity} 副本开始前的经历、关系与处境",identity)
 first_excerpt=str(knowledge[0]["content"] if knowledge else "")[:1000]
 return render_experience_scene_prompt(
  role_name=identity,
  role_card_json=json.dumps(role_card,ensure_ascii=False,separators=(",",":")),
  scenario_context_json=json.dumps(context,ensure_ascii=False,separators=(",",":"))[:18000],
  historical_questions_json=json.dumps(context["historicalQuestions"],ensure_ascii=False,separators=(",",":")),
  ongoing_context_text=f"副本关联原文依据（仅作事实依据，不得提前叙述未发生情节）：\n{_retrieved_knowledge_lines(knowledge)}\n\n会话：\n{recent or '（尚未开始）'}",
  role_instruction=f"玩家本轮输入：{message or '生成副本开场'}",
  first_appearance_excerpt=first_excerpt,
 )+render_experience_mood_protocol(mood_states)

async def narrate(db:Session,script:ExperienceScript,history:list[dict],message:str|None=None,player_identity:str="",mood_states:list[dict]|None=None):
 snap=script.snapshot or {};config=db.get(LLMConfig,1);identity=player_identity or snap.get("playerIdentity", "你")
 if snap.get("mode")=="experience_snapshot":
  _require_narration_config(config)
  prompt=await _experience_scene_prompt(db,script,history,message or "",identity,mood_states or [])
  return await _narration_completion(config,prompt,.35,"experience_narration")
 _require_narration_config(config)
 recent="\n".join(f"{'玩家' if x.get('role')=='user' else '叙事者'}：{x.get('content','')}" for x in history[-12:]);ctx=str(snap.get("sourceText") or snap.get("openingScene") or snap.get("world") or "")[:18000]
 prompt=f"你是私有互动故事叙事者。玩家身份：{identity}，视角：{script.perspective}。背景：{ctx}\n会话：{recent}\n玩家行动：{message or '生成开场'}\n中文沉浸式叙事；不复述长段来源文本，不替玩家决定或发言，结尾留出行动空间。"
 return await _narration_completion(config,prompt,.8,"original_story_narration")
async def narrate_stream(db:Session,script:ExperienceScript,history:list[dict],message:str,player_identity:str="",mood_states:list[dict]|None=None):
 snap=script.snapshot or {};config=db.get(LLMConfig,1);identity=player_identity or snap.get("playerIdentity", "你")
 if snap.get("mode")=="experience_snapshot":
  _require_narration_config(config)
  prompt=await _experience_scene_prompt(db,script,history,message,identity,mood_states or [])
  async for chunk in _narration_stream(config,prompt,.35,"experience_narration_stream"):yield chunk,config.model
  return
 _require_narration_config(config)
 recent="\n".join(f"{'玩家' if x.get('role')=='user' else '叙事者'}：{x.get('content','')}" for x in history[-12:]);ctx=str(snap.get("sourceText") or snap.get("openingScene") or snap.get("world") or "")[:18000]
 prompt=f"你是私有互动故事叙事者。玩家身份：{identity}，视角：{script.perspective}。背景：{ctx}\n会话：{recent}\n玩家行动：{message}\n中文沉浸式叙事；不复述长段来源文本，不替玩家决定或发言，结尾留出行动空间。{render_experience_mood_protocol(mood_states or [])}"
 async for chunk in _narration_stream(config,prompt,.8,"original_story_narration_stream"):yield chunk,config.model

ROLE_CHAT_CONTEXT_TURNS=15
ROLE_CHAT_SUMMARY_TURNS=10

def _role_chat_recent_text(history:list[dict], role_name:str, message:str, summary_cursor:int=0) -> str:
 """渲染本轮之前的对话；当前用户消息由 Prompt 的“本轮用户消息”单独注入。"""
 rows=list(history[max(summary_cursor,0):])
 if rows and rows[-1].get("role")=="user" and str(rows[-1].get("content") or "").strip()==str(message or "").strip():
  rows=rows[:-1]
 def render(row):
  speaker="用户" if row.get("role")=="user" else role_name
  sticker=f"\n[表情包:{str(row.get('stickerType') or '').strip()}]" if row.get("role")=="assistant" and row.get("sendSticker") and str(row.get("stickerType") or "").strip() else ""
  return f"{speaker}：{row.get('content','')}{sticker}"
 return "\n".join(render(row) for row in rows[-ROLE_CHAT_CONTEXT_TURNS*2:])

async def work_role_chat_reply(db:Session,work:Work,card,history:list[dict],message:str,memory_summary:str="",summary_cursor:int=0,user_setting:str=""):
 """小说角色的同步完整回复；提示词和 RAG 逻辑与旧流式实现保持一致。"""
 config=db.get(LLMConfig,1);_require_narration_config(config)
 player=db.get(UserProfile,1)
 profile={"name":card.name,"aliases":card.aliases or [],"identity":card.identity,"personality":card.personality,"speechStyle":card.speech_style,"appearance":card.appearance,"background":card.background,"materialMemory":card.material_memory or "","memoryChapter":card.memory_chapter}
 player_profile={"identity":player.identity,"gender":player.gender,"age":player.age,"description":player.description,"chatSetting":user_setting} if player else {"chatSetting":user_setting}
 recent=_role_chat_recent_text(history,card.name,message,summary_cursor)
 rag_query=f"角色：{card.name}\n上下文：\n{recent or '（无）'}\n本轮问题：{message}"
 logger.info("ROLE_CHAT_RAG_REQUEST_BEGIN\nwork_id: %s\nrole: %s\nmemory_chapter: %s\nquery:\n%s\nROLE_CHAT_RAG_REQUEST_END",work.id,card.name,card.memory_chapter,rag_query)
 knowledge=await retrieve_work_role_knowledge(db,work,card.memory_chapter,rag_query,card.name)
 logger.info("ROLE_CHAT_RAG_RESPONSE_BEGIN\nwork_id: %s\nrole: %s\nhits:\n%s\nROLE_CHAT_RAG_RESPONSE_END",work.id,card.name,json.dumps(knowledge,ensure_ascii=False,indent=2))
 prompt=render_role_card_chat_prompt(role_name=card.name,profile_json=json.dumps(profile,ensure_ascii=False),player_profile_json=json.dumps(player_profile,ensure_ascii=False),world_json=json.dumps(work.settings or {},ensure_ascii=False)[:6000],recent_messages=recent,memory_summary=memory_summary,message=message,mood_states_json="[]",dialogue_examples_json=json.dumps(card.dialogue_examples or [],ensure_ascii=False),player_dialogue_examples_json="[]",retrieved_knowledge_lines=_retrieved_knowledge_lines(knowledge))
 categories=db.query(RoleStickerAsset.category).filter_by(role_id=card.id,enabled=True).distinct().all()
 category_names=[str(row[0]) for row in categories]
 category_descriptions={row.name:row.description for row in db.query(RoleStickerCategory).filter_by(role_id=card.id).all()}
 prompt += """

## 输出格式

请严格只输出 JSON 对象，不要输出 Markdown、解释或代码围栏：
{"replies":["回复片段 1"],"sendSticker":false,"stickerType":null}

`sendSticker` 默认必须为 false。只有本轮情绪或语义确实需要时才设为 true；表情包不是每轮必发。`stickerType` 只能从“当前角色可用的表情包分类”中选择。历史中的 `[表情包:分类名]` 表示上一轮已经发送过，不是本轮必须重复发送。"""
 category_text="、".join(f"{name}（{category_descriptions.get(name,'')}）" if category_descriptions.get(name) else name for name in category_names)
 prompt += "\n当前角色可用的表情包分类：" + (category_text or "无") + "。分类括号内是该分类的使用说明。"
 data=await _json_completion(db,prompt,.75,"work_role_chat")
 replies=data.get("replies") if isinstance(data,dict) else None
 replies=[str(item).strip() for item in replies if str(item).strip()] if isinstance(replies,list) else []
 if not replies:raise RuntimeError("角色回复 JSON 的 replies 不能为空")
 send_sticker=data.get("sendSticker",False) is True or str(data.get("sendSticker","")).strip().lower() in {"true","1","yes","是"}
 sticker_type=str(data.get("stickerType") or "").strip() if send_sticker else None
 if sticker_type not in category_names:sticker_type=None
 return "\n".join(replies),config.model,sticker_type

async def work_role_chat_reply_stream(db:Session,work:Work,card,history:list[dict],message:str,memory_summary:str="",summary_cursor:int=0,user_setting:str=""):
 config=db.get(LLMConfig,1);_require_narration_config(config)
 player=db.get(UserProfile,1)
 material_role=card.source_kind=="material"
 profile={"name":card.name,"aliases":card.aliases or [],"identity":card.identity,"personality":card.personality,"speechStyle":card.speech_style,"appearance":card.appearance,"background":card.background,"materialMemory":card.material_memory or "","memoryChapter":card.memory_chapter}
 player_profile={"identity":player.identity,"gender":player.gender,"age":player.age,"description":player.description,"chatSetting":user_setting} if player else {"chatSetting":user_setting}
 player_dialogue_examples=[]
 if material_role:
  known_names,player_dialogue_examples=_material_chat_context(db,card,card.name)
  player_profile={"canonicalName":"","knownNames":known_names,"identity":player.identity if player else "","gender":player.gender if player else "","age":player.age if player else "","description":player.description if player else "","chatSetting":user_setting}
 recent=_role_chat_recent_text(history,card.name,message,summary_cursor)
 knowledge=[]
 if not material_role:
  rag_query=f"角色：{card.name}\n上下文：\n{recent or '（无）'}\n本轮问题：{message}"
  logger.info("ROLE_CHAT_RAG_REQUEST_BEGIN\nwork_id: %s\nrole: %s\nmemory_chapter: %s\nquery:\n%s\nROLE_CHAT_RAG_REQUEST_END",work.id,card.name,card.memory_chapter,rag_query)
  knowledge=await retrieve_work_role_knowledge(db,work,card.memory_chapter,rag_query,card.name)
  logger.info("ROLE_CHAT_RAG_RESPONSE_BEGIN\nwork_id: %s\nrole: %s\nhits:\n%s\nROLE_CHAT_RAG_RESPONSE_END",work.id,card.name,json.dumps(knowledge,ensure_ascii=False,indent=2))
 prompt=render_role_card_chat_prompt(role_name=card.name,profile_json=json.dumps(profile,ensure_ascii=False),player_profile_json=json.dumps(player_profile,ensure_ascii=False),world_json=json.dumps(work.settings or {},ensure_ascii=False)[:6000],recent_messages=recent,memory_summary=memory_summary,message=message,mood_states_json="[]",dialogue_examples_json=json.dumps([] if material_role else (card.dialogue_examples or []),ensure_ascii=False),player_dialogue_examples_json=json.dumps(player_dialogue_examples,ensure_ascii=False),retrieved_knowledge_lines=_retrieved_knowledge_lines(knowledge) if not material_role else "- （这是用户确认的私人素材角色。不得杜撰素材之外的共同经历或事实。）")
 async for chunk in _narration_stream(config,prompt,.75,"role_material_chat_stream" if material_role else "work_role_chat_stream",private=material_role):yield chunk,config.model

async def work_role_material_chat_reply(db:Session,work:Work,card,history:list[dict],message:str,memory_summary:str="",summary_cursor:int=0,user_setting:str=""):
 """私人素材角色返回 1—3 条可分段展示的完整回复，不使用 token 流。"""
 config=db.get(LLMConfig,1);_require_narration_config(config)
 player=db.get(UserProfile,1)
 profile={"name":card.name,"aliases":card.aliases or [],"identity":card.identity,"personality":card.personality,"speechStyle":card.speech_style,"appearance":card.appearance,"background":card.background,"materialMemory":card.material_memory or "","memoryChapter":card.memory_chapter}
 recent=_role_chat_recent_text(history,card.name,message,summary_cursor)
 known_names,player_dialogue_examples=await retrieve_material_dialogue_examples(db,card,card.name,recent,message)
 player_profile={"canonicalName":"","knownNames":known_names,"identity":player.identity if player else "","gender":player.gender if player else "","age":player.age if player else "","description":player.description if player else "","chatSetting":user_setting}
 prompt=render_role_card_chat_prompt(role_name=card.name,profile_json=json.dumps(profile,ensure_ascii=False),player_profile_json=json.dumps(player_profile,ensure_ascii=False),world_json=json.dumps(work.settings or {},ensure_ascii=False)[:6000],recent_messages=recent,memory_summary=memory_summary,message=message,mood_states_json="[]",dialogue_examples_json=json.dumps([],ensure_ascii=False),player_dialogue_examples_json=json.dumps(player_dialogue_examples,ensure_ascii=False),retrieved_knowledge_lines="- （这是用户确认的私人素材角色。不得杜撰素材之外的共同经历或事实。）")
 prompt += """

## 输出格式

请严格只输出 JSON 对象，不要输出 Markdown、解释或代码围栏：
{"replies":["回复片段 1","回复片段 2"],"sendSticker":false,"stickerType":null}

回复数量必须按本轮消息实际需要决定，输出 1—3 条。简单问候、确认或道谢可以只回复一条；只有第二条确实表达了新的意思，而且角色在这个时候会自然地单独发出来，才拆成两条。不要为了凑句数拆分，也不要把一条完整意思机械拆开。优先回应本轮消息，直接回答已经足够时就停；只有缺失的信息会影响回答且角色确实想知道时才追问。每条都是完整的一句话或短句，不要在片段前添加序号或说话人名称；不要使用客服式冷漠套话，也不要固定先安慰再追问。
中文聊天的句末标点要自然变化，不要让每个片段都机械地以句号、叹号或问号结尾；轻松短句、口语化表达或没说完时可以省略句末标点，也可以用空格或换行体现停顿，但不要为了省略而每条都去掉标点。
 sendSticker 表示是否发送表情包。普通问候和普通回答通常为 false，不要每轮都发送。sendSticker 为 true 时 stickerType 必须从系统提供的分类中选择；系统会从该分类的多张图片中随机选择一张。sendSticker 为 false 时 stickerType 必须为 null。"""
 sticker_categories=[row[0] for row in db.query(RoleStickerAsset.category).filter_by(role_id=card.id,enabled=True).distinct().all()]
 sticker_descriptions={row.name:row.description for row in db.query(RoleStickerCategory).filter_by(role_id=card.id).all()}
 sticker_text="、".join(f"{name}（{sticker_descriptions.get(name,'')}）" if sticker_descriptions.get(name) else name for name in sticker_categories)
 prompt += "\n当前角色可用的表情包分类：" + (sticker_text or "无") + "。分类括号内是该分类的使用说明。"
 data=await private_json_completion(db,prompt,.75,"role_material_chat")
 replies=data.get("replies") if isinstance(data,dict) else None
 replies=[str(item).strip() for item in replies if str(item).strip()] if isinstance(replies,list) else []
 if not 1<=len(replies)<=3:raise RuntimeError("角色回复 JSON 的 replies 必须包含 1—3 条内容")
 send_sticker=data.get("sendSticker",data.get("send_sticker",False)) if isinstance(data,dict) else False
 send_sticker=send_sticker is True or str(send_sticker).strip().lower() in {"true","1","yes","是"}
 sticker_type=str(data.get("stickerType",data.get("sticker_type") or "")).strip() if isinstance(data,dict) else ""
 if send_sticker:
  # 分类由当前角色实际上传的素材决定；不能再把“卖萌”写死，
  # 否则模型返回“得意”等已上传分类时会被错误丢弃。
  if not sticker_type:
   sticker_type="卖萌" if "卖萌" in sticker_categories else None
  elif sticker_type not in sticker_categories:
   sticker_type=None
 if not send_sticker:sticker_type=None
 return replies,config.model,sticker_type

def _select_dialogue_examples(examples:list,limit:int=5):
 """优先覆盖不同来源片段，避免同一场景的对白占满 Prompt。"""
 selected=[];orders=set()
 for row in examples:
  if not isinstance(row,dict) or not row.get("text") or row.get("sourceSegmentOrder") in orders:continue
  selected.append(row);orders.add(row.get("sourceSegmentOrder"))
  if len(selected)>=limit:return selected
 for row in examples:
  if isinstance(row,dict) and row.get("text") and row not in selected:selected.append(row)
  if len(selected)>=limit:break
 return selected

def _completed_role_chat_turns(history:list[dict],cursor:int=0):
 """从未压缩历史中按时间顺序识别成功的“用户消息 + 角色回复”回合。"""
 turns=[];index=max(cursor,0)
 while index+1<len(history):
  user,assistant=history[index],history[index+1]
  if user.get("role")=="user" and assistant.get("role")=="assistant" and assistant.get("content") and assistant.get("status")!="failed":turns.append((user,assistant,index+2))
  index+=2
 return turns

def _format_role_chat_turns(turns:list[tuple[dict,dict,int]],role_name:str):
 """摘要输入保持时间升序，并保留说话者，避免摘要器混淆事实来源。"""
 return "\n\n".join(f"用户：{user.get('content','')}\n{role_name}：{assistant.get('content','')}" for user,assistant,_ in turns)

async def compact_role_chat_memory(db:Session,chat,card):
 """每满 15 个未压缩成功回合，压缩最早 10 回合，完整 history 仍保留给界面展示。"""
 if card.source_kind=="material":return
 while True:
  turns=_completed_role_chat_turns(chat.history or [],chat.summary_cursor or 0)
  if len(turns)<ROLE_CHAT_CONTEXT_TURNS:return
  batch=turns[:ROLE_CHAT_SUMMARY_TURNS]
  config=db.get(LLMConfig,1);_require_narration_config(config)
  prompt=render_role_chat_memory_summary_prompt(previous_summary=chat.memory_summary or "",turns=_format_role_chat_turns(batch,card.name))
  try:
   summary,_=await _narration_completion(config,prompt,.25,"role_card_chat_summary")
  except Exception:
   logger.exception("ROLE_CHAT_SUMMARY_FAILED chat_id=%s",chat.id)
   return
  chat.memory_summary=summary[:800]
  chat.summary_cursor=batch[-1][2]
