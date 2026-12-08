from __future__ import annotations
import json, os
from pathlib import Path
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.orm import DeclarativeBase, sessionmaker
DATABASE_URL=os.getenv("NOVEL_DATABASE_URL") or f"sqlite:///{Path(__file__).resolve().parent/'novel.db'}"
class Base(DeclarativeBase): pass
engine=create_engine(DATABASE_URL,connect_args={"check_same_thread":False} if DATABASE_URL.startswith("sqlite") else {},json_serializer=lambda v:json.dumps(v,ensure_ascii=False))
SessionLocal=sessionmaker(bind=engine,autoflush=False)
@event.listens_for(engine,"connect")
def foreign_keys(conn,_):
    if DATABASE_URL.startswith("sqlite"): conn.execute("PRAGMA foreign_keys=ON")
def get_db():
    db=SessionLocal()
    try: yield db
    finally: db.close()
LEGACY={"novels","plot_units","chapters","generation_runs","chapter_revision_snapshots","import_runs","foreshadows","characters","character_relationships","character_memory_events","character_memory_event_versions","character_memory_packages","character_candidates","canon_change_proposals","experience_snapshots","experience_character_backfills","market_scan_runs","market_scan_items","market_insight_links","market_reference_works"}
def reset_legacy_schema():
    inspector=inspect(engine);tables=set(inspector.get_table_names())
    stale=tables & LEGACY
    # 旧小说工作台已使用 experience_sessions 表名；新会话表增加了 work_id，
    # 因此需要按列结构识别并重建，不能把同名表误认为新表。
    if "experience_sessions" in tables:
        columns={column["name"] for column in inspector.get_columns("experience_sessions")}
        if "work_id" not in columns:
            stale.add("experience_sessions")
    if not stale:return
    with engine.begin() as c:
        if DATABASE_URL.startswith("sqlite"):c.exec_driver_sql("PRAGMA foreign_keys=OFF")
        for table in stale:c.exec_driver_sql(f'DROP TABLE IF EXISTS "{table}"')
        if DATABASE_URL.startswith("sqlite"):c.exec_driver_sql("PRAGMA foreign_keys=ON")

def run_schema_migrations():
    """记录数据库基线；后续桌面版结构变更在此按版本追加迁移。"""
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE IF NOT EXISTS app_schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        exists=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 1").first()
        if not exists:
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (1, CURRENT_TIMESTAMP)")
        extraction_cache=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 2").first()
        if not extraction_cache:
            columns={column["name"] for column in inspect(engine).get_columns("source_segments")}
            if "experience_extraction" not in columns:
                connection.exec_driver_sql("ALTER TABLE source_segments ADD COLUMN experience_extraction JSON")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (2, CURRENT_TIMESTAMP)")
        role_chat_memory=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 3").first()
        if not role_chat_memory:
            tables=set(inspect(engine).get_table_names())
            if "role_chat_sessions" in tables:
                columns={column["name"] for column in inspect(engine).get_columns("role_chat_sessions")}
                if "memory_summary" not in columns:
                    connection.exec_driver_sql("ALTER TABLE role_chat_sessions ADD COLUMN memory_summary TEXT NOT NULL DEFAULT ''")
                if "summary_cursor" not in columns:
                    connection.exec_driver_sql("ALTER TABLE role_chat_sessions ADD COLUMN summary_cursor INTEGER NOT NULL DEFAULT 0")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (3, CURRENT_TIMESTAMP)")
        role_card_emotions=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 4").first()
        if not role_card_emotions:
            columns={column["name"] for column in inspect(engine).get_columns("experience_role_cards")}
            if "emotion_images" not in columns:
                connection.exec_driver_sql("ALTER TABLE experience_role_cards ADD COLUMN emotion_images JSON NOT NULL DEFAULT '{}'")
            if "special_emotion_label" not in columns:
                connection.exec_driver_sql("ALTER TABLE experience_role_cards ADD COLUMN special_emotion_label VARCHAR(40) NOT NULL DEFAULT '特殊状态'")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (4, CURRENT_TIMESTAMP)")
        custom_role_emotions=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 5").first()
        if not custom_role_emotions:
            columns={column["name"] for column in inspect(engine).get_columns("experience_role_cards")}
            if "custom_emotions" not in columns:
                connection.exec_driver_sql("ALTER TABLE experience_role_cards ADD COLUMN custom_emotions JSON NOT NULL DEFAULT '[]'")
            rows=connection.exec_driver_sql("SELECT id, emotion_images, special_emotion_label, custom_emotions FROM experience_role_cards").mappings()
            for row in rows:
                images=json.loads(row["emotion_images"] or "{}") if isinstance(row["emotion_images"],str) else (row["emotion_images"] or {})
                custom=json.loads(row["custom_emotions"] or "[]") if isinstance(row["custom_emotions"],str) else (row["custom_emotions"] or [])
                legacy_path=images.pop("special","")
                if legacy_path and not custom:
                    custom.append({"id":"custom_legacy","name":row["special_emotion_label"] or "特殊状态","description":"","image_path":legacy_path})
                connection.exec_driver_sql("UPDATE experience_role_cards SET emotion_images = ?, custom_emotions = ? WHERE id = ?",(json.dumps(images,ensure_ascii=False),json.dumps(custom,ensure_ascii=False),row["id"]))
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (5, CURRENT_TIMESTAMP)")
        role_dialogue_examples=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 6").first()
        if not role_dialogue_examples:
            columns={column["name"] for column in inspect(engine).get_columns("experience_role_cards")}
            if "dialogue_examples" not in columns:
                connection.exec_driver_sql("ALTER TABLE experience_role_cards ADD COLUMN dialogue_examples JSON NOT NULL DEFAULT '[]'")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (6, CURRENT_TIMESTAMP)")
        embedding_config=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 7").first()
        if not embedding_config:
            columns={column["name"] for column in inspect(engine).get_columns("llm_configs")}
            if "embedding_base_url" not in columns:
                connection.exec_driver_sql("ALTER TABLE llm_configs ADD COLUMN embedding_base_url VARCHAR(500) NOT NULL DEFAULT ''")
            if "embedding_api_key" not in columns:
                connection.exec_driver_sql("ALTER TABLE llm_configs ADD COLUMN embedding_api_key TEXT NOT NULL DEFAULT ''")
            if "embedding_model" not in columns:
                connection.exec_driver_sql("ALTER TABLE llm_configs ADD COLUMN embedding_model VARCHAR(160) NOT NULL DEFAULT ''")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (7, CURRENT_TIMESTAMP)")
        rag_index=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 8").first()
        if not rag_index:
            columns={column["name"] for column in inspect(engine).get_columns("works")}
            for name,definition in {"rag_status":"VARCHAR(32) NOT NULL DEFAULT 'not_built'","rag_processed":"INTEGER NOT NULL DEFAULT 0","rag_total":"INTEGER NOT NULL DEFAULT 0","rag_error":"TEXT NOT NULL DEFAULT ''"}.items():
                if name not in columns:connection.exec_driver_sql(f"ALTER TABLE works ADD COLUMN {name} {definition}")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (8, CURRENT_TIMESTAMP)")
        emotion_descriptions=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 9").first()
        if not emotion_descriptions:
            columns={column["name"] for column in inspect(engine).get_columns("experience_role_cards")}
            if "emotion_descriptions" not in columns:
                connection.exec_driver_sql("ALTER TABLE experience_role_cards ADD COLUMN emotion_descriptions JSON NOT NULL DEFAULT '{}'")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (9, CURRENT_TIMESTAMP)")
        image_generation_config=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 10").first()
        if not image_generation_config:
            columns={column["name"] for column in inspect(engine).get_columns("llm_configs")}
            for name,definition in {
                "role_image_base_url":"VARCHAR(500) NOT NULL DEFAULT ''",
                "role_image_api_key":"TEXT NOT NULL DEFAULT ''",
                "role_image_model":"VARCHAR(160) NOT NULL DEFAULT ''",
                "scene_image_base_url":"VARCHAR(500) NOT NULL DEFAULT ''",
                "scene_image_api_key":"TEXT NOT NULL DEFAULT ''",
                "scene_image_model":"VARCHAR(160) NOT NULL DEFAULT ''",
            }.items():
                if name not in columns:connection.exec_driver_sql(f"ALTER TABLE llm_configs ADD COLUMN {name} {definition}")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (10, CURRENT_TIMESTAMP)")
        wechat_session_scope=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 11").first()
        if not wechat_session_scope:
            for table in ("experience_sessions","role_chat_sessions"):
                if table not in inspect(engine).get_table_names(): continue
                columns={column["name"] for column in inspect(engine).get_columns(table)}
                if "wechat_user_id" not in columns:
                    connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN wechat_user_id VARCHAR(160) NOT NULL DEFAULT ''")
                    connection.exec_driver_sql(f"CREATE INDEX IF NOT EXISTS ix_{table}_wechat_user_id ON {table} (wechat_user_id)")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (11, CURRENT_TIMESTAMP)")
        work_roles=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 12").first()
        if not work_roles:
            # work_roles 与 work_role_chat_sessions 由 Base.metadata.create_all 先行创建。
            # 旧 experience_role_cards 原样保留为“副本角色资源”，不迁移其旧会话记录，
            # 避免不同副本的时间范围和历史会话被错误合并到作品级角色。
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (12, CURRENT_TIMESTAMP)")
        remove_legacy_role_chat=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 13").first()
        if not remove_legacy_role_chat:
            connection.exec_driver_sql("DROP TABLE IF EXISTS role_chat_sessions")
            if "wechat_conversations" in inspect(engine).get_table_names():
                columns={column["name"] for column in inspect(engine).get_columns("wechat_conversations")}
                for column in ("active_role_card_id", "active_role_chat_id"):
                    if column in columns: connection.exec_driver_sql(f"ALTER TABLE wechat_conversations DROP COLUMN {column}")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (13, CURRENT_TIMESTAMP)")
        role_card_extraction=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 14").first()
        if not role_card_extraction:
            columns={column["name"] for column in inspect(engine).get_columns("work_roles")}
            if "aliases" not in columns:
                connection.exec_driver_sql("ALTER TABLE work_roles ADD COLUMN aliases JSON NOT NULL DEFAULT '[]'")
            if "speech_style" not in columns:
                connection.exec_driver_sql("ALTER TABLE work_roles ADD COLUMN speech_style TEXT NOT NULL DEFAULT ''")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (14, CURRENT_TIMESTAMP)")
        role_chat_user_setting=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 15").first()
        if not role_chat_user_setting:
            columns={column["name"] for column in inspect(engine).get_columns("work_role_chat_sessions")}
            if "user_setting" not in columns:
                connection.exec_driver_sql("ALTER TABLE work_role_chat_sessions ADD COLUMN user_setting TEXT NOT NULL DEFAULT ''")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (15, CURRENT_TIMESTAMP)")
        transfer_tasks=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 16").first()
        if not transfer_tasks:
            # 新表由 Base.metadata.create_all 创建；迁移标记用于已存在的桌面数据库。
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (16, CURRENT_TIMESTAMP)")
        role_material_library=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 17").first()
        if not role_material_library:
            columns={column["name"] for column in inspect(engine).get_columns("llm_configs")}
            for name,definition in {
                "vision_base_url":"VARCHAR(500) NOT NULL DEFAULT ''",
                "vision_api_key":"TEXT NOT NULL DEFAULT ''",
                "vision_model":"VARCHAR(160) NOT NULL DEFAULT ''",
            }.items():
                if name not in columns:connection.exec_driver_sql(f"ALTER TABLE llm_configs ADD COLUMN {name} {definition}")
            columns={column["name"] for column in inspect(engine).get_columns("work_roles")}
            for name,definition in {
                "source_kind":"VARCHAR(20) NOT NULL DEFAULT 'source'",
                "dialogue_examples":"JSON NOT NULL DEFAULT '[]'",
                "material_dirty":"BOOLEAN NOT NULL DEFAULT 0",
            }.items():
                if name not in columns:connection.exec_driver_sql(f"ALTER TABLE work_roles ADD COLUMN {name} {definition}")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (17, CURRENT_TIMESTAMP)")
        role_material_sets=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 18").first()
        if not role_material_sets:
            columns={column["name"] for column in inspect(engine).get_columns("work_roles")}
            if "material_set_ids" not in columns:connection.exec_driver_sql("ALTER TABLE work_roles ADD COLUMN material_set_ids JSON NOT NULL DEFAULT '[]'")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (18, CURRENT_TIMESTAMP)")
        role_material_refresh=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 19").first()
        if not role_material_refresh:
            columns={column["name"] for column in inspect(engine).get_columns("work_roles")}
            for name,definition in {"material_memory":"TEXT NOT NULL DEFAULT ''","material_update_status":"VARCHAR(20) NOT NULL DEFAULT 'idle'","material_update_error":"TEXT NOT NULL DEFAULT ''"}.items():
                if name not in columns:connection.exec_driver_sql(f"ALTER TABLE work_roles ADD COLUMN {name} {definition}")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (19, CURRENT_TIMESTAMP)")
        role_material_self_speaker=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 20").first()
        if not role_material_self_speaker:
            columns={column["name"] for column in inspect(engine).get_columns("role_material_sets")}
            if "self_speaker_name" not in columns:
                connection.exec_driver_sql("ALTER TABLE role_material_sets ADD COLUMN self_speaker_name VARCHAR(160) NOT NULL DEFAULT ''")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (20, CURRENT_TIMESTAMP)")
        wechat_proactive_chat=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 21").first()
        if not wechat_proactive_chat:
            columns={column["name"] for column in inspect(engine).get_columns("wechat_conversations")}
            for name,definition in {
                "context_token":"TEXT NOT NULL DEFAULT ''",
                "last_inbound_at":"DATETIME",
                "last_outbound_at":"DATETIME",
                "proactive_next_at":"DATETIME",
                "proactive_count":"INTEGER NOT NULL DEFAULT 0",
                "proactive_count_date":"VARCHAR(20) NOT NULL DEFAULT ''",
            }.items():
                if name not in columns:connection.exec_driver_sql(f"ALTER TABLE wechat_conversations ADD COLUMN {name} {definition}")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (21, CURRENT_TIMESTAMP)")
        role_material_embeddings=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 22").first()
        if not role_material_embeddings:
            columns={column["name"] for column in inspect(engine).get_columns("role_material_excerpts")}
            if "embedding" not in columns:
                connection.exec_driver_sql("ALTER TABLE role_material_excerpts ADD COLUMN embedding JSON NOT NULL DEFAULT '[]'")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (22, CURRENT_TIMESTAMP)")
        role_material_embedding_hash=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 23").first()
        if not role_material_embedding_hash:
            columns={column["name"] for column in inspect(engine).get_columns("role_material_images")}
            if "embedding_source_hash" not in columns:
                connection.exec_driver_sql("ALTER TABLE role_material_images ADD COLUMN embedding_source_hash VARCHAR(64) NOT NULL DEFAULT ''")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (23, CURRENT_TIMESTAMP)")
        role_extraction_async=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 24").first()
        if not role_extraction_async:
            columns={column["name"] for column in inspect(engine).get_columns("work_roles")}
            for name,definition in {
                "extraction_status":"VARCHAR(20) NOT NULL DEFAULT 'idle'",
                "extraction_stage":"VARCHAR(80) NOT NULL DEFAULT ''",
                "extraction_error":"TEXT NOT NULL DEFAULT ''",
                "extraction_task_id":"VARCHAR(32) NOT NULL DEFAULT ''",
                "extraction_draft":"JSON NOT NULL DEFAULT '{}'",
            }.items():
                if name not in columns:connection.exec_driver_sql(f"ALTER TABLE work_roles ADD COLUMN {name} {definition}")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (24, CURRENT_TIMESTAMP)")
        preset_roles=connection.exec_driver_sql("SELECT 1 FROM app_schema_migrations WHERE version = 25").first()
        if not preset_roles:
            columns={column["name"] for column in inspect(engine).get_columns("work_roles")}
            if "is_preset" not in columns:
                connection.exec_driver_sql("ALTER TABLE work_roles ADD COLUMN is_preset BOOLEAN NOT NULL DEFAULT 0")
            connection.exec_driver_sql("UPDATE work_roles SET is_preset = 1 WHERE name = '五条悟' AND source_kind = 'material'")
            connection.exec_driver_sql("INSERT INTO app_schema_migrations (version, applied_at) VALUES (25, CURRENT_TIMESTAMP)")
