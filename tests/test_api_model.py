import io
import of_model_cases
import of_model_runner
from fastapi.testclient import TestClient
import vapor_server


def test_post_model_accepts_stl(monkeypatch):
    monkeypatch.setattr(of_model_cases, "generate_snappy_case", lambda *a, **k: {"rho": 1.2})
    monkeypatch.setattr(of_model_runner, "run_model_case", lambda *a, **k: None)
    c = TestClient(vapor_server.app)
    files = {"stl": ("box.stl", io.BytesIO(b"solid model\nendsolid model\n"), "application/octet-stream")}
    r = c.post("/foam/model", data={"rpm": "1200", "tempC": "20", "fluid": "air"}, files=files)
    assert r.status_code == 200 and "job_id" in r.json()
