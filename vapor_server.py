"""
Vapor Simulator FastAPI server.
Serves the HTML client and orchestrates OpenFOAM runs via Docker.

Security: HTTP Basic Auth via VAPOR_USER / VAPOR_PASS env vars.
Set both to enable auth; if either is unset the server runs unprotected
(safe when binding to localhost only behind a Cloudflare Tunnel).
"""
import logging
import os
import secrets
import shutil
import tempfile
import threading
import uuid
from pathlib import Path


import uvicorn
from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

HERE = Path(__file__).parent
PORT = 7888

_AUTH_USER = os.environ.get("VAPOR_USER", "")
_AUTH_PASS = os.environ.get("VAPOR_PASS", "")
_AUTH_ON   = bool(_AUTH_USER and _AUTH_PASS)

app = FastAPI(title="Vapor Sim", docs_url=None, redoc_url=None)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

security = HTTPBasic(auto_error=False)

def require_auth(creds: HTTPBasicCredentials | None = Depends(security)):
    if not _AUTH_ON:
        return
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                            headers={"WWW-Authenticate": 'Basic realm="Vapor Sim"'})
    ok_user = secrets.compare_digest(creds.username.encode(), _AUTH_USER.encode())
    ok_pass = secrets.compare_digest(creds.password.encode(), _AUTH_PASS.encode())
    if not (ok_user and ok_pass):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                            headers={"WWW-Authenticate": 'Basic realm="Vapor Sim"'})

# ── Job store ─────────────────────────────────────────────────────────────────
jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()
_foam_sem  = threading.Semaphore(1)   # only one OF run at a time
MAX_JOBS   = 10                        # evict oldest jobs when exceeded

def _evict_old_jobs():
    """Keep at most MAX_JOBS entries; delete case dirs for evicted jobs."""
    with _jobs_lock:
        if len(jobs) <= MAX_JOBS:
            return
        oldest = sorted(jobs.keys())[: len(jobs) - MAX_JOBS]
        for jid in oldest:
            case_dir = jobs[jid].get("case_dir", "")
            if case_dir and os.path.isdir(case_dir):
                try:
                    shutil.rmtree(case_dir, ignore_errors=True)
                except Exception:
                    pass
            del jobs[jid]


# ── HTML ──────────────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_auth)])
def index():
    html_path = HERE / "vapor_sim.html"
    if not html_path.exists():
        raise HTTPException(404, "vapor_sim.html not found")
    return html_path.read_text()


# ── OpenFOAM run ──────────────────────────────────────────────────────────────
class FoamRunRequest(BaseModel):
    preset: str = "natconv"
    nx: int = 200
    ny: int = 120
    wall: str = ""
    hsrc: str = ""
    U_in: float = 0.030
    rho_out: float = 1.0
    baseTemp: float = 50.0
    tau: float = 0.70


@app.post("/foam/run", dependencies=[Depends(require_auth)])
def foam_run(req: FoamRunRequest):
    from of_cases import generate_case
    from of_runner import run_case

    if not _foam_sem.acquire(blocking=False):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            detail="An OpenFOAM job is already running — try again when it finishes.")

    job_id   = str(uuid.uuid4())[:8]
    case_dir = os.path.join(tempfile.gettempdir(), f"vapsim_{job_id}")

    jobs[job_id] = {
        "status": "running", "stage": "Generating case…", "progress": 5,
        "case_dir": case_dir, "nx": req.nx, "ny": req.ny, "preset": req.preset,
    }
    _evict_old_jobs()

    def _run():
        try:
            def progress(stage, pct):
                jobs[job_id]["stage"]    = stage
                jobs[job_id]["progress"] = pct

            progress("Generating OpenFOAM case files…", 8)
            generate_case(req.preset, case_dir, {
                "nx": req.nx, "ny": req.ny,
                "U_in": req.U_in, "baseTemp": req.baseTemp,
                "rho_out": req.rho_out, "tau": req.tau,
            })
            progress("Submitting to OpenFOAM…", 12)
            run_case(case_dir, progress_cb=progress)
            jobs[job_id].update({"status": "done", "progress": 100, "stage": "Complete"})
            log.info(f"Job {job_id}: done")
        except Exception as e:
            log.error(f"Job {job_id} failed: {e}")
            jobs[job_id].update({"status": "error", "detail": str(e)})
        finally:
            _foam_sem.release()

    threading.Thread(target=_run, daemon=True).start()
    return {"job_id": job_id}


@app.get("/foam/status/{job_id}", dependencies=[Depends(require_auth)])
def foam_status(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404)
    return jobs[job_id]


@app.get("/foam/fields/{job_id}", dependencies=[Depends(require_auth)])
def foam_fields(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404)
    j = jobs[job_id]
    if j["status"] != "done":
        raise HTTPException(400, "Job not done yet")
    from of_runner import parse_fields
    try:
        return JSONResponse(parse_fields(j["case_dir"], j["nx"], j["ny"],
                                         preset=j.get("preset", "natconv")))
    except Exception as e:
        raise HTTPException(500, str(e))


# ── Fan / Compressor Euler analytical prediction ──────────────────────────────
class EulerFanRequest(BaseModel):
    rpm:      float = 1200.0
    D_fan:    float = 0.30     # m — impeller outer diameter
    fluid:    str   = "air"    # key from FLUIDS dict
    rho:      float | None = None
    mu:       float | None = None
    beta2:    float = 25.0     # blade exit angle, degrees (backward-curved)
    phi2:     float = 0.18     # meridional velocity coefficient
    eta_h:    float = 0.82     # hydraulic efficiency
    b2_D2:    float = 0.05     # blade width/diameter ratio
    n_blades: int   = 7


@app.post("/euler/fan", dependencies=[Depends(require_auth)])
def euler_fan(req: EulerFanRequest):
    from of_fan_cases import compute_euler_performance
    result = compute_euler_performance(
        rpm=req.rpm, D_fan=req.D_fan, fluid=req.fluid,
        rho_override=req.rho, mu_override=req.mu,
        beta2_deg=req.beta2, phi2=req.phi2,
        eta_h=req.eta_h, b2_D2=req.b2_D2, n_blades=req.n_blades,
    )
    return result


# ── Fan MRFSimpleFoam CFD run ─────────────────────────────────────────────────
class FanCFDRequest(BaseModel):
    rpm:   float = 1200.0
    D_fan: float = 0.30
    fluid: str   = "air"
    rho:   float | None = None
    mu:    float | None = None


@app.post("/foam/fan", dependencies=[Depends(require_auth)])
def foam_fan_run(req: FanCFDRequest):
    from of_fan_cases import generate_fan_mrf_case
    from of_fan_runner import run_fan_case

    if not _foam_sem.acquire(blocking=False):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            detail="An OpenFOAM job is already running — try again when it finishes.")

    job_id   = str(uuid.uuid4())[:8]
    case_dir = os.path.join(tempfile.gettempdir(), f"vapsim_fan_{job_id}")

    jobs[job_id] = {
        "status": "running", "stage": "Generating case…", "progress": 5,
        "case_dir": case_dir, "type": "fan",
        "rpm": req.rpm, "D_fan": req.D_fan, "fluid": req.fluid,
    }
    _evict_old_jobs()

    def _run():
        try:
            def cb(stage, pct):
                jobs[job_id]["stage"]    = stage
                jobs[job_id]["progress"] = pct

            cb("Generating simpleFoam (MRF) case…", 8)
            generate_fan_mrf_case(case_dir, req.rpm, req.D_fan, req.fluid,
                                  req.rho, req.mu)
            run_fan_case(case_dir, progress_cb=cb)
            jobs[job_id].update({"status": "done", "progress": 100, "stage": "Complete"})
            log.info(f"Fan job {job_id}: done")
        except Exception as e:
            log.error(f"Fan job {job_id} failed: {e}")
            jobs[job_id].update({"status": "error", "detail": str(e)})
        finally:
            _foam_sem.release()

    threading.Thread(target=_run, daemon=True).start()
    return {"job_id": job_id}


@app.get("/foam/fan/{job_id}", dependencies=[Depends(require_auth)])
def foam_fan_status(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404)
    return jobs[job_id]


@app.get("/foam/fan/{job_id}/fields", dependencies=[Depends(require_auth)])
def foam_fan_fields(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404)
    j = jobs[job_id]
    if j["status"] != "done":
        raise HTTPException(400, "Job not done yet")
    from of_fan_runner import parse_fan_results
    try:
        return JSONResponse(parse_fan_results(j["case_dir"]))
    except Exception as e:
        raise HTTPException(500, str(e))


# ── Model (STL upload) snappyHexMesh CFD run ──────────────────────────────────
@app.post("/foam/model", dependencies=[Depends(require_auth)])
async def foam_model_run(rpm: float = Form(1200.0), tempC: float = Form(20.0),
                          fluid: str = Form("air"), stl: UploadFile = File(...)):
    from of_model_cases import generate_snappy_case
    from of_model_runner import run_model_case, parse_model_results

    if not _foam_sem.acquire(blocking=False):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            detail="A job is already running.")

    job_id   = str(uuid.uuid4())[:8]
    case_dir = os.path.join(tempfile.gettempdir(), f"vapmodel_{job_id}")
    stl_path = os.path.join(tempfile.gettempdir(), f"vapmodel_{job_id}_upload.stl")
    with open(stl_path, "wb") as f:
        f.write(await stl.read())

    jobs[job_id] = {"status": "running", "stage": "Meshing…", "progress": 5,
                    "case_dir": case_dir, "type": "model"}
    _evict_old_jobs()

    def _run():
        try:
            def cb(stage, pct):
                jobs[job_id].update(stage=stage, progress=pct)

            generate_snappy_case(case_dir, stl_path, rpm, tempC, fluid, layers=True)
            try:
                run_model_case(case_dir, progress_cb=cb, layers=True)
            except Exception as e_fine:
                cb("Fine mesh failed — retrying coarser…", 18)
                shutil.rmtree(case_dir, ignore_errors=True)
                generate_snappy_case(case_dir, stl_path, rpm, tempC, fluid, layers=False)
                run_model_case(case_dir, progress_cb=cb, layers=False)
                jobs[job_id]["accuracy"] = "reduced"
                jobs[job_id]["retry_reason"] = str(e_fine)[:300]
            jobs[job_id].update(status="done", progress=100, stage="Complete")
            log.info(f"Model job {job_id}: done")
        except Exception as e:
            log.error(f"Model job {job_id} failed: {e}")
            jobs[job_id].update(status="error", detail=str(e)[:1200])
        finally:
            _foam_sem.release()
            if os.path.exists(stl_path):
                os.remove(stl_path)

    threading.Thread(target=_run, daemon=True).start()
    return {"job_id": job_id}


@app.get("/foam/model/{job_id}", dependencies=[Depends(require_auth)])
def foam_model_status(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404)
    return jobs[job_id]


@app.get("/foam/model/{job_id}/fields", dependencies=[Depends(require_auth)])
def foam_model_fields(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404)
    j = jobs[job_id]
    if j["status"] != "done":
        raise HTTPException(400, "Job not done yet")
    from of_model_runner import parse_model_results
    try:
        return JSONResponse(parse_model_results(j["case_dir"]))
    except Exception as e:
        raise HTTPException(500, str(e))


# ── Health (no auth — used by cloudflared health checks) ──────────────────────
@app.get("/health")
def health():
    import subprocess
    of_ok = False
    for bashrc in ["/usr/lib/openfoam/openfoam2406/etc/bashrc",
                   "/opt/openfoam12/etc/bashrc"]:
        if os.path.exists(bashrc):
            r = subprocess.run(["bash", "-c",
                                f"source {bashrc} 2>/dev/null && which blockMesh"],
                               capture_output=True, timeout=10)
            if r.returncode == 0:
                of_ok = True
                break
    return {"status": "ok", "openfoam": of_ok, "auth": _AUTH_ON}


# ── Entry ─────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")
