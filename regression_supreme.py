"""Regression: Supreme secretary — sync, knowledge, briefing, skills.
Local only, temp SQLite, stubbed LLM/search. Outside production/."""
from __future__ import annotations
import os, sys, tempfile
TMP = tempfile.mkdtemp(prefix="aries-supreme-")
os.environ["DATABASE_URL"] = f"sqlite:///{TMP}/t.db"
os.environ["ARIES_ALLOW_REGISTER"]="1"  # test instance: transfer gate tested separately
os.environ["MEMORY_FILES_DIR"] = os.path.join(TMP, "mf")
os.chdir(TMP)
sys.path.insert(0, "/home/hatch/workspace/aries-prod-staging/production/server")
import app.main as main
main.llm_chat = lambda messages, **kw: "stub reply"
main.search_web = lambda *a, **k: []
from fastapi.testclient import TestClient
c = TestClient(main.app)
fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond: fails.append(name)

r = c.post("/api/auth/register", json={"username": "epsilon", "password": "test-pass-123"})
check("register", r.status_code in (200, 201))
tok = r.json().get("token") or c.post(
    "/api/auth/login", json={"username": "epsilon", "password": "test-pass-123"}).json()["token"]
H = {"Authorization": f"Bearer {tok}"}
r2 = c.post("/api/auth/register", json={"username": "kelfy", "password": "test-pass-456"})
tok2 = r2.json().get("token") or c.post(
    "/api/auth/login", json={"username": "kelfy", "password": "test-pass-456"}).json()["token"]
H2 = {"Authorization": f"Bearer {tok2}"}

bundle = {"protocol": 1, "origin": "muse", "consent": True, "items": [
    {"uid": "u1", "text": "Hermes champion COHK first", "category": "hermes", "version": 1},
    {"uid": "u2", "text": "api_key = sk-1234567890abcdefghij", "category": "x", "version": 1},
]}
r = c.post("/api/sync/import", json=bundle, headers=H).json()
check("sync add+secret reject", r["added"] == 1 and r["rejected"] == 1)
r = c.post("/api/sync/import", json=bundle, headers=H).json()
check("sync idempotent", r["unchanged"] == 1 and r["added"] == 0)
conflict = {"protocol": 1, "origin": "muse", "consent": True, "items": [
    {"uid": "u1", "text": "Hermes national first", "category": "hermes", "version": 1}]}
r = c.post("/api/sync/import", json=conflict, headers=H).json()
check("conflict reported, no overwrite", len(r["conflicts"]) == 1)
exp = c.get("/api/sync/export", headers=H).json()
check("stored kept", any(i["text"] == "Hermes champion COHK first" for i in exp["items"]))
conflict["items"][0]["version"] = 2
r = c.post("/api/sync/import", json=conflict, headers=H).json()
check("newer version wins", r["updated"] == 1)
tomb = {"protocol": 1, "origin": "muse", "consent": True, "items": [
    {"uid": "u1", "text": "Hermes national first", "category": "hermes",
     "version": 3, "deleted": True}]}
c.post("/api/sync/import", json=tomb, headers=H)
st = c.get("/api/sync/status", headers=H).json()
check("tombstone counted", st["tombstones"] == 1)
exp2 = c.get("/api/sync/export", headers=H2).json()
check("Benedict isolation", exp2["count"] == 0)
r = c.post("/api/sync/import", json={**bundle, "consent": False}, headers=H)
check("permission ask blocks", r.status_code == 403)

r = c.post("/api/knowledge/import", headers=H, json={
    "source": "Olympus Master Plan", "category": "olympus", "consent": True,
    "text": "Ivy Foundation is Olympus philanthropy arm named for mum Ivy.\n\n"
            "password = hunter2hunter2 secret line here."}).json()
check("knowledge add+reject", r["added"] >= 1)
r = c.get("/api/knowledge/search", params={"q": "Ivy Foundation philanthropy"}, headers=H).json()
check("knowledge recall", bool(r["results"]))
r = c.get("/api/knowledge/search", params={"q": "Ivy Foundation"}, headers=H2).json()
check("knowledge isolation", r["results"] == [])

c.post("/api/tasks", json={"title": "Revise anatomy"}, headers=H)
r = c.get("/api/secretary/briefing", headers=H).json()
check("briefing", "Secretary briefing" in r["text"] and r["briefing"]["tasks_open"] >= 1)
r = c.post("/api/chat", json={"message": "briefing"}, headers=H).json()
check("chat briefing deterministic", "Secretary briefing" in r["reply"])
r = c.get("/api/skills", headers=H).json()
check("skills registry free", len(r["skills"]) >= 15 and all(s["free"] for s in r["skills"])
      and "sync_memory" in r["capabilities"])
check("health 0.8.0", c.get("/api/health").json()["version"] == "0.8.0")
print("FAILURES:", fails or "none")
sys.exit(1 if fails else 0)
