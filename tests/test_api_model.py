import io
import os
import time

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


def test_coarse_retry_wipes_case_dir(monkeypatch):
    """Reviewer-flagged bug: fine->coarse retry must wipe case_dir first,
    or stale fine-mesh timestep dirs can be misread as the coarse result."""
    rmtree_calls = []
    real_rmtree = vapor_server.shutil.rmtree

    def tracking_rmtree(path, *a, **k):
        rmtree_calls.append(path)
        return real_rmtree(path, *a, **k)

    def fake_generate(case_dir, stl_path, *a, **k):
        # Simulate mesh generation: writes a marker file into case_dir so we
        # can prove the directory was actually wiped between attempts.
        os.makedirs(case_dir, exist_ok=True)
        # The STL must still be readable when generate is called (it lives
        # outside case_dir per the fix, so a case_dir wipe can't delete it).
        assert os.path.exists(stl_path)
        return {"rho": 1.2}

    attempts = {"n": 0}

    def fake_run(case_dir, progress_cb=None, layers=True):
        attempts["n"] += 1
        if attempts["n"] == 1:
            # Simulate simpleFoam having written a stale fine-mesh timestep
            # dir before failing.
            stale = os.path.join(case_dir, "137")
            os.makedirs(stale, exist_ok=True)
            with open(os.path.join(stale, "U"), "w") as f:
                f.write("stale fine-mesh data")
            raise RuntimeError("fine mesh diverged")
        # Coarse retry: case_dir must be clean here.
        assert not os.path.exists(os.path.join(case_dir, "137")), \
            "stale fine-mesh timestep dir survived into coarse retry"
        return None

    monkeypatch.setattr(vapor_server.shutil, "rmtree", tracking_rmtree)
    monkeypatch.setattr(of_model_cases, "generate_snappy_case", fake_generate)
    monkeypatch.setattr(of_model_runner, "run_model_case", fake_run)

    c = TestClient(vapor_server.app)
    files = {"stl": ("box.stl", io.BytesIO(b"solid model\nendsolid model\n"), "application/octet-stream")}
    r = c.post("/foam/model", data={"rpm": "1200", "tempC": "20", "fluid": "air"}, files=files)
    assert r.status_code == 200
    job_id = r.json()["job_id"]

    job = vapor_server.jobs[job_id]
    case_dir = job["case_dir"]
    stl_path = os.path.join(
        vapor_server.tempfile.gettempdir(), f"vapmodel_{job_id}_upload.stl"
    )

    # Fix: uploaded STL must live outside case_dir (not as a sub-path) so a
    # case_dir wipe can't delete data the retry still needs.
    assert not os.path.abspath(stl_path).startswith(os.path.abspath(case_dir) + os.sep)

    deadline = time.time() + 10
    while job.get("status") == "running" and time.time() < deadline:
        time.sleep(0.05)

    assert job["status"] == "done"
    assert job["accuracy"] == "reduced"
    assert attempts["n"] == 2
    assert case_dir in rmtree_calls
