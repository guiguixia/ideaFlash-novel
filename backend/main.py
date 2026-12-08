from __future__ import annotations
import asyncio,json,os,re,random,time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
from pathlib import Path
from urllib.parse import unquote
from queue import Empty,Queue
from dotenv import load_dotenv
from fastapi import BackgroundTasks,Depends,FastAPI,File,Form,HTTPException,Response,UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse,FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
import httpx
import models
from emotions import FIXED_EMOTION_META,FIXED_EMOTION_SLOTS,configured_emotion_states,configured_mood_ids,valid_configured_mood
from auth import LOCAL_USER_ID,CurrentUser,get_current_user
from database import Base,SessionLocal,engine,get_db,reset_legacy_schema,run_schema_migrations
from schemas import *
from services import QWEN3_VL_BASE_URL,QWEN3_VL_MODEL,_json_completion,_narration_completion,build_experience_snapshot,build_role_material_embeddings,build_work_rag_index,compact_role_chat_memory,experience_role_cards,generate_role_image,generate_scene_image,narrate,narrate_stream,private_json_completion,recognize_role_material_image,retrieve_work_role_extraction_evidence_by_field,snapshot,split_source_document,work_rag_index_progress,work_role_chat_reply,work_role_chat_reply_stream,work_role_material_chat_reply
from trace import TraceMiddleware,trace_id
from wechat_channel import WeChatChannel
from work_transfer import export_work,import_work,task_data
from prompts.role_chat import render_role_proactive_decision_prompt
from prompts.role_material import render_role_material_draft_prompt,render_role_material_refresh_prompt
from prompts.role_extract import render_work_role_extraction_prompt
load_dotenv(Path(__file__).resolve().parent.parent / ".env")
NOVEL_DATA_DIR=Path(os.getenv("NOVEL_DATA_DIR") or Path(__file__).resolve().parent / "data")
ROLE_ASSET_DIR=NOVEL_DATA_DIR / "role-cards";ROLE_ASSET_DIR.mkdir(parents=True,exist_ok=True)
ROLE_STICKER_DIR=NOVEL_DATA_DIR / "role-stickers";ROLE_STICKER_DIR.mkdir(parents=True,exist_ok=True)
SCENE_ASSET_DIR=NOVEL_DATA_DIR / "scene-images";SCENE_ASSET_DIR.mkdir(parents=True,exist_ok=True)
TRANSFER_DIR=NOVEL_DATA_DIR / "transfers";TRANSFER_DIR.mkdir(parents=True,exist_ok=True)
GOJO_STICKER_ROOT=Path(__file__).resolve().parent.parent / "data" / "gojo-expressions"
GOJO_STICKER_ROOT.mkdir(parents=True,exist_ok=True)
# “卖萌”是模型可返回的内容类型，不限制具体图片格式；素材池可以同时包含
# PNG/JPG/WebP 与 GIF，微信统一按独立图片消息发送。
STICKER_TYPE_DIRS={"卖萌": ("单图贴纸", "动图")}
STICKER_CATEGORIES={"卖萌":"撒娇、装可爱、求关注","开心":"高兴、满意、轻松","得意":"自信、炫耀、胜券在握","嘲讽":"调侃、戏弄、腹黑","疑惑":"不理解、困惑、发懵","无语":"嫌弃、沉默、懒得解释","震惊":"意外、惊讶、难以置信","生气":"不爽、警告、认真起来","低落":"失落、疲惫、难过","安慰":"关心、安慰、哄人","鼓励":"加油、支持、打气","问候":"早安、晚安、欢迎、回应日常问候","感谢":"谢谢、收到、认可","庆祝":"恭喜、完成、开心庆祝"}
DEFAULT_COMMUNITY_QR_IMAGE_URL="https://ideaflash-releases.oss-cn-shanghai.aliyuncs.com/story/image/public/ideaFlash-%E5%89%A7%E6%9C%AC%E5%88%B7%E8%AE%A8%E8%AE%BA%E7%BE%A4.png"
# 导入资料的副本构建会连续调用很多次模型；它与用户正在进行的体验必须隔离，
# 否则多个构建任务会占满线程，使新开场或对话只能无期限排队。
LLM_BUILD_WORKERS=ThreadPoolExecutor(max_workers=1,thread_name_prefix="story-build-llm")
LLM_INTERACTIVE_WORKERS=ThreadPoolExecutor(max_workers=2,thread_name_prefix="story-interactive-llm")
# 文件打包与恢复涉及磁盘压缩、解压和大量数据库写入；独立队列保证不会占用
# 剧情生成或角色对话的工作线程，更不会阻塞 API 主线程。
TRANSFER_WORKERS=ThreadPoolExecutor(max_workers=1,thread_name_prefix="work-transfer")
reset_legacy_schema();Base.metadata.create_all(engine);run_schema_migrations()
def purge_persisted_role_material_images():
 """角色素材库只保存识别后的对话，清理旧版本遗留的原始截图。"""
 db=SessionLocal()
 try:
  for row in db.query(models.RoleMaterialImage).filter(models.RoleMaterialImage.file_path!="").all():
   path=NOVEL_DATA_DIR / "role-materials" / row.file_path
   if path.is_file():path.unlink()
   row.file_path="";row.sha256="";row.raw_recognition={}
  db.commit()
 finally:db.close()
purge_persisted_role_material_images()
def purge_material_role_dialogue_summaries():
 db=SessionLocal()
 try:
  rows=db.query(models.WorkRole).filter_by(source_kind="material").filter(models.WorkRole.dialogue_examples.is_not(None)).all()
  changed=False
  for row in rows:
   if row.dialogue_examples:
    row.dialogue_examples=[];changed=True
  if changed:db.commit()
 finally:db.close()
purge_material_role_dialogue_summaries()
def recover_interrupted_experience_builds():
 db=SessionLocal()
 try:
  runs=db.query(models.ExperienceBuildRun).filter(models.ExperienceBuildRun.status.in_(("queued","running"))).all()
  for run in runs:
   run.status,run.stage,run.error="failed","failed","构建被服务重启中断，请重新生成体验副本"
   script=db.get(models.ExperienceScript,run.script_id)
   if script and script.status in {"queued","building"}:script.status="failed"
  if runs:db.commit()
 finally:db.close()
recover_interrupted_experience_builds()
def recover_interrupted_transfer_tasks():
 db=SessionLocal()
 try:
  rows=db.query(models.WorkTransferTask).filter(models.WorkTransferTask.status.in_(("queued","running"))).all()
  for row in rows:row.status,row.stage,row.error="failed","失败","任务被服务重启中断，请重新发起"
  if rows:db.commit()
 finally:db.close()
recover_interrupted_transfer_tasks()
def recover_interrupted_work_role_extractions():
 db=SessionLocal()
 try:
  rows=db.query(models.WorkRole).filter(models.WorkRole.extraction_status.in_(("queued","running"))).all()
  for row in rows:
   row.extraction_status="failed";row.extraction_stage="failed";row.extraction_error="角色卡提取被服务重启中断，请点击重试"
  if rows:db.commit()
 finally:db.close()
recover_interrupted_work_role_extractions()
app=FastAPI(title="Story Experience API",version="1.0.0");app.add_middleware(TraceMiddleware);app.add_middleware(CORSMiddleware,allow_origins=["http://127.0.0.1:5179","http://localhost:5179","null"],allow_credentials=True,allow_methods=["*"],allow_headers=["*"]);app.mount("/uploads/role-cards",StaticFiles(directory=str(ROLE_ASSET_DIR)),name="role-card-assets");app.mount("/uploads/role-stickers",StaticFiles(directory=str(ROLE_STICKER_DIR)),name="role-sticker-assets");app.mount("/uploads/scene-images",StaticFiles(directory=str(SCENE_ASSET_DIR)),name="scene-image-assets");app.mount("/uploads/transfers",StaticFiles(directory=str(TRANSFER_DIR)),name="transfer-assets");app.mount("/uploads/gojo-stickers",StaticFiles(directory=str(GOJO_STICKER_ROOT)),name="gojo-sticker-assets")
def out(data=None,msg="ok"):return {"code":0,"data":data,"msg":msg,"traceId":trace_id()}
def lst(data,msg="ok"):return {"code":0,"list":data,"msg":msg,"traceId":trace_id()}
def wd(w,counts=None):
 c=counts or {};return {"id":w.id,"title":w.title,"workType":w.work_type,"summary":w.summary,"settings":w.settings or {},"status":w.status,"privacy":"owner_only","sourceSegmentCount":c.get("segments",0),"scriptCount":c.get("scripts",0),"ragIndex":{"status":w.rag_status,"processed":w.rag_processed,"total":w.rag_total,"error":w.rag_error},"createdAt":w.created_at.isoformat() if w.created_at else None}
def sd(s,n=0):return {"id":s.id,"title":s.title,"sourceStart":s.source_start,"sourceEnd":s.source_end,"playerIdentity":s.player_identity,"characters":[str(row.get("name")) for row in (s.snapshot or {}).get("extractedCharacters",[]) if isinstance(row,dict) and row.get("name")],"perspective":s.perspective,"version":s.version,"status":s.status,"sessionCount":n}
def sess(x,full=False):
 d={"id":x.id,"scriptId":x.script_id,"title":x.title,"status":x.status,"turn":x.turn,"state":x.state or {},"createdAt":x.created_at.isoformat() if x.created_at else None,"updatedAt":x.updated_at.isoformat() if x.updated_at else None}
 if full:d["history"]=x.history or []
 return d
EMOTION_SLOTS=FIXED_EMOTION_SLOTS
DEFAULT_EMOTION_DESCRIPTIONS={slot:meta[1] for slot,meta in FIXED_EMOTION_META.items()}
MOOD_TAG_RE=re.compile(r"^\s*\[mood:([a-z][a-z0-9_-]{0,63})\]\s*$")
MOOD_TAG_PREFIX_RE=re.compile(r"^\s*\[mood:([a-z][a-z0-9_-]{0,63})\]\s*")
CHOICES_START="[choices]"
CHOICES_BLOCK_RE=re.compile(r"\[choices\]\s*(.*?)\s*\[/choices\]\s*$",re.S)
SCENE_BLOCK_LINE_RE=re.compile(r"^\s*\[(narration|dialogue:([^\]\n]{1,80}))\]\s*(.*?)\s*$")
def parse_story_suggestions(block:str):
 choices=[]
 for line in block.splitlines():
  value=re.sub(r"^\s*[-*]\s*", "", line).strip()
  if value and value not in choices:choices.append(value[:80])
 return choices[:4]
def parse_story_block_line(line:str):
 """将模型的单行剧情协议转成可持久化块；旧模型的纯文本降级为旁白。"""
 text=line.strip()
 if not text:return None
 match=SCENE_BLOCK_LINE_RE.match(text)
 if not match:return {"type":"narration","content":text}
 content=match.group(3).strip()
 if not content:return None
 speaker=(match.group(2) or "").strip()
 return {"type":"dialogue","speaker":speaker,"content":content} if speaker else {"type":"narration","content":content}
def story_block_text(block:dict):
 return f"{block['speaker']}：{block['content']}" if block.get("type")=="dialogue" else str(block.get("content") or "")
def parse_story_blocks(content:str):
 blocks=[]
 for line in content.splitlines():
  block=parse_story_block_line(line)
  if block:blocks.append(block)
 if not blocks and content.strip():blocks=[{"type":"narration","content":content.strip()}]
 return blocks,"\n\n".join(story_block_text(block) for block in blocks)
def normalize_story_reply(raw:str):
 """用于非流式开场：去除协议文本，同时保留结构化剧情与推进建议。"""
 text=str(raw or "").strip();mood="default"
 first,separator,remainder=text.partition("\n")
 match=MOOD_TAG_RE.match(first)
 if match:mood=match.group(1);text=remainder.strip()
 choices=[];choice_match=CHOICES_BLOCK_RE.search(text)
 if choice_match:
  choices=parse_story_suggestions(choice_match.group(1));text=text[:choice_match.start()].rstrip()
 elif CHOICES_START in text:
  # 部分模型会漏掉结束标记 [/choices]。开场不能因此把协议原文展示给用户；
  # 将 choices 起始标记之后的内容按建议解析，并保留此前的剧情正文。
  choice_start=text.find(CHOICES_START);choices=parse_story_suggestions(text[choice_start+len(CHOICES_START):]);text=text[:choice_start].rstrip()
 blocks,content=parse_story_blocks(text)
 return content,blocks,mood,choices
def custom_emotions(card):return [item for item in (card.custom_emotions or []) if isinstance(item,dict) and item.get("id")]
def emotion_descriptions(card):
 saved=card.emotion_descriptions or {}
 return {slot:str(saved.get(slot) or (card.appearance if slot=="default" and card.appearance else DEFAULT_EMOTION_DESCRIPTIONS[slot])) for slot in EMOTION_SLOTS}
def mood_ids(card):return configured_mood_ids(card)
def valid_mood(card,value):return valid_configured_mood(card,value)
def normalize_role_chat_history(history):
 cleaned=[]
 for row in history or []:
  item=dict(row);match=MOOD_TAG_PREFIX_RE.match(str(item.get("content") or "")) if item.get("role")=="assistant" else None
  if match:
   item["content"]=str(item.get("content") or "")[match.end():]
   if not item.get("mood") or item.get("mood")=="default":item["mood"]=match.group(1)
  cleaned.append(item)
 return cleaned
def role_chat_message(role:str,content:str,**fields):
 return {"role":role,"content":content,"createdAt":datetime.now(timezone.utc).isoformat(),**fields}
def role_card(row):
 def image_url(path):
  asset=ROLE_ASSET_DIR/path
  version=asset.stat().st_mtime_ns if asset.exists() else 0
  return f"/uploads/role-cards/{path}?v={version}"
 images={slot:image_url(path) for slot,path in (row.emotion_images or {}).items() if slot in EMOTION_SLOTS and path}
 if row.image_path:images["default"]=image_url(row.image_path)
 custom=[{"id":str(item["id"]),"name":str(item.get("name") or "自定义状态"),"description":str(item.get("description") or ""),"imageUrl":image_url(item["image_path"]) if item.get("image_path") else ""} for item in custom_emotions(row)]
 return {"id":row.id,"scriptId":row.script_id,"name":row.name,"identity":row.identity,"personality":row.personality,"appearance":row.appearance,"background":row.background,"currentState":row.current_state,"attributes":row.attributes or {},"sourceSegmentOrders":row.source_segment_orders or [],"dialogueExamples":row.dialogue_examples or [],"imageUrl":images.get("default",""),"emotionImages":images,"emotionDescriptions":emotion_descriptions(row),"customEmotions":custom,"availableEmotions":configured_emotion_states(row),"roleMode":"replacement"}
def role_conversation(chat,full=False,db=None):
 d={"id":chat.id,"title":getattr(chat,"title","") or "唯一会话","userSetting":chat.user_setting or "","turn":chat.turn,"createdAt":chat.created_at.isoformat() if chat.created_at else None,"updatedAt":chat.updated_at.isoformat() if chat.updated_at else None}
 if full:
  history=normalize_role_chat_history(chat.history)
  if db:
   for item in history:
    if item.get("role")=="assistant" and item.get("sendSticker") and item.get("stickerType") and not item.get("stickerUrl"):
     sticker_type,sticker_url=_material_sticker(item["stickerType"],db=db,role_id=chat.role_id)
     item["stickerType"],item["stickerUrl"]=sticker_type,sticker_url
  d["history"]=history
 return d

def _material_sticker(sticker_type,role_name=None,extension=None,db=None,role_id=None):
 """按模型返回的类型选择素材表情；未知类型一律不发送。"""
 requested_type=str(sticker_type or "").strip()
 if db and role_id and requested_type:
  rows=db.query(models.RoleStickerAsset).filter_by(role_id=role_id,category=requested_type,enabled=True).all()
  if not rows:return None,None
  selected=random.choice(rows)
  return selected.category,f"/uploads/role-stickers/{selected.file_path}"
 if role_name and role_name not in {"五条悟","五条 悟","Gojo Satoru","Satoru Gojo"}:return None,None
 sticker_dirs=STICKER_TYPE_DIRS.get(str(sticker_type or "").strip())
 if not sticker_dirs:return None,None
 if isinstance(sticker_dirs,str):sticker_dirs=(sticker_dirs,)
 files=[]
 for sticker_dir_name in sticker_dirs:
  sticker_dir=GOJO_STICKER_ROOT / sticker_dir_name
  if sticker_dir.is_dir():
   files.extend(path for path in sticker_dir.iterdir() if path.is_file() and path.suffix.lower() in ({str(extension).lower()} if extension else {".png",".jpg",".jpeg",".webp",".gif"}))
 files=sorted(files)
 if not files:return None,None
 selected=random.choice(files)
 return str(sticker_type).strip(),f"/uploads/gojo-stickers/{selected.relative_to(GOJO_STICKER_ROOT).as_posix()}"

def _sticker_file_from_url(url):
 """将内部贴纸 URL 安全映射回本地文件，供微信 SDK 上传。"""
 value=str(url or "").split("?",1)[0]
 for prefix,root in (("/uploads/gojo-stickers/",GOJO_STICKER_ROOT),("/uploads/role-stickers/",ROLE_STICKER_DIR)):
  if not value.startswith(prefix):continue
  candidate=(root / unquote(value[len(prefix):])).resolve()
  try:candidate.relative_to(root.resolve())
  except ValueError:return None
  return candidate if candidate.is_file() else None
 return None

def _wechat_role_latest_payload(history,default_text=""):
 """取最近角色文字，并兼容文字后单独追加的图片消息。"""
 rows=list(history or []);latest_index=-1
 for index in range(len(rows)-1,-1,-1):
  if rows[index].get("role")=="assistant" and str(rows[index].get("content") or "").strip():
   latest_index=index;break
 latest=rows[latest_index] if latest_index>=0 else {}
 sticker=next((row for row in reversed(rows[max(latest_index,0):]) if row.get("role")=="assistant" and row.get("sendSticker") and row.get("stickerUrl")),{})
 sticker_file=_sticker_file_from_url(sticker.get("stickerUrl")) if sticker else None
 return str(latest.get("content") or default_text),sticker_file,sticker.get("stickerType")

def _wechat_role_reply_parts(history):
 """取本轮用户消息之后的全部助手消息，保留模型 replies 的分句边界。"""
 rows=list(history or [])
 last_user_index=max((index for index,item in enumerate(rows) if item.get("role")=="user"),default=-1)
 return [str(item.get("content") or "").strip() for item in rows[last_user_index+1:] if item.get("role")=="assistant" and str(item.get("content") or "").strip()]

def _unpack_material_chat_reply(result):
 """兼容旧的二元返回值，同时支持新的表情类型字段。"""
 if not isinstance(result,(tuple,list)) or len(result)<2:raise RuntimeError("素材角色回复结果格式错误")
 replies,model=result[0],result[1]
 sticker_type=result[2] if len(result)>2 else None
 return replies,model,sticker_type
def role_sticker_categories(db,role):
 rows=db.query(models.RoleStickerAsset).filter_by(role_id=role.id).order_by(models.RoleStickerAsset.category,models.RoleStickerAsset.sort_order,models.RoleStickerAsset.created_at).all()
 custom=db.query(models.RoleStickerCategory).filter_by(role_id=role.id).order_by(models.RoleStickerCategory.created_at).all()
 definitions={name:description for name,description in STICKER_CATEGORIES.items()}
 definitions.update({item.name:item.description for item in custom})
 grouped={name:[] for name in definitions}
 for row in rows:
  grouped.setdefault(row.category,[]).append({"id":row.id,"category":row.category,"originalName":row.original_name,"imageUrl":f"/uploads/role-stickers/{row.file_path}","mimeType":row.mime_type,"enabled":bool(row.enabled)})
 return [{"id":name,"name":name,"description":description,"images":grouped.get(name,[]),"custom":name not in STICKER_CATEGORIES} for name,description in definitions.items()]

def work_role(row,db=None):
 image_url=f"/uploads/role-cards/{row.image_path}?v={(ROLE_ASSET_DIR/row.image_path).stat().st_mtime_ns}" if row.image_path and (ROLE_ASSET_DIR/row.image_path).exists() else ""
 return {"id":row.id,"name":row.name,"aliases":row.aliases or [],"identity":row.identity,"personality":row.personality,"speechStyle":row.speech_style,"appearance":row.appearance,"background":row.background,"memoryChapter":row.memory_chapter,"imageUrl":image_url,"sourceKind":row.source_kind,"isPreset":bool(row.is_preset),"dialogueExamples":row.dialogue_examples or [],"materialDirty":row.material_dirty,"materialSetIds":row.material_set_ids or [],"materialMemory":row.material_memory or "","materialUpdateStatus":row.material_update_status or "idle","materialUpdateError":row.material_update_error or "","extractionStatus":row.extraction_status or "idle","extractionStage":row.extraction_stage or "","extractionError":row.extraction_error or "","stickerCategories":role_sticker_categories(db,row) if db else [],"updatedAt":row.updated_at.isoformat() if row.updated_at else None}
def seed_role_cards(db,work_id,script):
 if db.query(models.ExperienceRoleCard).filter_by(script_id=script.id).count():return
 for source in experience_role_cards(script.snapshot or {}):
  db.add(models.ExperienceRoleCard(work_id=work_id,script_id=script.id,name=source["name"],identity=source.get("identity","") or "",appearance=source.get("appearance","") or "",current_state=source.get("currentState","") or "",attributes=source.get("attributes") or {},source_segment_orders=source.get("sourceSegmentOrders") or [],dialogue_examples=source.get("dialogueExamples") or []))
 db.commit()
def role_card_for_script(db,work,script_id,card_id):
 script=db.query(models.ExperienceScript).filter_by(id=script_id,work_id=work.id).first()
 if not script:raise HTTPException(404,"体验副本不存在")
 card=db.query(models.ExperienceRoleCard).filter_by(id=card_id,script_id=script.id,work_id=work.id).first()
 if not card:raise HTTPException(404,"角色卡不存在")
 return script,card
def owned(db,id,u):
 w=db.query(models.Work).filter_by(id=id,platform_user_id=u.platform_user_id).first()
 if not w:raise HTTPException(404,"作品不存在")
 return w
ROLE_MATERIAL_LIBRARY_TYPE="role_material_library"
GOJO_COLLECTED_DATA_PATH=Path(__file__).resolve().parent.parent / "experiments" / "gojo-collected-data.json"

def _gojo_material_memory(data):
 """将采集资料整理为素材角色长期记忆，不创建作品或分集资料。"""
 lines=["固定能力："+"；".join(str(item) for item in data.get("abilities") or []),f"现状：{data.get('current_status') or ''}"]
 if data.get("timeline"):
  lines.append("时间线（仅用于角色已知背景，不代表封印后的亲历）：")
  lines.extend(f"- {item.get('time','')}: {item.get('event','')}（{item.get('memory','')}）" for item in data["timeline"] if isinstance(item,dict))
 if data.get("dialogue_samples"):
  lines.append("经典台词参考（只用于语气和表达节奏，不机械复读）：")
  lines.extend(f"- {item.get('line','')}（{item.get('use','')}）" for item in data["dialogue_samples"] if isinstance(item,dict))
 if data.get("sources"):
  lines.append("资料来源：")
  lines.extend(f"- {item.get('title','')}: {item.get('url','')}" for item in data["sources"] if isinstance(item,dict))
 return "\n".join(line for line in lines if line.strip())[:12000]

def sync_legacy_gojo_stickers(db,role):
 if role.name not in {"五条悟","五条 悟","Gojo Satoru","Satoru Gojo"}:return
 changed=False
 for category,directories in STICKER_TYPE_DIRS.items():
  for directory in directories:
   source_dir=GOJO_STICKER_ROOT/directory
   if not source_dir.is_dir():continue
   for source in sorted(source_dir.iterdir()):
    if not source.is_file() or source.suffix.lower() not in {".png",".jpg",".jpeg",".webp",".gif"}:continue
    if db.query(models.RoleStickerAsset).filter_by(role_id=role.id,category=category,original_name=source.name).first():continue
    asset=models.RoleStickerAsset(role_id=role.id,category=category,original_name=source.name,mime_type={".jpg":"image/jpeg",".jpeg":"image/jpeg",".png":"image/png",".webp":"image/webp",".gif":"image/gif"}.get(source.suffix.lower(),"image/*"),sort_order=db.query(models.RoleStickerAsset).filter_by(role_id=role.id,category=category).count())
    db.add(asset);db.flush();relative=Path(role.id)/f"legacy-{asset.id}{source.suffix.lower()}";target=ROLE_STICKER_DIR/relative;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(source.read_bytes());asset.file_path=relative.as_posix();changed=True
 if changed:db.commit()

def ensure_gojo_material_role(db,work):
 existing=db.query(models.WorkRole).filter_by(work_id=work.id,name="五条悟").first()
 if existing:
  if not existing.is_preset:
   existing.is_preset=True;db.commit();db.refresh(existing)
  sync_legacy_gojo_stickers(db,existing)
  return existing
 data={}
 if GOJO_COLLECTED_DATA_PATH.is_file():
  try:data=json.loads(GOJO_COLLECTED_DATA_PATH.read_text(encoding="utf-8"))
  except (OSError,ValueError):data={}
 role=models.WorkRole(work_id=work.id,name="五条悟",aliases=data.get("aliases") or ["五条 悟","Gojo Satoru","Satoru Gojo"],identity=str(data.get("identity") or "东京都立咒术高等专门学校教师、特级咒术师，出身五条家。"),personality="\n".join(f"- {item}" for item in data.get("personality") or []),speech_style="\n".join(f"- {item}" for item in data.get("speech_style") or []),background="\n".join(f"- {item}" for item in data.get("background") or []),memory_chapter=0,source_kind="material",is_preset=True,material_memory=_gojo_material_memory(data))
 db.add(role);db.commit();db.refresh(role)
 sync_legacy_gojo_stickers(db,role)
 return role

def role_material_library(db,user):
 work=db.query(models.Work).filter_by(platform_user_id=user.platform_user_id,work_type=ROLE_MATERIAL_LIBRARY_TYPE).first()
 if not work:
  work=models.Work(platform_user_id=user.platform_user_id,title="角色素材库",work_type=ROLE_MATERIAL_LIBRARY_TYPE,summary="仅自己可见的聊天截图与人物素材",settings={"kind":"role_material_library"},status="ready")
  db.add(work);db.commit();db.refresh(work)
 ensure_gojo_material_role(db,work)
 return work
def role_material_image_data(row):
 return {"id":row.id,"sequence":row.sequence,"originalName":row.original_name,"recognitionStatus":row.recognition_status,"recognitionError":row.recognition_error,"createdAt":row.created_at.isoformat() if row.created_at else None}
def role_material_excerpt_data(row):
 return {"id":row.id,"imageId":row.image_id,"sequence":row.sequence,"text":row.text,"observedSpeakerName":row.observed_speaker_name,"side":row.side,"occurredAt":row.occurred_at,"messageType":row.message_type,"uncertain":row.uncertain,"confirmed":row.confirmed}
def role_material_set_data(db,row,full=False):
 images=db.query(models.RoleMaterialImage).filter_by(set_id=row.id).order_by(models.RoleMaterialImage.sequence).all()
 excerpts=db.query(models.RoleMaterialExcerpt).filter_by(set_id=row.id).order_by(models.RoleMaterialExcerpt.image_id,models.RoleMaterialExcerpt.sequence).all()
 speaker_names=[]
 for item in excerpts:
  name=(item.observed_speaker_name or "").strip()
  if name and name not in speaker_names:speaker_names.append(name)
 data={"id":row.id,"name":row.name,"selfSpeakerName":row.self_speaker_name or "","speakerNames":speaker_names,"images":[role_material_image_data(item) for item in images],"updatedAt":row.updated_at.isoformat() if row.updated_at else None}
 if full:data["excerpts"]=[role_material_excerpt_data(item) for item in excerpts]
 return data

def _material_role_batches(rows,role,self_speakers=None):
 self_speakers=self_speakers or {}
 names={str(name).strip().casefold() for name in [role.name,*((role.aliases or []))] if str(name).strip()}
 records=[]
 for index,row in enumerate(rows):
  if (row.observed_speaker_name or "").strip().casefold() not in names:continue
  context=[]
  for neighbor in (rows[index-1] if index else None,rows[index+1] if index+1<len(rows) else None):
   if neighbor and neighbor.image_id==row.image_id and (neighbor.observed_speaker_name or "").strip().casefold() not in names:
    speaker=neighbor.observed_speaker_name or "对方"
    marker=self_speakers.get(neighbor.set_id,"")
    if marker and speaker.strip().casefold()==marker: speaker=f"本人（{speaker}）"
    context.append(f"{speaker}：{neighbor.text}")
  records.append({"target":row.text,"context":"\n".join(context),"time":row.occurred_at or ""})
 batches=[];current=[];current_length=0
 for record in records:
  record_length=len(record.get("target", ""))+len(record.get("context", ""))
  if current and current_length+record_length>1000:
   batches.append(current);current=[];current_length=0
  current.append(record);current_length+=record_length
 if current:batches.append(current)
 return batches

async def run_material_role_refresh(role_id:str):
 db=SessionLocal()
 try:
  role=db.get(models.WorkRole,role_id)
  if not role:return
  role.material_update_status,role.material_update_error="running","";db.commit()
  if not role.material_set_ids:raise RuntimeError("请先关联至少一个素材集")
  rows=db.query(models.RoleMaterialExcerpt).join(models.RoleMaterialImage,models.RoleMaterialExcerpt.image_id==models.RoleMaterialImage.id).filter(models.RoleMaterialExcerpt.set_id.in_(role.material_set_ids)).order_by(models.RoleMaterialImage.sequence,models.RoleMaterialExcerpt.sequence).all()
  material_sets=db.query(models.RoleMaterialSet).filter(models.RoleMaterialSet.id.in_(role.material_set_ids)).all()
  self_speakers={item.id:(item.self_speaker_name or "").strip().casefold() for item in material_sets}
  batches=_material_role_batches(rows,role,self_speakers)
  if not batches:raise RuntimeError("关联素材集里没有匹配该角色名称或别名的发言")
  current={"background":role.background or "","personality":role.personality or "","speechStyle":role.speech_style or "","longTermMemory":role.material_memory or ""}
  for batch in batches:
   data=await private_json_completion(db,render_role_material_refresh_prompt(role.name,role.aliases or [],current,batch),stage="role_material_refresh")
   for key in ("background","personality","speechStyle","longTermMemory"):
    value=str(data.get(key) or "").strip()
    if value:current[key]=value[:1600]
  role.background=current["background"][:1200];role.personality=current["personality"][:800];role.speech_style=current["speechStyle"][:800];role.material_memory=current["longTermMemory"][:2000];role.dialogue_examples=[];role.material_dirty=False;role.material_update_status,role.material_update_error="idle","";db.commit()
 except Exception as exc:
  if 'role' in locals() and role:
   role.material_update_status,role.material_update_error="failed",f"{exc.__class__.__name__}: {exc}"[:500];db.commit()
 finally:db.close()
def material_image_for_library(db,work,image_id):
 image=db.query(models.RoleMaterialImage).join(models.RoleMaterialSet).filter(models.RoleMaterialImage.id==image_id,models.RoleMaterialSet.work_id==work.id).first()
 if not image:raise HTTPException(404,"素材图片不存在")
 return image
def material_excerpt_for_library(db,work,excerpt_id):
 excerpt=db.query(models.RoleMaterialExcerpt).join(models.RoleMaterialSet).filter(models.RoleMaterialExcerpt.id==excerpt_id,models.RoleMaterialSet.work_id==work.id).first()
 if not excerpt:raise HTTPException(404,"素材片段不存在")
 return excerpt
def recognition_times(messages,markers):
 """时间锚点按截图的位置就近分配；模型只负责定位，归属由本地统一处理。"""
 normalized=[]
 for marker in markers or []:
  if not isinstance(marker,dict):continue
  try:after=max(0,min(len(messages),int(marker.get("afterMessage",0))))
  except (TypeError,ValueError):continue
  value=str(marker.get("time") or "").strip()[:80]
  if value:normalized.append((after,value))
 normalized.sort(key=lambda item:item[0]);result=[];current="";index=0
 for position in range(len(messages)):
  while index<len(normalized) and normalized[index][0]<=position:
   current=normalized[index][1];index+=1
  result.append(current)
 return result
def ensure_experience_session_title_available(db,script_id,title,exclude_id=""):
 query=db.query(models.ExperienceSession).filter_by(script_id=script_id,title=title)
 if exclude_id:query=query.filter(models.ExperienceSession.id!=exclude_id)
 if query.first():raise HTTPException(400,"该副本下已存在同名会话，请换一个名称")
async def run_in_interactive_llm_worker(job,*args):
 loop=asyncio.get_running_loop()
 return await loop.run_in_executor(LLM_INTERACTIVE_WORKERS,lambda:asyncio.run(job(*args)))
async def run_in_build_llm_worker(job,*args):
 loop=asyncio.get_running_loop()
 return await loop.run_in_executor(LLM_BUILD_WORKERS,lambda:asyncio.run(job(*args)))
def enqueue_interactive_llm_worker(job,*args):
 return LLM_INTERACTIVE_WORKERS.submit(lambda:asyncio.run(job(*args)))
def enqueue_build_llm_worker(job,*args):
 return LLM_BUILD_WORKERS.submit(lambda:asyncio.run(job(*args)))
async def run_material_embeddings(set_ids:list[str]):
 db=SessionLocal()
 try:await build_role_material_embeddings(db,set_ids)
 finally:db.close()
async def run_experience_build(run_id:str):
 db=SessionLocal()
 try:
  run=db.get(models.ExperienceBuildRun,run_id)
  if not run:return
  script=db.get(models.ExperienceScript,run.script_id);work=db.get(models.Work,run.work_id)
  if not script or not work:return
  run.status,run.stage,script.status="running","chapter_extraction","building";db.commit()
  parts=db.query(models.SourceSegment).filter(models.SourceSegment.work_id==work.id,models.SourceSegment.sequence>=script.source_start,models.SourceSegment.sequence<=script.source_end).order_by(models.SourceSegment.sequence).all()
  async def progress(done,stage):run.processed,run.stage=done,stage;db.commit()
  result=await build_experience_snapshot(db,work,parts,progress);script.snapshot=result;script.status="ready";run.status,run.stage,run.processed="succeeded","ready",len(parts);db.commit();seed_role_cards(db,work.id,script)
 except Exception as exc:
  if 'run' in locals() and run:run.status,run.stage,run.error="failed","failed",str(exc)
  if 'script' in locals() and script:script.status="failed"
  db.commit()
 finally:db.close()

async def run_experience_build_in_worker(run_id:str):
 """让耗时的大模型构建脱离 API 事件循环，避免任务卡住作品列表与其他操作。"""
 await run_in_build_llm_worker(run_experience_build,run_id)
async def run_work_rag_build(work_id:str):
 db=SessionLocal()
 try:
  work=db.get(models.Work,work_id)
  if work:await build_work_rag_index(db,work)
 finally:db.close()

async def run_work_role_extraction(role_id:str):
 """后台提取作品角色卡；阶段状态每次提交，前端可轮询看到进度。"""
 db=SessionLocal()
 role=None
 try:
  role=db.get(models.WorkRole,role_id)
  if not role:return
  work=db.get(models.Work,role.work_id)
  if not work:raise RuntimeError("作品不存在")
  role.extraction_status,role.extraction_stage,role.extraction_error="running","检索原文证据","";db.commit()
  grouped_evidence=await retrieve_work_role_extraction_evidence_by_field(db,work,role.memory_chapter,role.name,role.aliases or [])
  evidence=[];prompt_evidence={};seen=set()
  for field,items in grouped_evidence.items():
   prompt_items=[]
   for item in items:
    prompt_items.append(item)
    key=(item.get("chapter"),item.get("chunk"),item.get("content","")[:160])
    if key in seen:continue
    seen.add(key);evidence.append({**item,"field":field})
   prompt_evidence[field]=prompt_items
  if not evidence:raise RuntimeError("记忆范围内未找到姓名或别名的原文证据")
  role.extraction_stage="提炼角色信息";db.commit()
  data=await _json_completion(db,render_work_role_extraction_prompt(role.name,role.aliases or [],prompt_evidence),stage=f"work_role_extract:{work.id}:{role.id}")
  generated={
   "background":str(data.get("background") or "").strip()[:1200],
   "appearance":str(data.get("appearance") or "").strip()[:1200],
   "personality":str(data.get("personality") or "").strip()[:1200],
   "speechStyle":str(data.get("speechStyle") or "").strip()[:1200],
   "dialogueExamples":[item for item in (data.get("dialogueExamples") or []) if isinstance(item,dict)][:8],
   "toConfirm":[str(item).strip()[:200] for item in (data.get("toConfirm") or []) if str(item).strip()][:12],
   "evidence":[{"sequence":item["chapter"],"title":item["title"]} for item in evidence],
  }
  role.extraction_stage="保存角色卡"
  # 用户确认重新提取后，以本次模型结果覆盖角色卡字段。
  for attr,key in (("background","background"),("appearance","appearance"),("personality","personality"),("speech_style","speechStyle")):
   setattr(role,attr,generated[key])
  role.dialogue_examples=generated["dialogueExamples"]
  role.extraction_draft=generated;role.extraction_status,role.extraction_stage,role.extraction_error="completed","completed","";db.commit()
 except Exception as exc:
  if role:
   role.extraction_status,role.extraction_stage,role.extraction_error="failed","failed",f"{exc.__class__.__name__}: {exc}"[:500];db.commit()
 finally:db.close()

def story_opening_payload(entry):
 """兼容旧会话首条记录，并返回可作为固定副本开场的安全载荷。"""
 if not isinstance(entry,dict):return None
 content=str(entry.get("content") or "").strip()
 if not content:return None
 blocks=entry.get("blocks") if isinstance(entry.get("blocks"),list) else parse_story_blocks(content)[0]
 suggestions=entry.get("suggestions") if isinstance(entry.get("suggestions"),list) else []
 return content,str(entry.get("model") or ""),blocks,str(entry.get("mood") or "default"),suggestions

def script_opening_cache(script,player):
 cache=(script.snapshot or {}).get("canonicalOpenings") or {}
 return story_opening_payload(cache.get(player))

def save_script_opening_cache(script,player,payload):
 content,model,blocks,mood,suggestions=payload
 snapshot=dict(script.snapshot or {});cache=dict(snapshot.get("canonicalOpenings") or {})
 cache[player]={"content":content,"model":model,"blocks":blocks,"mood":mood,"suggestions":suggestions}
 snapshot["canonicalOpenings"]=cache;script.snapshot=snapshot
def clear_script_opening_cache(script,player):
 snapshot=dict(script.snapshot or {});cache=dict(snapshot.get("canonicalOpenings") or {})
 if player in cache:
  cache.pop(player,None);snapshot["canonicalOpenings"]=cache;script.snapshot=snapshot

async def generate_session_opening(session_id:str):
 db=SessionLocal()
 try:
  x=db.get(models.ExperienceSession,session_id)
  if not x:raise RuntimeError("体验记录不存在")
  s=db.get(models.ExperienceScript,x.script_id)
  if not s:raise RuntimeError("体验副本不存在")
  player=str((x.state or {}).get("playerIdentity") or s.player_identity or "一名进入故事的旅人")
  card=db.query(models.ExperienceRoleCard).filter_by(script_id=s.id,name=player).first()
  cached=script_opening_cache(s,player)
  if cached:return cached
  # 升级前的前端会话已经有首幕时，优先把它升格为副本固定首幕，
  # 使微信入口与桌面端从同一个剧情起点进入。
  prior=db.query(models.ExperienceSession).filter_by(script_id=s.id).filter(models.ExperienceSession.id!=x.id).order_by(models.ExperienceSession.updated_at.desc()).first()
  payload=story_opening_payload((prior.history or [None])[0]) if prior else None
  if not payload:
   raw,model=await narrate(db,s,[],player_identity=player,mood_states=configured_emotion_states(card) if card else [])
   content,blocks,mood,suggestions=normalize_story_reply(raw);payload=(content,model,blocks,mood,suggestions)
  save_script_opening_cache(s,player,payload);db.commit()
  return payload
 finally:db.close()

async def generate_session_turn(session_id:str,events:Queue):
 db=SessionLocal()
 try:
  x=db.get(models.ExperienceSession,session_id)
  if not x:raise RuntimeError("体验记录不存在")
  s=db.get(models.ExperienceScript,x.script_id)
  if not s:raise RuntimeError("体验副本不存在")
  history=list(x.history or [])
  if len(history)<2 or history[-1].get("status")!="generating":raise RuntimeError("没有待生成的剧情")
  message=str(history[-2].get("content") or "").strip()
  player=str((x.state or {}).get("playerIdentity") or s.player_identity or "")
  card=db.query(models.ExperienceRoleCard).filter_by(script_id=s.id,name=player).first()
  custom=configured_emotion_states(card) if card else []
  chunks=[];blocks=[];model="";mood="default";prefix="";waiting_for_mood=True;tail="";line_tail="";choices_raw="";reading_choices=False
  def emit_story_line(line:str):
   block=parse_story_block_line(line)
   if not block:return
   blocks.append(block);visible=("\n\n" if chunks else "")+story_block_text(block)
   chunks.append(visible);events.put(("chunk",visible))
  def emit_story_lines(content:str,final=False):
   nonlocal line_tail
   line_tail+=content
   while "\n" in line_tail:
    line,line_tail=line_tail.split("\n",1);emit_story_line(line)
   if final and line_tail:
    emit_story_line(line_tail);line_tail=""
  def emit_story_content(content:str):
   nonlocal tail,choices_raw,reading_choices
   if not content:return
   if reading_choices:
    choices_raw+=content;return
   tail+=content;marker=tail.find(CHOICES_START)
   if marker>=0:
    visible=tail[:marker];choices_raw=tail[marker:];tail="";reading_choices=True
    if visible:emit_story_lines(visible)
    return
   safe=max(0,len(tail)-len(CHOICES_START)+1)
   if safe:
    visible=tail[:safe];tail=tail[safe:];emit_story_lines(visible)
  # 最新的用户输入会通过 message 单独传入；上下文只保留它之前已完成的回合，
  # 既避免重复本轮行动，也确保模型始终能看到上一段剧情。
  async for chunk,item_model in narrate_stream(db,s,history[:-2],message,player,custom):
   model=item_model
   if waiting_for_mood:
    prefix+=chunk
    prefix_match=MOOD_TAG_PREFIX_RE.match(prefix)
    if prefix_match:
     mood=valid_mood(card,prefix_match.group(1)) if card else "default";events.put(("mood",mood));content=prefix[prefix_match.end():];waiting_for_mood=False
     emit_story_content(content)
     prefix="";continue
    if "\n" not in prefix and len(prefix)<80:continue
    first_line,separator,content=prefix.partition("\n");matched=MOOD_TAG_RE.match(first_line);waiting_for_mood=False
    if matched:
     mood=valid_mood(card,matched.group(1)) if card else "default";events.put(("mood",mood))
     emit_story_content(content)
    else:emit_story_content(prefix)
    prefix=""
   else:emit_story_content(chunk)
  if waiting_for_mood and prefix:
   matched=MOOD_TAG_RE.match(prefix)
   if matched:mood=valid_mood(card,matched.group(1)) if card else "default";events.put(("mood",mood))
   else:emit_story_content(prefix)
  if reading_choices:
   match=CHOICES_BLOCK_RE.search(choices_raw)
   if match:suggestions=parse_story_suggestions(match.group(1))
   else:emit_story_lines(choices_raw,True);suggestions=[]
  else:
   suggestions=[]
  if tail:emit_story_lines(tail)
  emit_story_lines("",True)
  reply="".join(chunks).strip()
  if not reply:raise RuntimeError("大模型未返回可展示内容")
  x.history=history[:-1]+[{"role":"assistant","content":reply,"blocks":blocks,"model":model,"mood":mood,"suggestions":suggestions}];x.turn+=1;x.updated_at=datetime.now(timezone.utc);db.commit();events.put(("done",sess(x,True)))
 except Exception as exc:
  db.rollback()
  x=db.get(models.ExperienceSession,session_id)
  if x:
   history=list(x.history or [])
   if history and history[-1].get("status")=="generating":x.history=history[:-1]+[{"role":"assistant","content":"","status":"failed","error":str(exc)}];x.updated_at=datetime.now(timezone.utc);db.commit()
  events.put(("error",str(exc)))
 finally:db.close()

async def generate_work_role_chat_turn(chat_id:str,events:Queue):
 db=SessionLocal()
 try:
  chat=db.get(models.WorkRoleChatSession,chat_id)
  if not chat:raise RuntimeError("角色会话不存在")
  card=db.get(models.WorkRole,chat.role_id)
  if not card:raise RuntimeError("角色卡不存在")
  work=db.get(models.Work,card.work_id)
  if not work:raise RuntimeError("作品不存在")
  history=normalize_role_chat_history(chat.history)
  if len(history)<2 or history[-1].get("status")!="generating":raise RuntimeError("没有待生成的角色消息")
  message=str(history[-2].get("content") or "").strip();chunks=[];model=""
  material_persisted=False
  if card.source_kind=="material":
   replies,model,sticker_type=_unpack_material_chat_reply(await work_role_material_chat_reply(db,work,card,history[:-1],message,chat.memory_summary or "",chat.summary_cursor or 0,chat.user_setting or ""));reply="\n".join(replies);chunks.append(reply);await persist_material_role_reply(db,chat,history[:-1],replies,model,sticker_type,card.name);material_persisted=True;events.put(("chunk",reply))
  else:
   async for chunk,item_model in work_role_chat_reply_stream(db,work,card,history[:-1],message,chat.memory_summary or "",chat.summary_cursor or 0,chat.user_setting or ""):chunks.append(chunk);events.put(("chunk",chunk));model=item_model
  reply="".join(chunks).strip()
  if not reply:raise RuntimeError("大模型未返回可展示内容")
  if not material_persisted:chat.history=history[:-1]+[role_chat_message("assistant",reply,model=model)]
  chat.turn+=1;await compact_role_chat_memory(db,chat,card);chat.updated_at=datetime.now(timezone.utc);db.commit();db.refresh(chat);events.put(("done",role_conversation(chat,True,db)))
 except Exception as exc:
  db.rollback();chat=db.get(models.WorkRoleChatSession,chat_id)
  if chat:
   history=list(chat.history or [])
   if history and history[-1].get("status")=="generating":chat.history=history[:-1]+[role_chat_message("assistant","",status="failed",error=str(exc))];chat.updated_at=datetime.now(timezone.utc);db.commit()
  events.put(("error",str(exc)))
 finally:db.close()

async def persist_material_role_reply(db:Session,chat,base_history:list[dict],replies:list[str]|str,model:str,sticker_type:str|None=None,role_name:str|None=None,sticker_url:str|None=None):
 """将 JSON 回复片段逐条写成助手消息，保持数据库状态可观察但不发送 token 流。"""
 parts=[str(item).strip() for item in replies if str(item).strip()] if isinstance(replies,list) else [replies.strip()]
 working=list(base_history)
 for index in range(len(parts)):
  if working and working[-1].get("role")=="assistant" and working[-1].get("status")=="generating":working[-1]={key:value for key,value in working[-1].items() if key!="status"}
  assistant=role_chat_message("assistant",parts[index],model=model)
  if index==len(parts)-1:
   resolved_type,resolved_url=(sticker_type,sticker_url) if sticker_url else _material_sticker(sticker_type,role_name,db=db,role_id=chat.role_id)
   assistant["sendSticker"]=bool(resolved_url)
   assistant["stickerType"]=resolved_type
   assistant["stickerUrl"]=resolved_url
  if index<len(parts)-1:assistant["status"]="generating"
  working.append(assistant);chat.history=working;chat.updated_at=datetime.now(timezone.utc);db.commit()
  if index<len(parts)-1:await asyncio.sleep(.45)

# 微信是本地开源实例的单人入口：菜单状态与全部会话均和桌面端共享。
PROACTIVE_MINUTES=(15,30)
PROACTIVE_DAILY_LIMIT=6
PROACTIVE_CHECK_INTERVAL=60
def _proactive_schedule(now:datetime):return now+timedelta(minutes=random.randint(*PROACTIVE_MINUTES))
def _proactive_history(history:list[dict],role_name:str):
 return "\n".join(f"{'用户' if item.get('role')=='user' else role_name}：{item.get('content','')}" for item in (history or [])[-20:] if item.get('content'))
async def run_wechat_proactive_check():
 db=SessionLocal()
 try:
  conv=db.query(models.WeChatConversation).order_by(models.WeChatConversation.created_at.asc()).first();now=datetime.now(timezone.utc)
  if not conv or conv.mode!="role_chat" or not conv.active_session_id or not conv.context_token or not conv.wechat_user_id:return
  next_at=conv.proactive_next_at
  if next_at and next_at.tzinfo is None:next_at=next_at.replace(tzinfo=timezone.utc)
  if next_at and next_at>now:return
  today=now.date().isoformat()
  if conv.proactive_count_date!=today:conv.proactive_count_date,conv.proactive_count=today,0
  if conv.proactive_count>=PROACTIVE_DAILY_LIMIT:
   conv.proactive_next_at=now.replace(hour=23,minute=59,second=0,microsecond=0)+timedelta(minutes=1);db.commit();return
  chat=db.get(models.WorkRoleChatSession,conv.active_session_id);role=db.get(models.WorkRole,chat.role_id) if chat else None
  if not chat or not role:
   conv.proactive_next_at=None;db.commit();return
  conv.proactive_next_at=_proactive_schedule(now);db.commit()
  profile={"name":role.name,"aliases":role.aliases or [],"personality":role.personality,"speechStyle":role.speech_style,"background":role.background,"materialMemory":role.material_memory or ""}
  proactive_history=list(chat.history or [])
  last_pair_user_initiated=(len(proactive_history)>=2 and proactive_history[-1].get("role")=="assistant" and proactive_history[-2].get("role")=="user" and proactive_history[-1].get("source")!="proactive")
  prompt=render_role_proactive_decision_prompt(role_name=role.name,profile_json=json.dumps(profile,ensure_ascii=False),player_setting=chat.user_setting or "",recent_messages=_proactive_history(proactive_history,role.name),memory_summary=chat.memory_summary or "",user_initiated_recently=last_pair_user_initiated,current_time=now.astimezone().strftime("%Y-%m-%d %H:%M"),count_today=conv.proactive_count)
  decision=await private_json_completion(db,prompt,temperature=.35,stage="role_chat_proactive_decision")
  try:delay=max(PROACTIVE_MINUTES[0],min(PROACTIVE_MINUTES[1],int(decision.get("next_check_after_minutes") or PROACTIVE_MINUTES[0])))
  except (TypeError,ValueError):delay=random.randint(*PROACTIVE_MINUTES)
  conv.proactive_next_at=now+timedelta(minutes=delay)
  message=str(decision.get("message") or "").strip()
  if not bool(decision.get("should_send")) or not message:db.commit();return
  await wechat_channel.send(conv.wechat_user_id,message,conv.context_token)
  history=list(chat.history or []);history.append({"role":"assistant","content":message,"source":"proactive","model":"proactive_decision"});chat.history=history;chat.turn+=1;chat.updated_at=now;conv.last_outbound_at=now;conv.proactive_count+=1;db.commit()
 except asyncio.CancelledError:raise
 except Exception:
  logger.exception("WECHAT_PROACTIVE_CHECK_FAILED")
 finally:db.close()
async def wechat_proactive_loop():
 while True:
  await asyncio.sleep(PROACTIVE_CHECK_INTERVAL)
  await run_wechat_proactive_check()
def wx_command(value:str):
 value=(value or "").strip()
 return value[1:-1].strip() if len(value)>1 and value.startswith("【") and value.endswith("】") else value
def wx_footer(in_conversation=False):return ""
def wx_home():return "欢迎来到剧本刷。\n回复【剧情】查看剧情\n回复【角色】进入角色聊天"
def wx_set_menu(conv,mode,items):conv.mode=mode;conv.menu_items=items
def wx_story_reply(content:str,suggestions:list[str]|None=None):
 choices=[str(item).strip() for item in (suggestions or []) if str(item).strip()]
 return content+("\n\n下一步建议：\n"+"\n".join(f"{index}. {item}" for index,item in enumerate(choices,1)) if choices else "")
def wx_story_action(history,message):
 """将微信数字选项转换为上一段剧情给出的实际行动，再持久化。"""
 text=str(message or "").strip()
 latest=next((item for item in reversed(history or []) if item.get("role")=="assistant" and item.get("content")),None)
 suggestions=[str(item).strip() for item in ((latest or {}).get("suggestions") or []) if str(item).strip()]
 if text.isdigit() and 1<=int(text)<=len(suggestions):return suggestions[int(text)-1]
 return text
def wx_work_menu(db,conv,mode="work_picker"):
 rows=db.query(models.Work).filter(models.Work.work_type!=ROLE_MATERIAL_LIBRARY_TYPE).order_by(models.Work.updated_at.desc()).all();items=[{"id":row.id,"title":row.title} for row in rows]
 if not items:return "当前还没有作品，请先在桌面端创建作品。"
 wx_set_menu(conv,mode,items);return "可进入的作品：\n"+"\n".join(f"{index}. {item['title']}" for index,item in enumerate(items,1))+"\n回复序号选择作品。"
def wx_script_menu(db,conv,work):
 rows=db.query(models.ExperienceScript).filter_by(work_id=work.id,status="ready").all();items=[{"id":row.id,"title":row.title} for row in rows]
 if not items:return f"《{work.title}》暂时没有可体验的剧情副本。"
 wx_set_menu(conv,"script_picker",items);return f"《{work.title}》可体验剧情：\n"+"\n".join(f"{index}. {item['title']}" for index,item in enumerate(items,1))+"\n回复序号选择副本，再选择新建或续玩会话。"
def wx_global_script_menu(db,conv):
 rows=db.query(models.ExperienceScript,models.Work.title).join(models.Work,models.Work.id==models.ExperienceScript.work_id).filter(models.ExperienceScript.status=="ready",models.Work.work_type!=ROLE_MATERIAL_LIBRARY_TYPE).order_by(models.ExperienceScript.created_at.desc()).all()
 items=[{"id":script.id,"title":script.title,"workId":script.work_id,"source":work_title} for script,work_title in rows]
 if not items:return "当前还没有可体验的剧情副本，请先在桌面端创建剧情。"
 wx_set_menu(conv,"script_picker",items);return "可进入的剧情：\n"+"\n".join(f"{index}. {item['title']}（{item['source']}）" for index,item in enumerate(items,1))+"\n回复序号选择剧情。"
def wx_role_menu(db,conv,work):
 library=role_material_library(db,CurrentUser(platform_user_id=LOCAL_USER_ID))
 items=[]
 if work and work.id!=library.id:
  plot_rows=[(row,work.title) for row in db.query(models.WorkRole).filter_by(work_id=work.id).order_by(models.WorkRole.updated_at.desc()).all()]
 elif not work:
  plot_rows=db.query(models.WorkRole,models.Work.title).join(models.Work,models.Work.id==models.WorkRole.work_id).filter(models.Work.platform_user_id==LOCAL_USER_ID,models.Work.work_type!=ROLE_MATERIAL_LIBRARY_TYPE).order_by(models.WorkRole.updated_at.desc()).all()
 else:
  plot_rows=[]
 for row,source_title in plot_rows:
  has_chat=db.query(models.WorkRoleChatSession).filter_by(role_id=row.id).first() is not None
  items.append({"id":row.id,"title":row.name,"hasChat":has_chat,"workId":row.work_id,"source":"plot","sourceTitle":source_title})
 material_rows=db.query(models.WorkRole).filter_by(work_id=library.id).order_by(models.WorkRole.is_preset.desc(),models.WorkRole.updated_at.desc()).all()
 material_chats={row.role_id for row in db.query(models.WorkRoleChatSession).join(models.WorkRole).filter(models.WorkRole.work_id==library.id).all()}
 items.extend({"id":row.id,"title":row.name,"hasChat":row.id in material_chats,"workId":library.id,"source":"material"} for row in material_rows)
 if not items:
  return f"{f'《{work.title}》' if work else '当前'}还没有角色卡，请先在桌面端新增角色。"
 wx_set_menu(conv,"role_picker",items);heading=f"《{work.title}》的角色" if work and work.id!=library.id else "可进入的角色";return heading+"：\n"+"\n".join(f"{index}. {item['title']}（{'素材与角色' if item['source']=='material' else item['sourceTitle']}）" for index,item in enumerate(items,1))+"\n回复序号选择角色。"
async def wx_story_turn(session_id,message):
 db=SessionLocal()
 try:
  row=db.get(models.ExperienceSession,session_id)
  if not row:raise RuntimeError("剧情体验不存在")
  history=list(row.history or []);action=wx_story_action(history,message);history.extend([{"role":"user","content":action},{"role":"assistant","content":"","status":"generating"}]);row.history=history;db.commit()
 finally:db.close()
 events=Queue();await run_in_interactive_llm_worker(generate_session_turn,session_id,events);chunks=[];done={}
 while not events.empty():
  event,data=events.get_nowait()
  if event=="chunk":chunks.append(str(data))
  elif event=="done":done=data
  elif event=="error":raise RuntimeError(str(data))
 # 微信最终回包以已经提交到数据库的最后一段剧情为准，避免流式分块在
 # 个别网关场景下被复用为上一条回复。
 history=done.get("history") or []
 latest=next((item for item in reversed(history) if item.get("role")=="assistant" and item.get("content")),None)
 return str((latest or {}).get("content") or "".join(chunks)).strip(),done
async def wx_role_turn(chat_id,message):
 db=SessionLocal()
 try:
  chat=db.get(models.WorkRoleChatSession,chat_id)
  if not chat:raise RuntimeError("角色会话不存在")
  card=db.get(models.WorkRole,chat.role_id);work=db.get(models.Work,card.work_id) if card else None
  if not card or not work:raise RuntimeError("角色卡不存在")
  if work.work_type not in {"original_story",ROLE_MATERIAL_LIBRARY_TYPE} and work.rag_status!="ready":raise RuntimeError("请先在桌面端完成来源资料的角色知识库构建")
  history=list(chat.history or [])
  if history and history[-1].get("status")=="generating":raise RuntimeError("上一条对话仍在生成中")
  user_message=role_chat_message("user",message)
  chat.history=history+[user_message,role_chat_message("assistant","",status="generating")];chat.updated_at=datetime.now(timezone.utc);db.commit()
 finally:db.close()
 events=Queue();await run_in_interactive_llm_worker(generate_work_role_chat_turn,chat_id,events);done={}
 while not events.empty():
  event,data=events.get_nowait()
  if event=="done":done=data
  elif event=="error":raise RuntimeError(str(data))
 history=done.get("history") or []
 return _wechat_role_reply_parts(history),done
async def wechat_reply(user_id,incoming,context_token=""):
 text=wx_command(incoming);db=SessionLocal()
 try:
  conv=db.query(models.WeChatConversation).order_by(models.WeChatConversation.created_at.asc()).first()
  if not conv:conv=models.WeChatConversation(wechat_user_id="single");db.add(conv);db.flush()
  conv.wechat_user_id=user_id or conv.wechat_user_id
  if context_token:conv.context_token=context_token
  conv.last_inbound_at=datetime.now(timezone.utc)
  conv.proactive_next_at=None
  if text in {"首页","退出"}:conv.mode="home";conv.menu_items=[];conv.active_session_id="";db.commit();return wx_home()
  if text=="作品":conv.mode="home";conv.active_session_id="";result=wx_work_menu(db,conv);db.commit();return result+wx_footer()
  if text=="剧情":
   conv.active_session_id="";result=wx_global_script_menu(db,conv)
   db.commit();return result+wx_footer()
  if text in {"角色","私聊"}:
   conv.active_session_id="";result=wx_role_menu(db,conv,None)
   db.commit();return result+wx_footer()
  if conv.mode=="home":db.commit();return wx_home()
  # 只有实际进入剧情后才接收自由文本；菜单阶段仅接受序号。
  # 用户在未进入会话时随手发消息，直接回到首页而不是写入任何会话记录。
  if conv.mode not in {"story","role_setting","role_chat"} and not text.isdigit():
   conv.mode="home";conv.menu_items=[];db.commit();return wx_home()
  if conv.mode.startswith("work_"):
   if not text.isdigit() or not 1<=int(text)<=len(conv.menu_items or []):db.commit();return "请回复作品前的序号。"
   work=db.get(models.Work,(conv.menu_items or [])[int(text)-1]["id"])
   if not work:conv.mode="home";db.commit();return "作品已不存在，请重新回复【作品】。"
   conv.active_work_id=work.id;old=conv.mode;conv.menu_items=[]
   if old=="work_picker":conv.mode="work";db.commit();return f"已进入《{work.title}》。\n回复【剧情】开始剧情体验\n回复【角色】进入角色聊天"+wx_footer()
   if old=="work_for_role":result=wx_role_menu(db,conv,work);db.commit();return result+wx_footer()
   result=wx_script_menu(db,conv,work);db.commit();return result+wx_footer()
  if conv.mode=="role_picker":
   if not text.isdigit() or not 1<=int(text)<=len(conv.menu_items or []):db.commit();return "请回复角色前的序号。"
   item=(conv.menu_items or [])[int(text)-1];role_work_id=item.get("workId") or conv.active_work_id;role=db.query(models.WorkRole).filter_by(id=item["id"],work_id=role_work_id).first()
   if not role:conv.mode="home";db.commit();return "角色卡已不存在，请重新回复【角色】。"
   conv.active_work_id=role_work_id
   chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first();conv.menu_items=[{"id":role.id,"title":role.name}]
   if chat:
    conv.mode="role_chat";conv.active_session_id=chat.id;conv.proactive_next_at=_proactive_schedule(datetime.now(timezone.utc));db.commit();latest_text,sticker_file,sticker_type=_wechat_role_latest_payload(chat.history,"现在可以直接发送消息。");return {"text":f"已进入与 {role.name} 的聊天。\n\n"+latest_text+wx_footer(True),"imagePath":str(sticker_file) if sticker_file else None,"stickerType":sticker_type}
   conv.mode="role_setting";conv.active_session_id="";db.commit();return f"将与 {role.name} 建立唯一会话。请回复你的聊天设定，例如“故人”“师徒”或“陌生人”；回复“跳过”则不设定。"+wx_footer()
  if conv.mode=="role_setting":
   role_id=str(((conv.menu_items or [{}])[0]).get("id") or "");role=db.query(models.WorkRole).filter_by(id=role_id,work_id=conv.active_work_id).first()
   if not role:conv.mode="home";db.commit();return "角色卡已不存在，请重新回复【角色】。"
   chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
   if not chat:chat=models.WorkRoleChatSession(role_id=role.id,user_setting="" if text in {"跳过","无"} else text);db.add(chat);db.flush()
   conv.mode="role_chat";conv.active_session_id=chat.id;conv.proactive_next_at=_proactive_schedule(datetime.now(timezone.utc));db.commit();return f"已建立与 {role.name} 的聊天。现在可以直接发送消息。"+wx_footer(True)
  if conv.mode=="role_chat":
   if not conv.active_session_id:conv.mode="home";db.commit();return wx_home()
   reply_parts,done=await wx_role_turn(conv.active_session_id,text);conv.proactive_next_at=_proactive_schedule(datetime.now(timezone.utc));conv.last_outbound_at=datetime.now(timezone.utc);db.commit()
   _,sticker_file,sticker_type=_wechat_role_latest_payload(done.get("history") or [])
   if not reply_parts:reply_parts=[""]
   reply_parts[-1]=reply_parts[-1]+wx_footer(True)
   return {"texts":reply_parts,"imagePath":str(sticker_file) if sticker_file else None,"stickerType":sticker_type}
  if conv.mode=="script_picker":
   if not text.isdigit() or not 1<=int(text)<=len(conv.menu_items or []):db.commit();return "请回复剧情前的序号。"
   item=(conv.menu_items or [])[int(text)-1];script=db.query(models.ExperienceScript).filter_by(id=item["id"],work_id=item.get("workId") or conv.active_work_id,status="ready").first();work=db.get(models.Work,item.get("workId") or conv.active_work_id)
   if not script or not work:conv.mode="home";db.commit();return "剧情已不存在，请重新选择。"
   conv.active_work_id=work.id
   sessions=db.query(models.ExperienceSession).filter_by(script_id=script.id,status="active").order_by(models.ExperienceSession.updated_at.desc()).all()
   seen_titles=set();has_duplicate_title=False
   for session in sessions:
    if not session.title or session.title in seen_titles:
     has_duplicate_title=True;break
    seen_titles.add(session.title)
   if has_duplicate_title:
    seen_titles.clear()
    for session in sessions:
     if not session.title or session.title in seen_titles:session.title=f"{script.title}-{session.id[:8]}"
     seen_titles.add(session.title)
    db.commit()
   items=[{"id":"new","title":"新建剧情体验"}]+[{"id":session.id,"title":session.title or script.title} for session in sessions]
   conv.active_script_id=script.id;wx_set_menu(conv,"story_session_picker",items);db.commit();return f"《{script.title}》的剧情会话：\n"+"\n".join(f"{index}. {item['title']}" for index,item in enumerate(items,1))+"\n回复序号新建体验或续玩已有会话。"+wx_footer()
  if conv.mode=="story_session_picker":
   if not text.isdigit() or not 1<=int(text)<=len(conv.menu_items or []):db.commit();return "请回复剧情会话前的序号。"
   item=(conv.menu_items or [])[int(text)-1];script=db.get(models.ExperienceScript,conv.active_script_id);work=db.get(models.Work,conv.active_work_id)
   if not script or not work:conv.mode="home";db.commit();return "剧情已不存在，请重新选择。"
   if item["id"]=="new":
    title=f"{script.title}-{models.new_id()[:8]}";ensure_experience_session_title_available(db,script.id,title)
    session=models.ExperienceSession(work_id=work.id,script_id=script.id,title=title,state={"scriptVersion":script.version,"playerIdentity":script.player_identity or "一名进入故事的旅人"},history=[]);db.add(session);db.commit();db.refresh(session)
    opening,model,blocks,mood,suggestions=await run_in_interactive_llm_worker(generate_session_opening,session.id);session.history=[{"role":"assistant","content":opening,"blocks":blocks,"model":model,"mood":mood,"suggestions":suggestions}];heading=f"已新建《{script.title}》剧情体验。";body=wx_story_reply(opening,suggestions)
   else:
    session=db.query(models.ExperienceSession).filter_by(id=item["id"],script_id=script.id,status="active").first()
    if not session:conv.mode="home";db.commit();return "会话已不存在，请重新选择。"
    latest=next((row for row in reversed(session.history or []) if row.get("role")=="assistant" and row.get("content")),None)
    heading=f"已续玩《{script.title}》。"
    body=wx_story_reply(str((latest or {}).get("content") or "该会话尚未生成剧情。"),(latest or {}).get("suggestions") or [])
   conv.mode="story";conv.active_session_id=session.id;conv.menu_items=[];db.commit();return f"{heading}\n\n{body}"+wx_footer(True)
  if conv.mode=="story":
   if not conv.active_session_id:conv.mode="home";db.commit();return wx_home()
   reply,done=await wx_story_turn(conv.active_session_id,text);history=done.get("history") or [];suggestions=(history[-1].get("suggestions") or []) if history else [];db.commit();return wx_story_reply(reply,suggestions)+wx_footer(True)
  conv.mode="home";db.commit();return wx_home()
 finally:db.close()
wechat_channel=WeChatChannel(NOVEL_DATA_DIR,wechat_reply)
wechat_proactive_task=None
@app.on_event("startup")
async def restore_wechat_channel():
 global wechat_proactive_task
 if wechat_channel.credential_path.is_file():await wechat_channel.connect()
 wechat_proactive_task=asyncio.create_task(wechat_proactive_loop(),name="novel-wechat-proactive")
@app.on_event("shutdown")
async def stop_wechat_proactive_loop():
 global wechat_proactive_task
 if wechat_proactive_task and not wechat_proactive_task.done():
  wechat_proactive_task.cancel()
  try:await wechat_proactive_task
  except asyncio.CancelledError:pass
 wechat_proactive_task=None

@app.get("/health")
def health():return {"status":"ok"}
@app.get("/api/settings/wechat")
def wechat_status(current_user:CurrentUser=Depends(get_current_user)):return out(wechat_channel.state())
@app.post("/api/settings/wechat/connect")
async def wechat_connect(force:bool=False,current_user:CurrentUser=Depends(get_current_user)):return out(await wechat_channel.connect(force_login=force),"微信连接已启动")
@app.post("/api/settings/wechat/disconnect")
async def wechat_disconnect(current_user:CurrentUser=Depends(get_current_user)):
 await wechat_channel.disconnect();return out(wechat_channel.state(),"微信已断开")
@app.get("/api/settings/llm")
def llm_get(response:Response,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 response.headers["Cache-Control"]="no-store"
 c=db.get(models.LLMConfig,1);return out({"baseUrl":c.base_url if c else "https://api.deepseek.com","model":c.model if c else "deepseek-v4-pro","apiKey":c.api_key if c else "","apiKeyConfigured":bool(c and c.api_key),"embeddingBaseUrl":c.embedding_base_url if c else "","embeddingModel":c.embedding_model if c else "","embeddingApiKey":c.embedding_api_key if c else "","embeddingApiKeyConfigured":bool(c and c.embedding_api_key),"roleImageBaseUrl":c.role_image_base_url if c else "","roleImageModel":c.role_image_model if c else "","roleImageApiKey":c.role_image_api_key if c else "","roleImageApiKeyConfigured":bool(c and c.role_image_api_key),"sceneImageBaseUrl":c.scene_image_base_url if c else "","sceneImageModel":c.scene_image_model if c else "","sceneImageApiKey":c.scene_image_api_key if c else "","sceneImageApiKeyConfigured":bool(c and c.scene_image_api_key),"visionBaseUrl":QWEN3_VL_BASE_URL,"visionModel":QWEN3_VL_MODEL,"visionApiKey":c.vision_api_key if c else "","visionApiKeyConfigured":bool(c and c.vision_api_key)})
@app.patch("/api/settings/llm")
def llm_set(body:LLMConfigUpdateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 c=db.get(models.LLMConfig,1) or models.LLMConfig(id=1);db.add(c);c.base_url=body.base_url.strip().rstrip("/");c.model=body.model.strip();c.embedding_base_url=body.embedding_base_url.strip().rstrip("/");c.embedding_model=body.embedding_model.strip();c.role_image_base_url=body.role_image_base_url.strip().rstrip("/");c.role_image_model=body.role_image_model.strip();c.scene_image_base_url=body.scene_image_base_url.strip().rstrip("/");c.scene_image_model=body.scene_image_model.strip();c.vision_base_url=QWEN3_VL_BASE_URL;c.vision_model=QWEN3_VL_MODEL
 if body.api_key.strip():c.api_key=body.api_key.strip()
 if body.embedding_api_key.strip():c.embedding_api_key=body.embedding_api_key.strip()
 if body.role_image_api_key.strip():c.role_image_api_key=body.role_image_api_key.strip()
 if body.scene_image_api_key.strip():c.scene_image_api_key=body.scene_image_api_key.strip()
 if body.vision_api_key.strip():c.vision_api_key=body.vision_api_key.strip()
 db.commit();return out({"baseUrl":c.base_url,"model":c.model,"apiKeyConfigured":bool(c.api_key),"embeddingBaseUrl":c.embedding_base_url,"embeddingModel":c.embedding_model,"embeddingApiKeyConfigured":bool(c.embedding_api_key),"roleImageBaseUrl":c.role_image_base_url,"roleImageModel":c.role_image_model,"roleImageApiKeyConfigured":bool(c.role_image_api_key),"sceneImageBaseUrl":c.scene_image_base_url,"sceneImageModel":c.scene_image_model,"sceneImageApiKeyConfigured":bool(c.scene_image_api_key),"visionBaseUrl":QWEN3_VL_BASE_URL,"visionModel":QWEN3_VL_MODEL,"visionApiKeyConfigured":bool(c.vision_api_key)},"模型配置已保存")
@app.post("/api/settings/llm/test")
async def llm_test(body:LLMConfigUpdateRequest,current_user:CurrentUser=Depends(get_current_user)):
 base_url=body.base_url.strip().rstrip("/")
 if base_url.endswith("/chat/completions"):raise HTTPException(400,"大模型 Base URL 配置错误：请填写服务根地址，例如 https://api.deepseek.com 或 https://api.deepseek.com/v1，而不是 /chat/completions")
 if not body.api_key.strip():raise HTTPException(400,"请输入 API Key 后再测试连接")
 probe=models.LLMConfig(base_url=base_url,model=body.model.strip(),api_key=body.api_key.strip())
 try:
  reply,model=await _narration_completion(probe,"请仅回复：连接成功",0,"llm_connection_test")
 except Exception as exc:
  raise HTTPException(400,f"连接失败：{exc}") from exc
 return out({"model":model,"replyPreview":reply[:200]},"连接成功")
@app.post("/api/settings/connection/test")
async def connection_test(body:ConnectionTestRequest,current_user:CurrentUser=Depends(get_current_user)):
 """对 Embedding 与图片服务做无生成的可达性检查，避免测试按钮产生图片费用。"""
 base_url=(QWEN3_VL_BASE_URL if body.kind=="vision" else body.base_url).strip().rstrip("/")
 try:
  async with httpx.AsyncClient(timeout=10,trust_env=False,follow_redirects=True) as client:
   response=await client.get(base_url,headers={"Authorization":f"Bearer {body.api_key.strip()}"})
  if response.status_code>=500:raise RuntimeError(f"服务返回 {response.status_code}")
 except Exception as exc:raise HTTPException(400,f"连接失败：{exc}") from exc
 return out({"model":QWEN3_VL_MODEL if body.kind=="vision" else body.model,"statusCode":response.status_code},"服务可连接；实际生成会在使用时校验模型权限")
@app.get("/api/community-qr")
def community_qr_get():
 url=os.getenv("NOVEL_COMMUNITY_QR_IMAGE_URL",DEFAULT_COMMUNITY_QR_IMAGE_URL).strip()
 if url and not url.startswith(("https://","http://")):raise HTTPException(500,"NOVEL_COMMUNITY_QR_IMAGE_URL 必须是公开的 http(s) 图片地址")
 return out({"imageUrl":"/api/community-qr/image"})
@app.get("/api/community-qr/image")
def community_qr_image():
 url=os.getenv("NOVEL_COMMUNITY_QR_IMAGE_URL",DEFAULT_COMMUNITY_QR_IMAGE_URL).strip()
 if not url.startswith(("https://","http://")):raise HTTPException(500,"NOVEL_COMMUNITY_QR_IMAGE_URL 必须是公开的 http(s) 图片地址")
 separator="&" if "?" in url else "?"
 try:
  remote=httpx.get(f"{url}{separator}_={time.time_ns()}",headers={"Cache-Control":"no-cache","Pragma":"no-cache"},follow_redirects=True,timeout=15,trust_env=False)
  remote.raise_for_status()
 except httpx.HTTPError as exc:
  raise HTTPException(502,"群二维码暂时无法获取，请稍后重试") from exc
 content_type=remote.headers.get("content-type","image/png").split(";",1)[0]
 if not content_type.startswith("image/"):raise HTTPException(502,"群二维码源返回的不是图片")
 return Response(content=remote.content,media_type=content_type,headers={"Cache-Control":"no-store, max-age=0","Pragma":"no-cache"})
@app.get("/api/works")
def works(current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 rows=db.query(models.Work).filter_by(platform_user_id=current_user.platform_user_id).filter(models.Work.work_type!=ROLE_MATERIAL_LIBRARY_TYPE).order_by(models.Work.updated_at.desc()).all();return lst([wd(x,{"segments":db.query(models.SourceSegment).filter_by(work_id=x.id).count(),"scripts":db.query(models.ExperienceScript).filter_by(work_id=x.id).count()}) for x in rows])
@app.get("/api/role-material-library")
def material_library_get(current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);sets=db.query(models.RoleMaterialSet).filter_by(work_id=work.id).order_by(models.RoleMaterialSet.updated_at.desc()).all();roles=db.query(models.WorkRole).filter_by(work_id=work.id).order_by(models.WorkRole.is_preset.desc(),models.WorkRole.updated_at.desc()).all()
 return out({"work":wd(work),"sets":[role_material_set_data(db,row) for row in sets],"roles":[work_role(row,db) for row in roles]},"角色素材库")
@app.post("/api/role-material-sets")
def material_set_create(body:RoleMaterialSetRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);row=models.RoleMaterialSet(work_id=work.id,name=body.name.strip(),self_speaker_name=(body.self_speaker_name or "").strip());db.add(row);db.commit();db.refresh(row);return out(role_material_set_data(db,row,True),"素材集已创建")
@app.get("/api/role-material-sets/{set_id}")
def material_set_get(set_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);row=db.query(models.RoleMaterialSet).filter_by(id=set_id,work_id=work.id).first()
 if not row:raise HTTPException(404,"素材集不存在")
 return out(role_material_set_data(db,row,True),"素材集")
@app.patch("/api/role-material-sets/{set_id}")
def material_set_update(set_id:str,body:RoleMaterialSetRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);row=db.query(models.RoleMaterialSet).filter_by(id=set_id,work_id=work.id).first()
 if not row:raise HTTPException(404,"素材集不存在")
 row.name=body.name.strip()
 if body.self_speaker_name is not None:row.self_speaker_name=body.self_speaker_name.strip()
 db.commit();db.refresh(row);return out(role_material_set_data(db,row,True),"素材集已保存")
@app.delete("/api/role-material-sets/{set_id}")
def material_set_delete(set_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);row=db.query(models.RoleMaterialSet).filter_by(id=set_id,work_id=work.id).first()
 if not row:raise HTTPException(404,"素材集不存在")
 image_ids=[item.id for item in db.query(models.RoleMaterialImage).filter_by(set_id=row.id).all()];linked_roles={item.role_id for item in db.query(models.RoleMaterialLink).join(models.RoleMaterialExcerpt).filter(models.RoleMaterialExcerpt.set_id==row.id).all()}
 db.delete(row)
 for role in db.query(models.WorkRole).filter(models.WorkRole.id.in_(linked_roles)).all():role.material_dirty=True
 db.commit();return out({"id":set_id,"imageCount":len(image_ids)},"素材集及其识别对话已删除；已保存角色卡保留快照")
@app.post("/api/role-material-sets/{set_id}/images")
async def material_image_upload(set_id:str,file:UploadFile=File(...),current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);source=db.query(models.RoleMaterialSet).filter_by(id=set_id,work_id=work.id).first()
 if not source:raise HTTPException(404,"素材集不存在")
 raw=await file.read();mime=file.content_type or ""
 if mime not in {"image/jpeg","image/png","image/webp"}:raise HTTPException(400,"素材仅支持 JPG、PNG 或 WebP")
 if not raw or len(raw)>10*1024*1024:raise HTTPException(400,"图片不能为空且不得超过 10MB")
 sequence=(db.query(models.RoleMaterialImage).filter_by(set_id=source.id).count()+1);row=models.RoleMaterialImage(set_id=source.id,sequence=sequence,original_name=(file.filename or "聊天截图")[:500],recognition_status="running");db.add(row);db.commit();db.refresh(row)
 try:data=await recognize_role_material_image(db.get(models.LLMConfig,1),raw,mime)
 except Exception as exc:
  row.recognition_status,row.recognition_error="failed",str(exc)[:1000];db.commit();raise HTTPException(400,str(exc)) from exc
 messages=[item for item in (data.get("messages") or []) if isinstance(item,dict) and str(item.get("text") or "").strip()];times=recognition_times(messages,data.get("timeMarkers"))
 for index,item in enumerate(messages,1):
  db.add(models.RoleMaterialExcerpt(set_id=set_id,image_id=row.id,sequence=index,text=str(item.get("text") or "").strip()[:4000],observed_speaker_name=str(item.get("speaker") or "")[:160],side="left",occurred_at=times[index-1],message_type="text",uncertain=False,confirmed=True))
 for role in db.query(models.WorkRole).filter(models.WorkRole.work_id==work.id).all():
  if source.id in (role.material_set_ids or []):role.material_dirty=True
 row.recognition_status,row.recognition_error,row.raw_recognition="succeeded","",{};db.commit()
 return out(role_material_set_data(db,source,True),"截图已识别；原始图片未保存，请确认和修改每条气泡")
@app.patch("/api/role-material-sets/{set_id}/images/reorder")
def material_image_reorder(set_id:str,body:RoleMaterialImageReorderRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);source=db.query(models.RoleMaterialSet).filter_by(id=set_id,work_id=work.id).first()
 if not source:raise HTTPException(404,"素材集不存在")
 rows=db.query(models.RoleMaterialImage).filter_by(set_id=source.id).all();known={item.id:item for item in rows}
 if len(body.image_ids)!=len(rows) or set(body.image_ids)!=set(known):raise HTTPException(400,"图片排序包含无效或缺失的图片")
 for index,image_id in enumerate(body.image_ids,1):known[image_id].sequence=index
 db.commit();return out(role_material_set_data(db,source,True),"图片顺序已保存")
@app.delete("/api/role-material-sets/{set_id}/images/{image_id}")
def material_image_delete(set_id:str,image_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);image=material_image_for_library(db,work,image_id)
 if image.set_id!=set_id:raise HTTPException(404,"素材图片不存在")
 role_ids={item.role_id for item in db.query(models.RoleMaterialLink).join(models.RoleMaterialExcerpt).filter(models.RoleMaterialExcerpt.image_id==image.id).all()}
 db.delete(image)
 for role in db.query(models.WorkRole).filter(models.WorkRole.id.in_(role_ids)).all():role.material_dirty=True
 db.commit();return out({"id":image_id},"该截图批次的识别对话已删除")
@app.post("/api/role-material-sets/{set_id}/images/{image_id}/recognize")
async def material_image_recognize(set_id:str,image_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);image=material_image_for_library(db,work,image_id)
 if image.set_id!=set_id:raise HTTPException(404,"素材图片不存在")
 raise HTTPException(410,"原始截图不会保存，无法重新识别；请重新上传该截图")
@app.patch("/api/role-material-excerpts/{excerpt_id}")
def material_excerpt_update(excerpt_id:str,body:RoleMaterialExcerptUpdateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);row=material_excerpt_for_library(db,work,excerpt_id);row.text=body.text.strip();row.observed_speaker_name=body.observed_speaker_name.strip();row.occurred_at=body.occurred_at.strip();row.confirmed=body.confirmed
 row.embedding=[]
 for link in db.query(models.RoleMaterialLink).filter_by(excerpt_id=row.id).all():
  role=db.get(models.WorkRole,link.role_id)
  if role:role.material_dirty=True
 db.commit();db.refresh(row);return out(role_material_excerpt_data(row),"素材气泡已保存")
@app.delete("/api/role-material-excerpts/{excerpt_id}")
def material_excerpt_delete(excerpt_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);row=material_excerpt_for_library(db,work,excerpt_id);role_ids=[item.role_id for item in db.query(models.RoleMaterialLink).filter_by(excerpt_id=row.id).all()]
 db.delete(row)
 for role in db.query(models.WorkRole).filter(models.WorkRole.id.in_(role_ids)).all():role.material_dirty=True
 db.commit();return out({"id":excerpt_id},"素材气泡已删除")
@app.post("/api/role-material-roles")
def material_role_create(body:RoleMaterialRoleCreateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);excerpt_ids=list(dict.fromkeys(body.excerpt_ids));excerpts=db.query(models.RoleMaterialExcerpt).join(models.RoleMaterialSet).filter(models.RoleMaterialExcerpt.id.in_(excerpt_ids),models.RoleMaterialSet.work_id==work.id).all()
 if len(excerpts)!=len(excerpt_ids):raise HTTPException(400,"所选对话不属于当前素材库")
 name=body.name.strip()
 if name in {"五条悟","五条 悟","Gojo Satoru","Satoru Gojo"}:raise HTTPException(409,"五条悟是预置角色，不可重复创建")
 aliases=clean_work_role_aliases(name,body.aliases);role=models.WorkRole(work_id=work.id,name=name,aliases=aliases,memory_chapter=0,source_kind="material");db.add(role);db.flush()
 for excerpt in excerpts:db.add(models.RoleMaterialLink(role_id=role.id,excerpt_id=excerpt.id,usages=["persona","speech_style"],confirmed=True))
 db.commit();db.refresh(role);return out(work_role(role,db),"已用选中的对话创建角色卡")
def role_sticker_asset_data(row):
 return {"id":row.id,"category":row.category,"originalName":row.original_name,"imageUrl":f"/uploads/role-stickers/{row.file_path}","mimeType":row.mime_type,"enabled":bool(row.enabled)}

@app.get("/api/role-material-roles/{role_id}/stickers")
def material_role_stickers_get(role_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);role=work_role_for_work(db,work,role_id)
 return out({"categories":role_sticker_categories(db,role)},"角色表情包")

@app.post("/api/role-material-roles/{role_id}/stickers")
async def material_role_sticker_upload(role_id:str,category:str=Form(...),file:UploadFile=File(...),current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);role=work_role_for_work(db,work,role_id);category=category.strip()
 if category not in {item["name"] for item in role_sticker_categories(db,role)}:raise HTTPException(400,"不支持的表情包分类，请先创建分类")
 suffix={"image/jpeg":".jpg","image/png":".png","image/webp":".webp","image/gif":".gif"}.get(file.content_type or "")
 if not suffix:raise HTTPException(400,"仅支持 JPG、PNG、WebP 或 GIF 图片")
 raw=await file.read()
 if not raw or len(raw)>8*1024*1024:raise HTTPException(400,"图片不能为空且不得超过 8MB")
 asset=models.RoleStickerAsset(role_id=role.id,category=category,original_name=file.filename or "表情包",mime_type=file.content_type or "",sort_order=db.query(models.RoleStickerAsset).filter_by(role_id=role.id,category=category).count())
 db.add(asset);db.flush();relative=Path(role.id)/f"{asset.id}{suffix}";path=ROLE_STICKER_DIR/relative;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw);asset.file_path=relative.as_posix();db.commit();db.refresh(asset)
 return out(role_sticker_asset_data(asset),"表情包已上传")

@app.delete("/api/role-material-roles/{role_id}/stickers/{asset_id}")
def material_role_sticker_delete(role_id:str,asset_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);role=work_role_for_work(db,work,role_id);asset=db.query(models.RoleStickerAsset).filter_by(id=asset_id,role_id=role.id).first()
 if not asset:raise HTTPException(404,"表情包不存在")
 path=(ROLE_STICKER_DIR/asset.file_path).resolve()
 try:path.relative_to(ROLE_STICKER_DIR.resolve())
 except ValueError:raise HTTPException(400,"表情包路径无效")
 if path.is_file():path.unlink()
 if asset.file_path.startswith(f"{role.id}/legacy-"):
  for directory in STICKER_TYPE_DIRS.get(asset.category,()):
   legacy_source=GOJO_STICKER_ROOT/directory/asset.original_name
   if legacy_source.is_file():legacy_source.unlink()
 db.delete(asset);db.commit();return out({"id":asset_id},"表情包已删除")

@app.post("/api/role-material-roles/{role_id}/sticker-categories")
def material_role_sticker_category_create(role_id:str,body:RoleStickerCategoryRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);role=work_role_for_work(db,work,role_id);name=body.name.strip()
 if name in {item["name"] for item in role_sticker_categories(db,role)}:raise HTTPException(409,"该角色已有同名表情包分类")
 row=models.RoleStickerCategory(role_id=role.id,name=name,description=body.description.strip());db.add(row);db.commit();db.refresh(row);return out({"id":row.id,"name":row.name,"description":row.description,"images":[],"custom":True},"表情包分类已创建")

@app.delete("/api/role-material-roles/{role_id}/sticker-categories/{category_id}")
def material_role_sticker_category_delete(role_id:str,category_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);role=work_role_for_work(db,work,role_id);category=db.query(models.RoleStickerCategory).filter_by(id=category_id,role_id=role.id).first()
 if not category:raise HTTPException(404,"自定义表情包分类不存在")
 assets=db.query(models.RoleStickerAsset).filter_by(role_id=role.id,category=category.name).all()
 for asset in assets:
  path=ROLE_STICKER_DIR/asset.file_path
  if path.is_file():path.unlink()
  db.delete(asset)
 db.delete(category);db.commit();return out({"id":category_id},"表情包分类已删除")

@app.post("/api/role-material-roles/{role_id}/links")
def material_role_link_create(role_id:str,body:RoleMaterialLinkRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);role=work_role_for_work(db,work,role_id);reject_preset_role_material_change(role);excerpt=material_excerpt_for_library(db,work,body.excerpt_id);link=db.query(models.RoleMaterialLink).filter_by(role_id=role.id,excerpt_id=excerpt.id).first()
 if not link:link=models.RoleMaterialLink(role_id=role.id,excerpt_id=excerpt.id);db.add(link)
 link.usages=list(dict.fromkeys(body.usages));link.confirmed=body.confirmed;link.note=body.note.strip();role.material_dirty=True;db.commit();db.refresh(link);return out({"id":link.id,"roleId":link.role_id,"excerptId":link.excerpt_id,"usages":link.usages,"confirmed":link.confirmed,"note":link.note},"素材已关联到角色")
@app.delete("/api/role-material-roles/{role_id}/links/{excerpt_id}")
def material_role_link_delete(role_id:str,excerpt_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);role=work_role_for_work(db,work,role_id);reject_preset_role_material_change(role);link=db.query(models.RoleMaterialLink).filter_by(role_id=role.id,excerpt_id=excerpt_id).first()
 if not link:raise HTTPException(404,"素材关联不存在")
 db.delete(link);role.material_dirty=True;db.commit();return out({},"素材关联已移除")
@app.patch("/api/role-material-roles/{role_id}/sets")
def material_role_sets_update(role_id:str,body:RoleMaterialSetAssociationRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);role=work_role_for_work(db,work,role_id);reject_preset_role_material_change(role);set_ids=list(dict.fromkeys(body.set_ids));count=db.query(models.RoleMaterialSet).filter(models.RoleMaterialSet.work_id==work.id,models.RoleMaterialSet.id.in_(set_ids)).count()
 if count!=len(set_ids):raise HTTPException(400,"包含不属于当前素材库的素材集")
 if role.material_update_status in {"queued","running"}:raise HTTPException(409,"角色正在更新，完成后再修改关联素材集")
 role.material_set_ids=set_ids;role.material_dirty=True;db.commit();db.refresh(role)
 if set_ids:enqueue_build_llm_worker(run_material_embeddings,set_ids)
 return out({"roleId":role.id,"setIds":role.material_set_ids or []},"角色素材集关联已更新")
@app.post("/api/role-material-roles/{role_id}/refresh")
def material_role_refresh(role_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);role=work_role_for_work(db,work,role_id);reject_preset_role_material_change(role)
 if role.material_update_status in {"queued","running"}:return out(work_role(role,db),"角色正在更新")
 if not role.material_set_ids:raise HTTPException(400,"请先关联至少一个素材集")
 role.material_update_status,role.material_update_error="queued","";db.commit();db.refresh(role);enqueue_build_llm_worker(run_material_role_refresh,role.id)
 return out(work_role(role,db),"角色更新已开始")
@app.get("/api/role-material-roles/{role_id}/links")
def material_role_links(role_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);role=work_role_for_work(db,work,role_id);rows=db.query(models.RoleMaterialLink).filter_by(role_id=role.id).all();return out([{"id":row.id,"excerptId":row.excerpt_id,"usages":row.usages or [],"confirmed":row.confirmed,"note":row.note} for row in rows])
@app.post("/api/role-material-roles/{role_id}/draft")
async def material_role_draft(role_id:str,body:RoleMaterialDraftRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=role_material_library(db,current_user);role=work_role_for_work(db,work,role_id);links=db.query(models.RoleMaterialLink).filter_by(role_id=role.id,confirmed=True).all();evidence=[]
 if links:
  excerpts=[(link,material_excerpt_for_library(db,work,link.excerpt_id)) for link in links if "exclude" not in (link.usages or [])]
 else:
  query=db.query(models.RoleMaterialExcerpt).join(models.RoleMaterialSet).filter(models.RoleMaterialSet.work_id==work.id,models.RoleMaterialExcerpt.observed_speaker_name==role.name)
  if role.material_set_ids:query=query.filter(models.RoleMaterialExcerpt.set_id.in_(role.material_set_ids))
  excerpts=[(None,item) for item in query.order_by(models.RoleMaterialExcerpt.created_at.asc(),models.RoleMaterialExcerpt.sequence.asc()).all()]
 for link,excerpt in excerpts:
  evidence.append({"usages":(link.usages if link else ["persona","speech_style"]) or [],"speaker":excerpt.observed_speaker_name,"text":excerpt.text,"type":excerpt.message_type})
 if not evidence:raise HTTPException(400,"请至少确认一条未排除的素材后再生成角色卡")
 prompt=render_role_material_draft_prompt(body.name.strip(),clean_work_role_aliases(body.name.strip(),body.aliases),evidence)
 data=await private_json_completion(db,prompt,stage="role_material_card_draft")
 return out({"name":body.name.strip(),"aliases":clean_work_role_aliases(body.name.strip(),body.aliases),"background":str(data.get("background") or "")[:1200],"appearance":str(data.get("appearance") or "")[:800],"personality":str(data.get("personality") or "")[:800],"speechStyle":str(data.get("speechStyle") or "")[:800],"dialogueExamples":data.get("dialogueExamples") if isinstance(data.get("dialogueExamples"),list) else [],"toConfirm":data.get("toConfirm") if isinstance(data.get("toConfirm"),list) else []},"人物卡草稿已生成；确认保存前不会覆盖现有角色卡")
@app.post("/api/works")
def work_create(body:WorkCreateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=models.Work(platform_user_id=current_user.platform_user_id,title=body.title.strip(),work_type="original_story",summary=body.summary.strip(),settings={"genre":body.genre,"world":body.world,"playerIdentity":body.player_identity,"openingScene":body.opening_scene,"tone":body.tone});db.add(w);db.commit();db.refresh(w);return out(wd(w),"原创故事已创建")
def enqueue_transfer(job,*args):
 def run():
  db=SessionLocal()
  try:job(db,*args)
  finally:db.close()
 TRANSFER_WORKERS.submit(run)
@app.get("/api/transfer-tasks")
def transfer_tasks(current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 rows=db.query(models.WorkTransferTask).filter_by(platform_user_id=current_user.platform_user_id).order_by(models.WorkTransferTask.updated_at.desc()).limit(30).all();return out([task_data(x,TRANSFER_DIR) for x in rows])
@app.post("/api/transfer-tasks/{task_id}/retry")
def transfer_task_retry(task_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 task=db.query(models.WorkTransferTask).filter_by(id=task_id,platform_user_id=current_user.platform_user_id).first()
 if not task:raise HTTPException(404,"任务不存在")
 if task.status not in {"failed","cancelled"}:raise HTTPException(409,"仅失败或已取消的任务可以重试")
 task.status,task.stage,task.error,task.processed="queued","排队中","",0;db.commit()
 if task.task_type=="export":enqueue_transfer(export_work,task.id,ROLE_ASSET_DIR,TRANSFER_DIR)
 else:enqueue_transfer(import_work,task.id,TRANSFER_DIR,ROLE_ASSET_DIR)
 return out(task_data(task,TRANSFER_DIR),"任务已重新加入队列")
@app.delete("/api/transfer-tasks/{task_id}")
def transfer_task_cancel(task_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 task=db.query(models.WorkTransferTask).filter_by(id=task_id,platform_user_id=current_user.platform_user_id).first()
 if not task:raise HTTPException(404,"任务不存在")
 if task.status!="queued":raise HTTPException(409,"只能取消排队中的任务")
 task.status,task.stage="cancelled","已取消";db.commit();return out(task_data(task,TRANSFER_DIR),"任务已取消")
@app.post("/api/works/{work_id}/export")
def work_export(work_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);task=models.WorkTransferTask(platform_user_id=current_user.platform_user_id,work_id=w.id,task_type="export");db.add(task);db.commit();db.refresh(task);enqueue_transfer(export_work,task.id,ROLE_ASSET_DIR,TRANSFER_DIR);return out(task_data(task,TRANSFER_DIR),"作品导出已加入任务中心")
@app.post("/api/works/package-import")
async def work_package_import(file:UploadFile=File(...),current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 if not (file.filename or "").endswith(".zip"):raise HTTPException(400,"请选择作品导出包（.zip）")
 raw=await file.read()
 if not raw or len(raw)>200*1024*1024:raise HTTPException(400,"作品包不能为空且不得超过 200MB")
 task=models.WorkTransferTask(platform_user_id=current_user.platform_user_id,task_type="import");db.add(task);db.flush();name=f"{task.id}.zip";(TRANSFER_DIR/name).write_bytes(raw);task.input_path=name;db.commit();db.refresh(task);enqueue_transfer(import_work,task.id,TRANSFER_DIR,ROLE_ASSET_DIR);return out(task_data(task,TRANSFER_DIR),"作品导入已加入任务中心")
@app.get("/api/profile")
def user_profile_get(current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 profile=db.get(models.UserProfile,1) or models.UserProfile(id=1)
 if not db.get(models.UserProfile,1):db.add(profile);db.commit()
 return out({"identity":profile.identity,"gender":profile.gender,"age":profile.age,"description":profile.description})
@app.patch("/api/profile")
def user_profile_set(body:UserProfileUpdateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 profile=db.get(models.UserProfile,1) or models.UserProfile(id=1);db.add(profile);profile.identity,profile.gender,profile.age,profile.description=body.identity.strip(),body.gender.strip(),body.age.strip(),body.description.strip();db.commit();return out({"identity":profile.identity,"gender":profile.gender,"age":profile.age,"description":profile.description},"我的身份设定已保存")
@app.post("/api/works/import")
async def work_import(work_type:str=Form(...),title:str=Form(""),file:UploadFile=File(...),current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 if work_type not in {"imported_novel","imported_screenwork"}:raise HTTPException(400,"不支持的导入类型")
 raw=await file.read()
 if not raw or len(raw)>20*1024*1024:raise HTTPException(400,"文件不能为空且不得超过 20MB")
 rows=split_source_document(file.filename or "import.txt",raw)
 if not rows:raise HTTPException(400,"未识别到可用文本")
 w=models.Work(platform_user_id=current_user.platform_user_id,title=(title.strip() or (file.filename or "未命名导入").rsplit(".",1)[0])[:160],work_type=work_type,summary="私有导入资料，仅自己可体验",settings={"filename":file.filename or ""});db.add(w);db.flush();db.add_all([models.SourceSegment(work_id=w.id,sequence=i,title=a,content=b) for i,(a,b) in enumerate(rows,1)]);db.commit();return out(wd(w,{"segments":len(rows)}),f"已导入 {len(rows)} 个资料片段")
@app.get("/api/works/{work_id}")
def work_get(work_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
    w=owned(db,work_id,current_user);segments=db.query(models.SourceSegment).filter_by(work_id=w.id).count();scripts=db.query(models.ExperienceScript).filter_by(work_id=w.id).order_by(models.ExperienceScript.created_at.desc()).all();sessions=db.query(models.ExperienceSession).filter_by(work_id=w.id).order_by(models.ExperienceSession.updated_at.desc()).all();runs={x.script_id:x for x in db.query(models.ExperienceBuildRun).filter_by(work_id=w.id).all()};return out({**wd(w,{"segments":segments,"scripts":len(scripts)}),"scripts":[{**sd(x,sum(y.script_id==x.id for y in sessions)),"build":({"status":runs[x.id].status,"stage":runs[x.id].stage,"processed":runs[x.id].processed,"total":runs[x.id].total,"error":runs[x.id].error} if x.id in runs else None)} for x in scripts],"sessions":[sess(x) for x in sessions]})
@app.delete("/api/works/{work_id}")
def work_delete(work_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);db.delete(w);db.commit();return out({"id":work_id},"作品及其体验记录已删除")
@app.get("/api/works/{work_id}/segments")
def work_segments(work_id:str,page:int=1,page_size:int=20,start_sequence:int|None=None,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
    w=owned(db,work_id,current_user);page=max(1,page);page_size=min(50,max(10,page_size));query=db.query(models.SourceSegment).filter_by(work_id=w.id)
    if start_sequence is not None:
        rows=query.filter(models.SourceSegment.sequence>=max(1,start_sequence)).order_by(models.SourceSegment.sequence).limit(page_size).all();return out({"items":[{"id":x.id,"sequence":x.sequence,"title":x.title,"content":x.content} for x in rows],"page":1,"pageSize":page_size,"total":len(rows),"totalPages":1})
    total=query.count();rows=query.order_by(models.SourceSegment.sequence).offset((page-1)*page_size).limit(page_size).all();return out({"items":[{"id":x.id,"sequence":x.sequence,"title":x.title,"content":x.content} for x in rows],"page":page,"pageSize":page_size,"total":total,"totalPages":max(1,(total+page_size-1)//page_size)})
@app.post("/api/works/{work_id}/rag-index")
def rag_index_build(work_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user)
 if w.work_type=="original_story":raise HTTPException(400,"原创故事暂不支持原文知识库")
 if w.rag_status=="building":return out(wd(w),"角色知识库正在构建")
 w.rag_status,w.rag_error="queued","";db.commit();enqueue_build_llm_worker(run_work_rag_build,w.id);return out(wd(w),"已开始构建角色知识库")
@app.get("/api/works/{work_id}/rag-index/preview")
def rag_index_preview(work_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user)
 if w.work_type=="original_story":raise HTTPException(400,"原创故事暂不支持原文知识库")
 return out({**work_rag_index_progress(db,w),"status":w.rag_status},"知识库构建预览")
def work_role_for_work(db,work,role_id):
 role=db.query(models.WorkRole).filter_by(id=role_id,work_id=work.id).first()
 if not role:raise HTTPException(404,"角色卡不存在")
 return role

def reject_preset_role_change(role):
 if role.is_preset:raise HTTPException(403,"预置角色不可修改")

def reject_preset_role_material_change(role):
 if role.is_preset:raise HTTPException(403,"预置角色不可添加或修改素材集")

def chat_contact_data(db,role,source):
 owner=db.query(models.Work).filter_by(id=role.work_id).first()
 chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
 wechat=db.query(models.WeChatConversation).order_by(models.WeChatConversation.created_at.asc()).first()
 history=normalize_role_chat_history(chat.history) if chat else []
 last=next((item for item in reversed(history) if str(item.get("content") or "").strip()),None)
 return {"id":f"{source}:{role.id}","roleId":role.id,"source":source,"name":role.name,"aliases":role.aliases or [],"identity":role.identity or "","background":role.background or "","personality":role.personality or "","speechStyle":role.speech_style or "","workTitle":owner.title if owner and source=="plot" else "角色素材库","ownerWorkId":owner.id if owner else "","imageUrl":work_role(role).get("imageUrl",""),"hasSession":bool(chat),"wechatActive":bool(wechat and chat and wechat.mode=="role_chat" and wechat.active_session_id==chat.id),"lastMessage":str(last.get("content") or "") if last else "","updatedAt":chat.updated_at.isoformat() if chat and chat.updated_at else None}

def chat_contact_for_work(db,work,contact_id,current_user):
 source,separator,role_id=contact_id.partition(":")
 if not separator or source not in {"plot","material"} or not role_id:raise HTTPException(404,"聊天联系人不存在")
 if source=="material":
  owner=role_material_library(db,current_user)
  role=db.query(models.WorkRole).filter_by(id=role_id,work_id=owner.id).first()
 else:
  role=db.query(models.WorkRole).join(models.Work,models.Work.id==models.WorkRole.work_id).filter(models.WorkRole.id==role_id,models.Work.platform_user_id==current_user.platform_user_id,models.Work.work_type!=ROLE_MATERIAL_LIBRARY_TYPE).first()
 if not role:raise HTTPException(404,"聊天联系人不存在")
 owner=db.query(models.Work).filter_by(id=role.work_id).first() if source=="plot" else owner
 return role,owner,source

@app.get("/api/works/{work_id}/chat/contacts")
def work_chat_contacts(work_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=owned(db,work_id,current_user)
 library=role_material_library(db,current_user)
 # 角色素材库本身不是作品，不应把同一批素材角色再次当作“剧情角色”返回。
 plot_query=db.query(models.WorkRole).join(models.Work,models.Work.id==models.WorkRole.work_id).filter(models.Work.platform_user_id==current_user.platform_user_id,models.Work.work_type!=ROLE_MATERIAL_LIBRARY_TYPE)
 if work.id!=library.id:
  plot_query=plot_query.filter(models.WorkRole.work_id==work.id)
 else:
  # 素材角色聊天只带入已经开启唯一会话的剧情角色，避免把全部剧情角色当成可选联系人。
  plot_query=plot_query.join(models.WorkRoleChatSession,models.WorkRoleChatSession.role_id==models.WorkRole.id)
 rows=[chat_contact_data(db,row,"plot") for row in plot_query.all()]
 rows.extend(chat_contact_data(db,row,"material") for row in db.query(models.WorkRole).filter_by(work_id=library.id).all())
 rows.sort(key=lambda item:(item["updatedAt"] is not None,item["updatedAt"] or ""),reverse=True)
 return out(rows,"统一聊天联系人")

@app.get("/api/works/{work_id}/chat/contacts/{contact_id}")
def work_chat_contact_get(work_id:str,contact_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=owned(db,work_id,current_user);role,_,source=chat_contact_for_work(db,work,contact_id,current_user);chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
 if not chat:raise HTTPException(404,"该角色尚未建立会话")
 return out({"contact":chat_contact_data(db,role,source),"session":role_conversation(chat,True,db)},"角色唯一会话")

@app.post("/api/works/{work_id}/chat/contacts/{contact_id}")
def work_chat_contact_create(work_id:str,contact_id:str,body:WorkRoleChatCreateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=owned(db,work_id,current_user);role,_,source=chat_contact_for_work(db,work,contact_id,current_user)
 if db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first():raise HTTPException(409,"该角色已有唯一会话")
 chat=models.WorkRoleChatSession(role_id=role.id,user_setting=body.user_setting.strip());db.add(chat);db.commit();db.refresh(chat)
 return out({"contact":chat_contact_data(db,role,source),"session":role_conversation(chat,True,db)},"角色唯一会话已创建")

@app.patch("/api/works/{work_id}/chat/contacts/{contact_id}")
def work_chat_contact_update(work_id:str,contact_id:str,body:WorkRoleChatCreateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=owned(db,work_id,current_user);role,_,source=chat_contact_for_work(db,work,contact_id,current_user);chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
 if not chat:raise HTTPException(404,"该角色尚未建立会话")
 chat.user_setting=body.user_setting.strip();db.commit();db.refresh(chat);return out({"contact":chat_contact_data(db,role,source),"session":role_conversation(chat,True,db)},"聊天设定已保存")

@app.delete("/api/works/{work_id}/chat/contacts/{contact_id}")
def work_chat_contact_delete(work_id:str,contact_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=owned(db,work_id,current_user);role,_,_=chat_contact_for_work(db,work,contact_id,current_user);chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
 if not chat:raise HTTPException(404,"该角色尚未建立会话")
 db.delete(chat);db.commit();return out({"id":contact_id},"角色会话已删除")

@app.post("/api/works/{work_id}/chat/contacts/{contact_id}/reset")
def work_chat_contact_reset(work_id:str,contact_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=owned(db,work_id,current_user);role,_,source=chat_contact_for_work(db,work,contact_id,current_user);chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
 if not chat:raise HTTPException(404,"该角色尚未建立会话")
 chat.history=[];chat.turn=0;chat.memory_summary="";chat.summary_cursor=0;db.commit();db.refresh(chat)
 return out({"contact":chat_contact_data(db,role,source),"session":role_conversation(chat,True,db)},"唯一会话已重置")

@app.post("/api/works/{work_id}/chat/contacts/{contact_id}/turn")
async def work_chat_contact_turn(work_id:str,contact_id:str,body:RoleConversationTurnRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=owned(db,work_id,current_user);role,owner,source=chat_contact_for_work(db,work,contact_id,current_user)
 if source=="plot" and owner.work_type not in {"original_story",ROLE_MATERIAL_LIBRARY_TYPE} and owner.rag_status!="ready":raise HTTPException(409,"请先在来源资料中构建完成角色知识库")
 chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
 if not chat:raise HTTPException(404,"该角色尚未建立会话")
 history=list(chat.history or [])
 if history and history[-1].get("status")=="generating":raise HTTPException(409,"上一条对话仍在生成中")
 user_message=role_chat_message("user",body.message.strip())
 chat.history=history+[user_message,role_chat_message("assistant","",status="generating")];chat.updated_at=datetime.now(timezone.utc);db.commit()
 try:
  if source=="material":
   replies,model,sticker_type=_unpack_material_chat_reply(await work_role_material_chat_reply(db,owner,role,history,body.message.strip(),chat.memory_summary or "",chat.summary_cursor or 0,chat.user_setting or ""))
   await persist_material_role_reply(db,chat,history+[user_message],replies,model,sticker_type,role.name)
  else:
   reply,model,sticker_type=await work_role_chat_reply(db,owner,role,history,body.message.strip(),chat.memory_summary or "",chat.summary_cursor or 0,chat.user_setting or "")
   await persist_material_role_reply(db,chat,history+[user_message],reply,model,sticker_type,role.name)
  chat.turn+=1;await compact_role_chat_memory(db,chat,role);chat.updated_at=datetime.now(timezone.utc);db.commit();db.refresh(chat)
  return out({"contact":chat_contact_data(db,role,source),"session":role_conversation(chat,True,db)},"角色回复完成")
 except Exception as exc:
  db.rollback();chat=db.get(models.WorkRoleChatSession,chat.id)
  if chat:
   failed_history=list(chat.history or [])
   if failed_history and failed_history[-1].get("status")=="generating":chat.history=failed_history[:-1]+[role_chat_message("assistant","",status="failed",error=str(exc))];chat.updated_at=datetime.now(timezone.utc);db.commit()
  raise HTTPException(502,f"角色回复失败：{exc}") from exc
def validate_work_role_memory(db,work,chapter):
 if work.work_type in {"original_story",ROLE_MATERIAL_LIBRARY_TYPE}:
  if chapter:raise HTTPException(400,"原创故事暂不支持章节记忆点")
  return
 if not chapter:raise HTTPException(400,"请选择角色记忆截至的章节")
 if not db.query(models.SourceSegment).filter_by(work_id=work.id,sequence=chapter).first():raise HTTPException(400,"记忆点章节不存在")
def clean_work_role_aliases(name,aliases):
 values=[]
 for item in aliases or []:
  for value in re.split(r"[、,，]",str(item)):
   value=value.strip()
   if value and value!=name and value not in values:values.append(value[:80])
 return values
@app.get("/api/works/{work_id}/roles")
def work_roles(work_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);chats={row.role_id:row for row in db.query(models.WorkRoleChatSession).join(models.WorkRole).filter(models.WorkRole.work_id==w.id).all()};return out([{**work_role(row,db),"hasChat":row.id in chats,"chatUpdatedAt":chats[row.id].updated_at.isoformat() if row.id in chats and chats[row.id].updated_at else None} for row in db.query(models.WorkRole).filter_by(work_id=w.id).order_by(models.WorkRole.updated_at.desc()).all()],"作品角色卡")
@app.post("/api/works/{work_id}/roles")
def work_role_create(work_id:str,body:WorkRoleUpsertRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);validate_work_role_memory(db,w,body.memory_chapter);name=body.name.strip()
 if w.work_type==ROLE_MATERIAL_LIBRARY_TYPE and name in {"五条悟","五条 悟","Gojo Satoru","Satoru Gojo"}:raise HTTPException(409,"五条悟是预置角色，不可重复创建")
 source_kind="material" if w.work_type==ROLE_MATERIAL_LIBRARY_TYPE else "source";role=models.WorkRole(work_id=w.id,name=name,aliases=clean_work_role_aliases(name,body.aliases),identity=body.identity.strip(),personality=body.personality.strip(),speech_style=body.speech_style.strip(),appearance=body.appearance.strip(),background=body.background.strip(),memory_chapter=body.memory_chapter,source_kind=source_kind,dialogue_examples=[] if source_kind=="material" else body.dialogue_examples[:12]);db.add(role);db.commit();db.refresh(role);return out(work_role(role,db),"角色卡已创建")
@app.patch("/api/works/{work_id}/roles/{role_id}")
def work_role_update(work_id:str,role_id:str,body:WorkRoleUpsertRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);role=work_role_for_work(db,w,role_id);reject_preset_role_change(role);validate_work_role_memory(db,w,body.memory_chapter);memory_changed=role.memory_chapter!=body.memory_chapter;name=body.name.strip();role.name,role.aliases,role.identity,role.personality,role.speech_style,role.appearance,role.background,role.memory_chapter,role.dialogue_examples,role.material_dirty=name,clean_work_role_aliases(name,body.aliases),body.identity.strip(),body.personality.strip(),body.speech_style.strip(),body.appearance.strip(),body.background.strip(),body.memory_chapter,[] if role.source_kind=="material" else body.dialogue_examples[:12],False
 if memory_changed:
  chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
  if chat:chat.history=[];chat.turn=0;chat.memory_summary="";chat.summary_cursor=0
 db.commit();db.refresh(role);return out(work_role(role,db),"记忆点已变更，唯一会话已重置" if memory_changed else "角色卡已保存")
@app.delete("/api/works/{work_id}/roles/{role_id}")
def work_role_delete(work_id:str,role_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);role=work_role_for_work(db,w,role_id);reject_preset_role_change(role)
 if role.image_path:
  path=ROLE_ASSET_DIR/role.image_path
  if path.exists():path.unlink()
 db.delete(role);db.commit();return out({"id":role_id},"角色卡及其唯一会话已删除；素材原文仍保留")
@app.post("/api/works/{work_id}/roles/extract")
async def work_role_extract(work_id:str,body:WorkRoleExtractRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user)
 if w.work_type=="original_story":raise HTTPException(400,"原创作品没有可供原文提取的章节资料")
 validate_work_role_memory(db,w,body.memory_chapter);name=body.name.strip();aliases=clean_work_role_aliases(name,body.aliases)
 existing=db.query(models.WorkRole).filter_by(work_id=w.id,name=name).filter(models.WorkRole.extraction_status.in_(("queued","running"))).first()
 if existing:raise HTTPException(409,"该角色卡正在提取中，请稍候")
 role=models.WorkRole(work_id=w.id,name=name,aliases=aliases,memory_chapter=body.memory_chapter,source_kind="source",extraction_status="queued",extraction_stage="排队中",extraction_task_id="")
 db.add(role);db.commit();db.refresh(role);role.extraction_task_id=role.id;db.commit();db.refresh(role)
 enqueue_build_llm_worker(run_work_role_extraction,role.id)
 return out(work_role(role,db),"角色卡已创建，正在后台提取")
@app.post("/api/works/{work_id}/roles/extract/evidence-preview")
async def work_role_extract_evidence_preview(work_id:str,body:WorkRoleEvidencePreviewRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user)
 if w.work_type in {"original_story",ROLE_MATERIAL_LIBRARY_TYPE}:raise HTTPException(400,"当前作品没有可检索的小说原文")
 name=body.name.strip();aliases=clean_work_role_aliases(name,body.aliases)
 memory_chapter=db.query(models.SourceSegment).filter_by(work_id=w.id).order_by(models.SourceSegment.sequence.desc()).with_entities(models.SourceSegment.sequence).first()
 if not memory_chapter:raise HTTPException(404,"当前作品没有可检索的章节资料")
 grouped=await retrieve_work_role_extraction_evidence_by_field(db,w,memory_chapter[0],name,aliases)
 items=[];seen=set()
 for field,rows in grouped.items():
  for row in rows:
   key=(row.get("chapter"),row.get("chunk"),str(row.get("content") or "")[:160])
   if key in seen:continue
   seen.add(key);items.append({**row,"field":field})
 items.sort(key=lambda row:(-float(row.get("score") or 0),int(row.get("chapter") or 0),int(row.get("chunk") or 0)))
 return out({"name":name,"aliases":aliases,"memoryChapter":memory_chapter[0],"items":items[:5]},"已返回角色原文 Top 5 证据片段")
@app.post("/api/works/{work_id}/roles/{role_id}/extract/retry")
def work_role_extract_retry(work_id:str,role_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);role=work_role_for_work(db,w,role_id)
 if role.source_kind!="source":raise HTTPException(400,"仅支持重试小说原文角色提取")
 if role.extraction_status in {"queued","running"}:raise HTTPException(409,"该角色卡正在提取中，请稍候")
 role.extraction_status,role.extraction_stage,role.extraction_error="queued","排队中","";role.extraction_task_id=role.id;db.commit();db.refresh(role)
 enqueue_build_llm_worker(run_work_role_extraction,role.id)
 return out(work_role(role,db),"已重新开始提取")
@app.post("/api/works/{work_id}/roles/{role_id}/image")
async def work_role_image(work_id:str,role_id:str,file:UploadFile=File(...),current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);role=work_role_for_work(db,w,role_id);reject_preset_role_change(role);raw=await file.read();suffix={"image/jpeg":".jpg","image/png":".png","image/webp":".webp","image/gif":".gif"}.get(file.content_type or "")
 if not suffix:raise HTTPException(400,"仅支持 JPG、PNG、WebP 或 GIF 图片")
 if not raw or len(raw)>5*1024*1024:raise HTTPException(400,"图片不能为空且不得超过 5MB")
 path=f"work-role-{role.id}{suffix}";(ROLE_ASSET_DIR/path).write_bytes(raw);role.image_path=path;db.commit();db.refresh(role);return out(work_role(role,db),"角色参考图已上传")

@app.post("/api/works/{work_id}/roles/{role_id}/sticker-categories")
def work_role_sticker_category_create(work_id:str,role_id:str,body:RoleStickerCategoryRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=owned(db,work_id,current_user);role=work_role_for_work(db,work,role_id);name=body.name.strip()
 if name in {item["name"] for item in role_sticker_categories(db,role)}:raise HTTPException(409,"该角色已有同名表情包分类")
 row=models.RoleStickerCategory(role_id=role.id,name=name,description=body.description.strip());db.add(row);db.commit();db.refresh(row);return out({"id":row.id,"name":row.name,"description":row.description,"images":[],"custom":True},"表情包分类已创建")

@app.post("/api/works/{work_id}/roles/{role_id}/stickers")
async def work_role_sticker_upload(work_id:str,role_id:str,category:str=Form(...),file:UploadFile=File(...),current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=owned(db,work_id,current_user);role=work_role_for_work(db,work,role_id);category=category.strip()
 if category not in {item["name"] for item in role_sticker_categories(db,role)}:raise HTTPException(400,"不支持的表情包分类，请先创建分类")
 suffix={"image/jpeg":".jpg","image/png":".png","image/webp":".webp","image/gif":".gif"}.get(file.content_type or "")
 if not suffix:raise HTTPException(400,"仅支持 JPG、PNG、WebP 或 GIF 图片")
 raw=await file.read()
 if not raw or len(raw)>8*1024*1024:raise HTTPException(400,"图片不能为空且不得超过 8MB")
 asset=models.RoleStickerAsset(role_id=role.id,category=category,original_name=file.filename or "表情包",mime_type=file.content_type or "",sort_order=db.query(models.RoleStickerAsset).filter_by(role_id=role.id,category=category).count())
 db.add(asset);db.flush();relative=Path(role.id)/f"{asset.id}{suffix}";path=ROLE_STICKER_DIR/relative;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw);asset.file_path=relative.as_posix();db.commit();db.refresh(asset)
 return out(role_sticker_asset_data(asset),"表情包已上传")

@app.delete("/api/works/{work_id}/roles/{role_id}/stickers/{asset_id}")
def work_role_sticker_delete(work_id:str,role_id:str,asset_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=owned(db,work_id,current_user);role=work_role_for_work(db,work,role_id);asset=db.query(models.RoleStickerAsset).filter_by(id=asset_id,role_id=role.id).first()
 if not asset:raise HTTPException(404,"表情包不存在")
 path=ROLE_STICKER_DIR/asset.file_path
 if path.is_file():path.unlink()
 db.delete(asset);db.commit();return out({"id":asset_id},"表情包已删除")

@app.delete("/api/works/{work_id}/roles/{role_id}/sticker-categories/{category_id}")
def work_role_sticker_category_delete(work_id:str,role_id:str,category_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 work=owned(db,work_id,current_user);role=work_role_for_work(db,work,role_id);category=db.query(models.RoleStickerCategory).filter_by(id=category_id,role_id=role.id).first()
 if not category:raise HTTPException(404,"自定义表情包分类不存在")
 for asset in db.query(models.RoleStickerAsset).filter_by(role_id=role.id,category=category.name).all():
  path=ROLE_STICKER_DIR/asset.file_path
  if path.is_file():path.unlink()
  db.delete(asset)
 db.delete(category);db.commit();return out({"id":category_id},"表情包分类已删除")
@app.get("/api/works/{work_id}/roles/{role_id}/chat")
def work_role_chat_get(work_id:str,role_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);role=work_role_for_work(db,w,role_id);chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
 if not chat:raise HTTPException(404,"该角色尚未建立会话")
 return out(role_conversation(chat,True,db),"角色唯一会话")
@app.post("/api/works/{work_id}/roles/{role_id}/chat")
def work_role_chat_create(work_id:str,role_id:str,body:WorkRoleChatCreateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);role=work_role_for_work(db,w,role_id)
 if db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first():raise HTTPException(409,"该角色已有唯一会话")
 chat=models.WorkRoleChatSession(role_id=role.id,user_setting=body.user_setting.strip());db.add(chat);db.commit();db.refresh(chat);return out(role_conversation(chat,True,db),"角色唯一会话已创建")
@app.patch("/api/works/{work_id}/roles/{role_id}/chat")
def work_role_chat_update(work_id:str,role_id:str,body:WorkRoleChatCreateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);role=work_role_for_work(db,w,role_id);chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
 if not chat:raise HTTPException(404,"该角色尚未建立会话")
 chat.user_setting=body.user_setting.strip();db.commit();db.refresh(chat);return out(role_conversation(chat,True,db),"聊天用户设定已保存")
@app.delete("/api/works/{work_id}/roles/{role_id}/chat")
def work_role_chat_delete(work_id:str,role_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);role=work_role_for_work(db,w,role_id);chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
 if not chat:raise HTTPException(404,"该角色尚未建立会话")
 db.delete(chat);db.commit();return out({},"角色会话已删除")
@app.post("/api/works/{work_id}/roles/{role_id}/chat/reset")
def work_role_chat_reset(work_id:str,role_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);role=work_role_for_work(db,w,role_id);chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
 if not chat:raise HTTPException(404,"该角色尚未建立会话")
 else:chat.history=[];chat.turn=0;chat.memory_summary="";chat.summary_cursor=0
 db.commit();db.refresh(chat);return out(role_conversation(chat,True,db),"唯一会话已重置")
@app.post("/api/works/{work_id}/roles/{role_id}/chat/turn")
async def work_role_chat_turn(work_id:str,role_id:str,body:RoleConversationTurnRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);role=work_role_for_work(db,w,role_id)
 if w.work_type not in {"original_story",ROLE_MATERIAL_LIBRARY_TYPE} and w.rag_status!="ready":raise HTTPException(409,"请先在来源资料中构建完成角色知识库")
 chat=db.query(models.WorkRoleChatSession).filter_by(role_id=role.id).first()
 if not chat:raise HTTPException(404,"该角色尚未建立会话")
 history=list(chat.history or [])
 if history and history[-1].get("status")=="generating":raise HTTPException(409,"上一条对话仍在生成中")
 user_message=role_chat_message("user",body.message.strip())
 chat.history=history+[user_message,role_chat_message("assistant","",status="generating")];chat.updated_at=datetime.now(timezone.utc);db.commit()
 try:
  if role.source_kind=="material":
   replies,model,sticker_type=_unpack_material_chat_reply(await work_role_material_chat_reply(db,w,role,history,body.message.strip(),chat.memory_summary or "",chat.summary_cursor or 0,chat.user_setting or ""))
   await persist_material_role_reply(db,chat,history+[user_message],replies,model,sticker_type,role.name)
  else:
   reply,model,sticker_type=await work_role_chat_reply(db,w,role,history,body.message.strip(),chat.memory_summary or "",chat.summary_cursor or 0,chat.user_setting or "")
   await persist_material_role_reply(db,chat,history+[user_message],reply,model,sticker_type,role.name)
  chat.turn+=1;await compact_role_chat_memory(db,chat,role);chat.updated_at=datetime.now(timezone.utc);db.commit();db.refresh(chat)
  return out(role_conversation(chat,True,db),"角色回复完成")
 except Exception as exc:
  db.rollback();chat=db.get(models.WorkRoleChatSession,chat.id)
  if chat:
   failed_history=list(chat.history or [])
   if failed_history and failed_history[-1].get("status")=="generating":chat.history=failed_history[:-1]+[role_chat_message("assistant","",status="failed",error=str(exc))];chat.updated_at=datetime.now(timezone.utc);db.commit()
  raise HTTPException(502,f"角色回复失败：{exc}") from exc
@app.patch("/api/works/{work_id}")
def work_update(work_id:str,body:WorkUpdateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user)
 if w.work_type!="original_story":raise HTTPException(409,"导入资料不能改写原作；请在副本中配置范围和视角")
 w.title=body.title.strip();w.summary=body.summary.strip();w.settings={"genre":body.genre,"world":body.world,"playerIdentity":body.player_identity,"openingScene":body.opening_scene,"tone":body.tone};db.commit();return out(wd(w),"故事设定已保存")
@app.post("/api/works/{work_id}/scripts")
async def script_create(work_id:str,body:ExperienceScriptCreateRequest,background_tasks:BackgroundTasks,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);parts=[]
 if w.work_type!="original_story":
  if not body.start_sequence or not body.end_sequence or body.start_sequence>body.end_sequence or body.end_sequence-body.start_sequence>=30:raise HTTPException(400,"请选择连续且不超过 30 个片段的范围")
  parts=db.query(models.SourceSegment).filter(models.SourceSegment.work_id==w.id,models.SourceSegment.sequence>=body.start_sequence,models.SourceSegment.sequence<=body.end_sequence).order_by(models.SourceSegment.sequence).all()
  if len(parts)!=body.end_sequence-body.start_sequence+1:raise HTTPException(400,"范围中存在缺失片段")
 count=db.query(models.ExperienceScript).filter_by(work_id=w.id).count();title=body.title.strip() or (f"第{body.start_sequence}—{body.end_sequence}段体验" if parts else "开局体验");player=body.player_identity.strip() or str((w.settings or {}).get("playerIdentity") or "");s=models.ExperienceScript(work_id=w.id,title=title,source_start=body.start_sequence,source_end=body.end_sequence,player_identity=player,perspective=body.perspective,version=count+1,status="queued" if parts else "ready",snapshot=snapshot(w,parts,player) if not parts else {});db.add(s);db.flush();run=None
 if parts:run=models.ExperienceBuildRun(work_id=w.id,script_id=s.id,status="queued",stage="queued",total=len(parts));db.add(run)
 db.commit();db.refresh(s)
 if run:background_tasks.add_task(run_experience_build_in_worker,run.id)
 return out({**sd(s),"build":{"status":run.status,"stage":run.stage,"processed":0,"total":run.total,"error":""} if run else None},"体验副本正在构建" if run else "体验副本已生成")
@app.get("/api/works/{work_id}/scripts/{script_id}/role-cards")
def script_role_cards(work_id:str,script_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);s=db.query(models.ExperienceScript).filter_by(id=script_id,work_id=w.id).first()
 if not s:raise HTTPException(404,"体验副本不存在")
 if s.status!="ready":raise HTTPException(409,"体验副本仍在构建中")
 seed_role_cards(db,w.id,s);return out([role_card(row) for row in db.query(models.ExperienceRoleCard).filter_by(work_id=w.id,script_id=s.id).order_by(models.ExperienceRoleCard.created_at).all()],"副本角色卡")
@app.post("/api/works/{work_id}/scripts/{script_id}/role-cards")
def role_card_create(work_id:str,script_id:str,body:RoleCardUpsertRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);s=db.query(models.ExperienceScript).filter_by(id=script_id,work_id=w.id).first()
 if not s:raise HTTPException(404,"体验副本不存在")
 card=models.ExperienceRoleCard(work_id=w.id,script_id=s.id,name=body.name.strip(),identity=body.identity.strip(),personality=body.personality.strip(),appearance=body.appearance.strip(),background=body.background.strip(),current_state=body.current_state.strip());db.add(card);db.commit();db.refresh(card);return out(role_card(card),"角色卡已创建")
@app.patch("/api/works/{work_id}/scripts/{script_id}/role-cards/{card_id}")
def role_card_update(work_id:str,script_id:str,card_id:str,body:RoleCardUpsertRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);_,card=role_card_for_script(db,w,script_id,card_id);card.name=body.name.strip();card.identity=body.identity.strip();card.personality=body.personality.strip();card.appearance=body.appearance.strip();card.background=body.background.strip();card.current_state=body.current_state.strip();db.commit();db.refresh(card);return out(role_card(card),"角色卡已保存")
@app.post("/api/works/{work_id}/scripts/{script_id}/role-cards/{card_id}/image")
async def role_card_image(work_id:str,script_id:str,card_id:str,slot:str="default",file:UploadFile=File(...),current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);_,card=role_card_for_script(db,w,script_id,card_id);raw=await file.read()
 if slot not in EMOTION_SLOTS:raise HTTPException(400,"不支持的固定情绪槽位")
 if not raw or len(raw)>5*1024*1024:raise HTTPException(400,"图片不能为空且不得超过 5MB")
 suffix={"image/jpeg":".jpg","image/png":".png","image/webp":".webp","image/gif":".gif"}.get(file.content_type or "")
 if not suffix:raise HTTPException(400,"仅支持 JPG、PNG、WebP 或 GIF 图片")
 path=f"{card.id}{suffix}" if slot=="default" else f"{card.id}-{slot}{suffix}"
 (ROLE_ASSET_DIR/path).write_bytes(raw)
 if slot=="default":card.image_path=path
 else:
  images=dict(card.emotion_images or {});images[slot]=path;card.emotion_images=images
 db.commit();db.refresh(card);return out(role_card(card),"角色形象已上传")
@app.post("/api/works/{work_id}/scripts/{script_id}/role-cards/{card_id}/generate-image")
async def role_card_image_generate(work_id:str,script_id:str,card_id:str,slot:str=Form("default"),description:str=Form(...,max_length=1600),reference_images:list[UploadFile]=File(...),current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);_,card=role_card_for_script(db,w,script_id,card_id)
 custom_item=next((item for item in custom_emotions(card) if item["id"]==slot),None)
 if slot not in EMOTION_SLOTS and not custom_item:raise HTTPException(400,"目标形象状态不存在")
 if not 1<=len(reference_images)<=3:raise HTTPException(400,"请上传 1—3 张参考图")
 references=[]
 for image in reference_images:
  raw=await image.read();mime_type=image.content_type or ""
  if mime_type not in {"image/jpeg","image/png","image/webp"}:raise HTTPException(400,"参考图仅支持 JPG、PNG 或 WebP")
  if not raw or len(raw)>5*1024*1024:raise HTTPException(400,"每张参考图不能为空且不得超过 5MB")
  references.append((mime_type,raw))
 state_description=(custom_item or {}).get("description") or (card.emotion_descriptions or {}).get(slot) or (card.appearance if slot=="default" else DEFAULT_EMOTION_DESCRIPTIONS.get(slot,""))
 prompt=f"""Use case: character-asset
Asset type: 可用于角色卡、桌宠与剧情插画参考的单角色正面全身立绘。
Input images: 图 1 至图 {len(references)} 均为同一角色的参考资料。服装款式、服装主色、饰品、脸型、发型、发色、年龄感与动漫画风必须严格以参考图为最高优先级；不得替换、改造或覆盖参考图的服装，不得将参考图中的人物拆分或混合成多个角色。
Character: 名称：{card.name}；身份：{card.identity or '未提供'}；外貌：{card.appearance or '未提供'}；当前状态：{card.current_state or '未提供'}；目标状态：{state_description}。
Additional direction: {description.strip()}。此项只允许补充表情、姿态、站姿与状态氛围；若它与参考图的服装、饰品或人物特征冲突，必须忽略冲突部分并保持参考图。
Primary request: 只生成这一名角色，完整全身、正面朝向镜头、自然站立、双手双脚完整可见，人物居中；人物本体与服装是唯一内容。
Background: 输出 PNG，必须具有真实透明 Alpha 背景。不得使用白色、纯色、渐变或虚化背景替代透明；不要场景、地面、家具、天空、投影、光晕、边框或任何道具。
Strict output rule: 禁止所有文字，包括标题、姓名、标签、签名、标志、水印、对话框；禁止额外人物、宠物、武器、特效；不要裁切、残缺肢体、侧身、背身或夸张透视。"""
 try:
  raw,content_type=await generate_role_image(db.get(models.LLMConfig,1),prompt,references)
 except Exception as exc:
  raise HTTPException(400,str(exc)) from exc
 suffix={"image/jpeg":".jpg","image/png":".png","image/webp":".webp"}.get(content_type,".png")
 path=f"{card.id}{suffix}" if slot=="default" else f"{card.id}-{slot}{suffix}";(ROLE_ASSET_DIR/path).write_bytes(raw)
 if slot=="default":card.image_path=path
 elif slot in EMOTION_SLOTS:
  images=dict(card.emotion_images or {});images[slot]=path;card.emotion_images=images
 else:
  items=[dict(item) for item in custom_emotions(card)]
  next(item for item in items if item["id"]==slot)["image_path"]=path;card.custom_emotions=items
 db.commit();db.refresh(card);return out(role_card(card),"角色形象已生成")
@app.delete("/api/works/{work_id}/scripts/{script_id}/role-cards/{card_id}/image")
def role_card_image_delete(work_id:str,script_id:str,card_id:str,slot:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);_,card=role_card_for_script(db,w,script_id,card_id)
 if slot not in EMOTION_SLOTS:raise HTTPException(400,"不支持的固定情绪槽位")
 if slot=="default":
  card.image_path="";db.commit();db.refresh(card);return out(role_card(card),"默认形象已移除")
 images=dict(card.emotion_images or {});images.pop(slot,None);card.emotion_images=images;db.commit();db.refresh(card);return out(role_card(card),"情绪形象已删除")
@app.patch("/api/works/{work_id}/scripts/{script_id}/role-cards/{card_id}/emotion-descriptions/{slot}")
def role_card_emotion_description_update(work_id:str,script_id:str,card_id:str,slot:str,body:RoleCardEmotionDescriptionRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);_,card=role_card_for_script(db,w,script_id,card_id)
 if slot not in EMOTION_SLOTS:raise HTTPException(400,"不支持的固定情绪槽位")
 descriptions=dict(card.emotion_descriptions or {});descriptions[slot]=body.description.strip();card.emotion_descriptions=descriptions;db.commit();db.refresh(card);return out(role_card(card),"形象状态描述已保存")
@app.post("/api/works/{work_id}/scripts/{script_id}/role-cards/{card_id}/custom-emotions")
def role_card_custom_emotion_create(work_id:str,script_id:str,card_id:str,body:RoleCardCustomEmotionRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);_,card=role_card_for_script(db,w,script_id,card_id);items=[dict(item) for item in custom_emotions(card)]
 if len(items)>=5:raise HTTPException(400,"每个角色最多新增 5 个自定义状态")
 items.append({"id":f"custom_{models.new_id()[:12]}","name":body.name.strip(),"description":body.description.strip(),"image_path":""});card.custom_emotions=items;db.commit();db.refresh(card);return out(role_card(card),"自定义状态已新增")
@app.patch("/api/works/{work_id}/scripts/{script_id}/role-cards/{card_id}/custom-emotions/{emotion_id}")
def role_card_custom_emotion_update(work_id:str,script_id:str,card_id:str,emotion_id:str,body:RoleCardCustomEmotionRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);_,card=role_card_for_script(db,w,script_id,card_id);items=[dict(item) for item in custom_emotions(card)];item=next((item for item in items if item["id"]==emotion_id),None)
 if not item:raise HTTPException(404,"自定义状态不存在")
 item["name"],item["description"]=body.name.strip(),body.description.strip();card.custom_emotions=items;db.commit();db.refresh(card);return out(role_card(card),"自定义状态已保存")
@app.post("/api/works/{work_id}/scripts/{script_id}/role-cards/{card_id}/custom-emotions/{emotion_id}/image")
async def role_card_custom_emotion_image(work_id:str,script_id:str,card_id:str,emotion_id:str,file:UploadFile=File(...),current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);_,card=role_card_for_script(db,w,script_id,card_id);items=[dict(item) for item in custom_emotions(card)];item=next((item for item in items if item["id"]==emotion_id),None)
 if not item:raise HTTPException(404,"自定义状态不存在")
 raw=await file.read()
 if not raw or len(raw)>5*1024*1024:raise HTTPException(400,"图片不能为空且不得超过 5MB")
 suffix={"image/jpeg":".jpg","image/png":".png","image/webp":".webp","image/gif":".gif"}.get(file.content_type or "")
 if not suffix:raise HTTPException(400,"仅支持 JPG、PNG、WebP 或 GIF 图片")
 path=f"{card.id}-{emotion_id}{suffix}";(ROLE_ASSET_DIR/path).write_bytes(raw);item["image_path"]=path;card.custom_emotions=items;db.commit();db.refresh(card);return out(role_card(card),"自定义状态形象已上传")
@app.delete("/api/works/{work_id}/scripts/{script_id}/role-cards/{card_id}/custom-emotions/{emotion_id}")
def role_card_custom_emotion_delete(work_id:str,script_id:str,card_id:str,emotion_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);_,card=role_card_for_script(db,w,script_id,card_id);items=custom_emotions(card);remaining=[item for item in items if item["id"]!=emotion_id]
 if len(remaining)==len(items):raise HTTPException(404,"自定义状态不存在")
 card.custom_emotions=remaining;db.commit();db.refresh(card);return out(role_card(card),"自定义状态已删除")
@app.post("/api/works/{work_id}/scripts/{script_id}/sessions")
async def session_create(work_id:str,script_id:str,body:ExperienceSessionCreateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);s=db.query(models.ExperienceScript).filter_by(id=script_id,work_id=w.id).first()
 if not s:raise HTTPException(404,"体验副本不存在")
 if s.status!="ready":raise HTTPException(409,"体验副本仍在构建中")
 characters=[str(row.get("name")) for row in (s.snapshot or {}).get("extractedCharacters",[]) if isinstance(row,dict) and row.get("name")];player=body.player_identity.strip() or s.player_identity
 if characters and player not in characters:raise HTTPException(400,"请从副本可用角色中选择玩家身份")
 if not player and w.work_type!="original_story":raise HTTPException(400,"该副本未识别到可选择角色，请重新生成副本")
 player=player or "一名进入故事的旅人"
 title=body.title.strip() or f"{s.title}-{models.new_id()[:8]}";ensure_experience_session_title_available(db,s.id,title)
 x=models.ExperienceSession(work_id=w.id,script_id=s.id,title=title,state={"scriptVersion":s.version,"playerIdentity":player},history=[]);db.add(x);db.commit();db.refresh(x);opening,model,blocks,mood,suggestions=await run_in_interactive_llm_worker(generate_session_opening,x.id);x.history=[{"role":"assistant","content":opening,"blocks":blocks,"model":model,"mood":mood,"suggestions":suggestions}];db.commit();db.refresh(x);return out(sess(x,True),"体验已开始")
@app.get("/api/works/{work_id}/sessions/{session_id}")
def session_get(work_id:str,session_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);x=db.query(models.ExperienceSession).filter_by(id=session_id,work_id=w.id).first()
 if not x:raise HTTPException(404,"体验记录不存在")
 return out(sess(x,True))
@app.patch("/api/works/{work_id}/sessions/{session_id}")
def session_update(work_id:str,session_id:str,body:ExperienceSessionUpdateRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);x=db.query(models.ExperienceSession).filter_by(id=session_id,work_id=w.id).first()
 if not x:raise HTTPException(404,"体验记录不存在")
 title=body.title.strip()
 if not title:raise HTTPException(400,"体验名称不能为空")
 ensure_experience_session_title_available(db,x.script_id,title,exclude_id=x.id)
 x.title=title;db.commit();db.refresh(x)
 return out(sess(x,True),"体验名称已更新")
@app.delete("/api/works/{work_id}/sessions/{session_id}")
def session_delete(work_id:str,session_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);x=db.query(models.ExperienceSession).filter_by(id=session_id,work_id=w.id).first()
 if not x:raise HTTPException(404,"体验记录不存在")
 script=db.query(models.ExperienceScript).filter_by(id=x.script_id,work_id=w.id).first();player=str((x.state or {}).get("playerIdentity") or (script.player_identity if script else "") or "一名进入故事的旅人")
 if script:clear_script_opening_cache(script,player)
 db.delete(x);db.commit();return out({"id":session_id},"体验记录已删除")
@app.post("/api/works/{work_id}/sessions/{session_id}/reset")
async def session_reset(work_id:str,session_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);x=db.query(models.ExperienceSession).filter_by(id=session_id,work_id=w.id,status="active").first()
 if not x:raise HTTPException(404,"进行中的体验不存在")
 s=db.query(models.ExperienceScript).filter_by(id=x.script_id,work_id=w.id).first()
 if not s:raise HTTPException(404,"体验副本不存在")
 player=str((x.state or {}).get("playerIdentity") or s.player_identity or "一名进入故事的旅人")
 opening,model,blocks,mood,suggestions=await run_in_interactive_llm_worker(generate_session_opening,x.id)
 x.history=[{"role":"assistant","content":opening,"blocks":blocks,"model":model,"mood":mood,"suggestions":suggestions}];x.turn=0;x.updated_at=datetime.now(timezone.utc);db.commit();db.refresh(x)
 return out(sess(x,True),"体验已重置")
@app.post("/api/works/{work_id}/sessions/{session_id}/undo-last-turn")
def session_undo_last_turn(work_id:str,session_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);x=db.query(models.ExperienceSession).filter_by(id=session_id,work_id=w.id,status="active").first()
 if not x:raise HTTPException(404,"进行中的体验不存在")
 history=list(x.history or [])
 if len(history)<3 or history[-2].get("role")!="user" or history[-1].get("role")!="assistant" or not history[-1].get("content") or history[-1].get("status")=="generating":raise HTTPException(409,"当前没有可以回退的完整一轮回复")
 history=history[:-2];state=dict(x.state or {});state["sceneImageArchive"]=[item for item in (state.get("sceneImageArchive") or []) if item.get("turn")!=x.turn];x.history=history;x.state=state;x.turn=max(0,x.turn-1);x.updated_at=datetime.now(timezone.utc);db.commit();db.refresh(x)
 return out(sess(x,True),"已回退本轮回复")
@app.post("/api/works/{work_id}/sessions/{session_id}/scene-image")
async def session_scene_image(work_id:str,session_id:str,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);x=db.query(models.ExperienceSession).filter_by(id=session_id,work_id=w.id,status="active").first()
 if not x:raise HTTPException(404,"进行中的体验不存在")
 script=db.query(models.ExperienceScript).filter_by(id=x.script_id,work_id=w.id).first()
 if not script:raise HTTPException(404,"体验副本不存在")
 latest=next((item for item in reversed(x.history or []) if item.get("role")=="assistant" and item.get("content")),None)
 if not latest:raise HTTPException(400,"请先生成一段剧情后再生成画面")
 player=str((x.state or {}).get("playerIdentity") or script.player_identity or "")
 cards=db.query(models.ExperienceRoleCard).filter_by(script_id=script.id).all();by_name={card.name:card for card in cards};names=[player]
 names.extend(str(block.get("speaker")) for block in (latest.get("blocks") or []) if block.get("type")=="dialogue" and block.get("speaker"))
 references=[];profiles=[];unreferenced=[]
 for name in dict.fromkeys(names):
  card=by_name.get(name)
  if not card or not card.image_path or not (ROLE_ASSET_DIR/card.image_path).exists():
   if name:unreferenced.append(name)
   continue
  raw=(ROLE_ASSET_DIR/card.image_path).read_bytes();mime={".jpg":"image/jpeg",".jpeg":"image/jpeg",".webp":"image/webp"}.get(Path(card.image_path).suffix.lower(),"image/png")
  references.append((mime,raw));profiles.append(f"{card.name}：{card.appearance or card.identity or '以参考图为准'}")
  if len(references)>=3:break
 if not references:raise HTTPException(400,"请先为当前角色或对白角色上传默认形象图")
 scene_text="\n".join(story_block_text(block) for block in (latest.get("blocks") or []) if isinstance(block,dict)) or str(latest.get("content") or "")
 prompt=f"""Use case: interactive-story-scene
Create one cinematic Chinese comic-style scene illustration based strictly on the current story. Keep each referenced character visually consistent with its reference image.
Clear foreground characters: {'；'.join(profiles)}
Characters without a default reference image: {'；'.join(unreferenced) or '无'}。这些角色不得作为清晰主体，也不得生成可辨认的脸部、服装或特征；如剧情必须出现，只能用远景、背影、虚焦剪影或被遮挡的人影表现。
Current story: {scene_text[:1800]}
Composition: only the clear foreground characters may have sharp detail. Use a soft-focus, depth-of-field background that matches the same Chinese comic art style; background people and scenery must remain atmospheric and indistinct.
Strict output rule: no words, subtitles, logos, watermarks, panels, labels, extra clear characters, duplicated people, or collage."""
 try:raw,content_type=await generate_scene_image(db.get(models.LLMConfig,1),prompt,references)
 except Exception as exc:raise HTTPException(400,str(exc)) from exc
 suffix={"image/jpeg":".jpg","image/png":".png","image/webp":".webp"}.get(content_type,".png");path=f"{x.id}-{int(time.time())}{suffix}";(SCENE_ASSET_DIR/path).write_bytes(raw)
 image_url=f"/uploads/scene-images/{path}?v={time.time_ns()}";history=[dict(item) for item in (x.history or [])]
 for index in range(len(history)-1,-1,-1):
  if history[index].get("role")=="assistant" and history[index].get("content"):
   history[index]["sceneImageUrl"]=image_url;history[index]["sceneImageCreatedAt"]=datetime.now(timezone.utc).isoformat();break
 state=dict(x.state or {});archive=list(state.get("sceneImageArchive") or []);archive.append({"url":image_url,"turn":x.turn,"content":scene_text[:240],"createdAt":datetime.now(timezone.utc).isoformat()});state["sceneImageArchive"]=archive;x.state=state;x.history=history;x.updated_at=datetime.now(timezone.utc);db.commit();db.refresh(x)
 return out(sess(x,True),"剧情画面已生成")
@app.post("/api/works/{work_id}/sessions/{session_id}/turn")
async def turn(work_id:str,session_id:str,body:ExperienceTurnRequest,current_user:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
 w=owned(db,work_id,current_user);x=db.query(models.ExperienceSession).filter_by(id=session_id,work_id=w.id,status="active").first()
 if not x:raise HTTPException(404,"进行中的体验不存在")
 message=body.message.strip();h=list(x.history or [])
 if h and h[-1].get("role")=="assistant" and h[-1].get("status")=="generating":raise HTTPException(409,"上一段剧情仍在生成中")
 h.extend([{"role":"user","content":message},{"role":"assistant","content":"","status":"generating"}]);x.history=h;x.updated_at=datetime.now(timezone.utc);db.commit()
 def sse(event:str,data:dict):return f"event: {event}\ndata: {json.dumps(data,ensure_ascii=False)}\n\n"
 events:Queue=Queue();enqueue_interactive_llm_worker(generate_session_turn,x.id,events)
 async def stream():
  while True:
   try:event,data=events.get_nowait()
   except Empty:
    await asyncio.sleep(.08)
    continue
   if event=="chunk":yield sse("chunk",{"content":data})
   elif event=="mood":yield sse("mood",{"mood":data})
   elif event=="done":yield sse("done",{"reply":"","session":data,"traceId":trace_id()});return
   else:yield sse("error",{"message":str(data),"traceId":trace_id()});return
 return StreamingResponse(stream(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})
