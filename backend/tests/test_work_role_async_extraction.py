import os
from unittest.mock import patch

os.environ["NOVEL_DATABASE_URL"] = "sqlite:////tmp/ideaFlash-async-role-test-suite.db"

from fastapi.testclient import TestClient

from main import app


def test_role_extraction_returns_a_queued_role_card_without_waiting_for_llm():
    client = TestClient(app)
    imported = client.post(
        "/api/works/import",
        data={"work_type": "imported_novel", "title": "异步角色测试"},
        files={"file": ("story.txt", "第1章\n角色抬头看向远处。", "text/plain")},
    ).json()["data"]

    with patch("main.enqueue_build_llm_worker") as enqueue:
        response = client.post(
            f"/api/works/{imported['id']}/roles/extract",
            json={"name": "角色", "aliases": ["别名"], "memory_chapter": 1},
        )

    assert response.status_code == 200
    role = response.json()["data"]
    assert role["extractionStatus"] == "queued"
    assert role["extractionStage"] == "排队中"
    assert role["name"] == "角色"
    enqueue.assert_called_once()


def test_role_extraction_retry_only_requeues_failed_cards():
    client = TestClient(app)
    imported = client.post(
        "/api/works/import",
        data={"work_type": "imported_novel", "title": "重试角色测试"},
        files={"file": ("story.txt", "第1章\n角色出现。", "text/plain")},
    ).json()["data"]
    with patch("main.enqueue_build_llm_worker"):
        role = client.post(
            f"/api/works/{imported['id']}/roles/extract",
            json={"name": "角色", "memory_chapter": 1},
        ).json()["data"]

    from main import SessionLocal, models

    db = SessionLocal()
    try:
        row = db.get(models.WorkRole, role["id"])
        row.extraction_status = "failed"
        row.extraction_stage = "failed"
        row.extraction_error = "测试失败"
        db.commit()
    finally:
        db.close()

    with patch("main.enqueue_build_llm_worker") as enqueue:
        response = client.post(f"/api/works/{imported['id']}/roles/{role['id']}/extract/retry")
    assert response.status_code == 200
    assert response.json()["data"]["extractionStatus"] == "queued"
    enqueue.assert_called_once()
