"""Horus + PC-only transfer gate regression (0.8.0)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "production", "server"))
os.environ["DATABASE_URL"] = "sqlite:////tmp/aries-horus-test.db"
if os.path.exists("/tmp/aries-horus-test.db"):
    os.remove("/tmp/aries-horus-test.db")

from app import horus
from app.db import init_db, SessionLocal
from app.main import app, register, AuthIn
from fastapi import HTTPException

fails = []
def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond: fails.append(name)

# Horus feeds fail soft with mocked fetchers
horus._fetch_json = lambda url, timeout=8: (
    {"features": [{"properties": {"place": "Testville", "mag": 5.1},
                   "geometry": {"coordinates": [1.0, 2.0, 10]}}]}
    if "usgs" in url else
    {"states": [["abc", "TEST123 ", "Ghana", 0, 0, -0.2, 5.6, 9000, False, 240, 90]]}
    if "opensky" in url else
    {"latitude": 1.5, "longitude": 2.5, "altitude": 420, "velocity": 27600})
out = horus.feeds()
check("quakes parsed", out["layers"]["quakes"]["items"][0]["name"] == "Testville")
check("aircraft parsed", out["layers"]["aircraft"]["items"][0]["name"] == "TEST123")
check("iss parsed", out["layers"]["iss"]["items"][0]["kind"] == "iss")
check("places present", any(p["name"].startswith("Accra") for p in out["layers"]["places"]["items"]))
check("public only flag", out["public_data_only"] is True)
horus._CACHE.clear()
def boom(url, timeout=8): raise OSError("down")
horus._fetch_json = boom
out = horus.feeds(["quakes"])
check("dead feed fails soft", out["layers"]["quakes"]["items"] == [] and "unavailable" in out["layers"]["quakes"]["note"])

# Transfer gate: first account free, second needs Epsilon's code
init_db()
db = SessionLocal()
os.environ["ARIES_TRANSFER_CODE"] = "test-code-123"
r = register(AuthIn(username="epsilon", password="secret1"), db=db)
check("first account created", r["user"]["username"] == "epsilon")
try:
    register(AuthIn(username="kelfy", password="secret1"), db=db)
    check("second account blocked without code", False)
except HTTPException as e:
    check("second account blocked without code", e.status_code == 403)
r = register(AuthIn(username="kelfy", password="secret1", transfer_code="test-code-123"), db=db)
check("second account with transfer code", r["user"]["username"] == "kelfy")
routes = {r.path for r in app.routes}
check("horus route exists", "/api/horus/feeds" in routes)
print("FAILURES:", fails or "none")
sys.exit(1 if fails else 0)
