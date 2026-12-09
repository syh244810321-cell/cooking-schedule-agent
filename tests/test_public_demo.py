import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app


def test_all_demo_presets_can_plan_and_export():
    page = (Path(__file__).resolve().parents[1] / "web" / "index.html").read_text(encoding="utf-8")
    presets = [value.split(",") for value in re.findall(r'data-names="([^"]+)"', page)]
    assert len(presets) == 4
    with TestClient(app) as client:
        for names in presets:
            body = [{"id": i, "name": name} for i, name in enumerate(names)]
            official = client.post("/api/plan", json=body)
            assert official.status_code == 200
            assert official.json()["overview"]["recipeCount"] == len(names)
            ui = client.post("/api/ui/plan", json={"names": names}).json()
            assert ui["violations"] == []
            sid = ui["scheduleId"]
            doc = client.get(f"/api/schedules/{sid}/print")
            assert doc.status_code == 200 and "烹饪计划" in doc.text
        first = client.post("/api/ui/plan", json={"names": presets[0]}).json()
        edited = client.post(f"/api/schedules/{first['scheduleId']}/events",
            json={"type": "delay", "payload": {"now": 1, "minutes": 3}}).json()
        assert edited["eventId"] and edited["violations"] == []
