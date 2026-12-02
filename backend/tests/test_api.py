"""FastAPI 接口级冒烟测试（TestClient）。"""
import os
import tempfile
from pathlib import Path

import pytest

# 必须在导入应用前指定工作区
_tmp = tempfile.mkdtemp()
os.environ["APP_WORKSPACE"] = str(Path(_tmp) / "workspace")
os.environ["APP_STATIC_DIR"] = str(Path(_tmp) / "no-static")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        r = c.post("/api/auth/login", json={"username": "demo", "password": "demo1234"})
        assert r.status_code == 200
        c.headers.update({"Authorization": f"Bearer {r.json()['token']}"})
        yield c


def test_login_required_without_token():
    with TestClient(app) as c:
        r = c.get("/api/jobs")
        assert r.status_code == 401
        r = c.post("/api/auth/login", json={"username": "demo", "password": "wrong"})
        assert r.status_code == 401


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_full_api_lifecycle(client):
    # 1) 样本归档与隔离目标
    r = client.post("/api/samples/archive?kind=standard")
    assert r.status_code == 200
    r = client.post("/api/archives/register-sample?kind=standard")
    assert r.status_code == 200
    archive = r.json()
    assert archive["file_count"] >= 7

    r = client.post("/api/samples/target", json={"target_id": "demo"})
    assert r.status_code == 200
    tree = r.json()["tree"]
    assert any(n["rel_path"] == "big/unchanged.bin" for n in tree)

    # 2) 坏格式被明确拒绝
    for kind in ("encrypted", "zip64", "bzip2", "multivolume"):
        r = client.post(f"/api/archives/register-bad?kind={kind}")
        assert r.status_code == 422
        assert r.json()["rejected"] is True

    # 3) 建作业、规划（重名改名）
    r = client.post("/api/jobs", json={"archive_id": archive["archive_id"],
                                       "target_id": "demo"})
    assert r.status_code == 200
    job_id = r.json()["id"]

    seen, decisions = {}, {}
    for e in archive["entries"]:
        if e["is_dir"]:
            continue
        c = seen.get(e["name"], 0)
        seen[e["name"]] = c + 1
        decisions[str(e["seq"])] = (
            {"action": "overwrite"} if c == 0
            else {"action": "rename", "rename_to": f"renamed/dup-{e['seq']}.txt"}
        )
    r = client.post(f"/api/jobs/{job_id}/plan",
                    json={"selected_seqs": [e["seq"] for e in archive["entries"]],
                          "decisions": decisions})
    assert r.status_code == 200
    assert r.json()["plan_json"]["valid"]

    # 4) 暂存并轮询
    r = client.post(f"/api/jobs/{job_id}/stage")
    assert r.status_code == 200
    phase = ""
    import time
    for _ in range(100):
        phase = client.get(f"/api/jobs/{job_id}").json()["phase"]
        if phase in ("staged", "failed", "cancelled"):
            break
        time.sleep(0.02)
    assert phase == "staged"

    # 5) 故障注入：首次正式替换后失败 -> 回滚
    client.post(f"/api/jobs/{job_id}/fail-inject", json={"after": 7})
    client.post(f"/api/jobs/{job_id}/commit")
    for _ in range(100):
        phase = client.get(f"/api/jobs/{job_id}").json()["phase"]
        if phase in ("rolled_back", "needs_manual_recovery", "committed", "failed"):
            break
        time.sleep(0.02)
    assert phase == "rolled_back"

    # 6) 重新暂存并成功提交，再按清单核验
    client.post(f"/api/jobs/{job_id}/stage")
    for _ in range(100):
        phase = client.get(f"/api/jobs/{job_id}").json()["phase"]
        if phase in ("staged", "failed"):
            break
        time.sleep(0.02)
    assert phase == "staged"
    client.post(f"/api/jobs/{job_id}/commit")
    for _ in range(100):
        phase = client.get(f"/api/jobs/{job_id}").json()["phase"]
        if phase in ("committed", "failed", "rolled_back"):
            break
        time.sleep(0.02)
    assert phase == "committed"

    r = client.get(f"/api/jobs/{job_id}/verify")
    assert r.status_code == 200
    assert r.json()["all_ok"]

    # 重复提交被拒绝，不产生第二份覆盖
    r = client.post(f"/api/jobs/{job_id}/commit")
    assert r.status_code == 409


def test_upload_rejects_unsupported_zip(client):
    client.post("/api/samples/bad-archive?kind=zip64")
    path = Path(os.environ["APP_WORKSPACE"]) / "samples" / "bad-zip64.zip"
    r = client.post(
        "/api/archives/upload",
        files={"file": ("bad.zip", path.read_bytes(), "application/zip")},
    )
    assert r.status_code == 422
    assert r.json()["error"] == "unsupported_zip"
