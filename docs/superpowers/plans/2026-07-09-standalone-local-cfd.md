# Standalone Local Max-Accuracy CFD — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a user clone vapor_sim from GitHub and run it on their own strong PC via a one-click script, getting real max-accuracy OpenFOAM CFD (snappyHexMesh + MRF) on an uploaded fan STL.

**Architecture:** Reuse the existing FastAPI + OpenFOAM-in-Docker stack. Add a standalone Docker Compose file + one-click launchers (Phase 1); a geometry-aware CFD pipeline that meshes around an uploaded STL and solves in parallel (Phase 2); and a temperature control, torque output, and fine→coarse failure-retry (Phase 3).

**Tech Stack:** Python 3.10, FastAPI, OpenFOAM v2406 (ESI), Docker Compose, pytest, Three.js (frontend, already present).

## Global Constraints

- OpenFOAM version: ESI **v2406**; source `/usr/lib/openfoam/openfoam2406/etc/bashrc` (fallbacks already in `of_fan_runner.OF_BASHRC_CANDIDATES`).
- Incompressible `simpleFoam` + MRF only. Pressure field `p` is **kinematic** `[0 2 -2 0 0 0 0]`; convert ΔP to Pa by ×ρ.
- Solver mesh must be a **single connected region** (`checkMesh` → "Number of regions: 1").
- `mpirun` runs as **root** in the container → every `mpirun` call MUST include `--allow-run-as-root`.
- Standalone app runs **auth off** (no `VAPOR_USER`/`VAPOR_PASS`), bound to `127.0.0.1:7888`.
- Never fabricate results: on solver/mesh failure, retry coarser, else return a specific diagnostic.
- Fan axis = vertical/flow axis (Z-up in the case); air drawn top (inlet) → bottom (outlet).
- Code is baked into the image via `COPY . .` — after editing, rebuild (`docker compose ... up --build`), never just restart.

---

## File Structure

**New files (all under `apps/vapor_sim/`):**
- `docker-compose.standalone.yml` — single-service local deployment, full hardware, auth off.
- `run.sh` / `run.bat` — one-click launchers (Mac-Linux / Windows).
- `.env.example` — documents optional env; standalone leaves auth blank.
- `of_fluids.py` — fluid DB + temperature→(ρ, μ, ν) helpers. Pure, unit-tested.
- `of_model_cases.py` — generate an OpenFOAM case that meshes around an uploaded STL.
- `of_model_runner.py` — run the parallel mesh+solve pipeline; parse results.
- `tests/` — pytest suite + `tests/fixtures/make_test_stl.py` (writes a watertight box STL).
- `requirements-dev.txt` — `pytest`.

**Modified files:**
- `vapor_server.py` — add `POST /foam/model`, `GET /foam/model/{id}`, `GET /foam/model/{id}/fields`.
- `vapor_sim.html` — send uploaded STL to server, poll, render ΔP/Q/torque/Re; temperature control.
- `README.md` — non-developer standalone instructions.
- `requirements.txt` — add `python-multipart` (FastAPI file upload).

---

# PHASE 1 — Standalone launcher (dad can run today's app at full power)

## Task 1: Standalone Docker Compose

**Files:**
- Create: `apps/vapor_sim/docker-compose.standalone.yml`
- Create: `apps/vapor_sim/.env.example`

**Interfaces:**
- Produces: a compose project exposing the app on `127.0.0.1:7888`, auth off, no resource caps.

- [ ] **Step 1: Write the compose file**

```yaml
# docker-compose.standalone.yml — run vapor_sim locally on your own PC.
# Uses all available CPU/RAM; no auth (local single-user).
services:
  vapor-sim:
    build:
      context: .
      dockerfile: Dockerfile
    restart: unless-stopped
    ports:
      - "127.0.0.1:7888:7888"
    environment:
      - VAPOR_USER=      # auth off for local use
      - VAPOR_PASS=
    volumes:
      - ./_local_cases:/tmp/vapor_cases   # optional: inspect cases on the host
```

- [ ] **Step 2: Write `.env.example`**

```bash
# Optional. Set BOTH to require a login (only needed if you expose the app).
# Leave blank for local single-user use.
VAPOR_USER=
VAPOR_PASS=
```

- [ ] **Step 3: Build and start**

Run: `cd apps/vapor_sim && docker compose -f docker-compose.standalone.yml up --build -d`
Expected: image builds, container `vapor_sim-vapor-sim-1` starts.

- [ ] **Step 4: Verify health and full-hardware visibility**

Run: `curl -s http://localhost:7888/health` → Expected: `{"status":"ok","openfoam":true,"auth":false}`
Run: `docker compose -f docker-compose.standalone.yml exec vapor-sim nproc` → Expected: equals host core count.

- [ ] **Step 5: Commit**

```bash
git add docker-compose.standalone.yml .env.example
git commit -m "feat: standalone docker-compose for local full-power runs"
```

## Task 2: One-click launchers

**Files:**
- Create: `apps/vapor_sim/run.sh`
- Create: `apps/vapor_sim/run.bat`

**Interfaces:**
- Consumes: `docker-compose.standalone.yml` from Task 1.
- Produces: double-click entry points that build, wait for health, and open the browser.

- [ ] **Step 1: Write `run.sh`**

```bash
#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed. Install Docker Desktop: https://www.docker.com/products/docker-desktop/"
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "Docker Desktop isn't running. Start it, then run this script again."
  exit 1
fi

echo "Building and starting Vapor Sim (first run downloads OpenFOAM — a few minutes)…"
docker compose -f docker-compose.standalone.yml up --build -d

echo -n "Waiting for the app to be ready"
for _ in $(seq 1 150); do
  if curl -sf http://localhost:7888/health >/dev/null 2>&1; then echo " — ready!"; break; fi
  echo -n "."; sleep 2
done

URL="http://localhost:7888"
if   command -v open   >/dev/null 2>&1; then open "$URL"
elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL"
else echo "Open $URL in your browser."; fi
```

- [ ] **Step 2: Make it executable and write `run.bat`**

Run: `chmod +x apps/vapor_sim/run.sh`

```bat
@echo off
cd /d "%~dp0"

where docker >nul 2>nul
if errorlevel 1 (
  echo Docker is not installed. Install Docker Desktop: https://www.docker.com/products/docker-desktop/
  pause & exit /b 1
)
docker info >nul 2>nul
if errorlevel 1 (
  echo Docker Desktop isn't running. Start it, then run this again.
  pause & exit /b 1
)

echo Building and starting Vapor Sim (first run downloads OpenFOAM - a few minutes)...
docker compose -f docker-compose.standalone.yml up --build -d

echo Waiting for the app to be ready...
for /l %%i in (1,1,150) do (
  curl -sf http://localhost:7888/health >nul 2>nul && goto :ready
  timeout /t 2 >nul
)
:ready
start "" http://localhost:7888
```

- [ ] **Step 3: Test the launcher end-to-end**

Run: `cd apps/vapor_sim && ./run.sh`
Expected: builds, prints "ready!", opens browser to the app; `RUN CFD` (parametric fan) completes.

- [ ] **Step 4: Commit**

```bash
git add run.sh run.bat
git commit -m "feat: one-click run.sh/run.bat launchers over Docker"
```

## Task 3: README for non-developers

**Files:**
- Modify: `apps/vapor_sim/README.md` (prepend a "Run it on your own PC" section)

- [ ] **Step 1: Add the section at the top of README.md**

```markdown
## Run it on your own PC (standalone)

1. Install **Docker Desktop** once: https://www.docker.com/products/docker-desktop/ — open it and let it finish starting.
2. Download this project (green **Code → Download ZIP** on GitHub, then unzip; or `git clone`).
3. Open the `vapor_sim` folder and:
   - **Windows:** double-click **`run.bat`**
   - **Mac/Linux:** double-click **`run.sh`** (or run `./run.sh` in a terminal)
4. Your browser opens to the app. Upload a fan `.STL`, set RPM and air temperature, click **RUN CFD**.

The first launch downloads OpenFOAM (a few minutes). Later launches are fast.
STL tips: export in **millimeters or meters**, make it **watertight** (no holes),
and orient the fan so its spin axis points **up/down**.
```

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "docs: standalone run instructions for non-developers"
```

---

# PHASE 2 — Real CFD on an uploaded STL

## Task 4: Fluid properties module (`of_fluids.py`)

**Files:**
- Create: `apps/vapor_sim/of_fluids.py`
- Create: `apps/vapor_sim/requirements-dev.txt`
- Create: `apps/vapor_sim/tests/test_fluids.py`

**Interfaces:**
- Produces:
  - `FLUIDS: dict[str, dict]` — keys `air`, `r134a_vap`, `r410a_vap` (moved from `of_fan_cases.FLUIDS`).
  - `air_properties(temp_c: float, p_pa: float = 101325.0) -> dict` → `{"rho": float, "mu": float, "nu": float}` via ideal gas ρ=P/(R·T) and Sutherland μ.
  - `fluid_properties(fluid: str, temp_c: float, p_pa: float = 101325.0) -> dict` → same shape; `air` uses `air_properties`, refrigerant vapors scale DB ρ by (T_ref/T) and use DB μ.

- [ ] **Step 1: Write `requirements-dev.txt`**

```
pytest
```

- [ ] **Step 2: Write the failing test**

```python
# tests/test_fluids.py
import math
from of_fluids import air_properties, fluid_properties, FLUIDS

def test_air_density_drops_with_temperature():
    cold = air_properties(0.0)
    hot  = air_properties(80.0)
    assert cold["rho"] > hot["rho"]           # hotter air is less dense
    assert math.isclose(cold["rho"], 1.293, rel_tol=0.02)   # ~1.29 kg/m3 at 0 C
    assert hot["mu"] > cold["mu"]             # viscosity rises with T (Sutherland)
    assert math.isclose(air_properties(20.0)["nu"],
                        air_properties(20.0)["mu"]/air_properties(20.0)["rho"], rel_tol=1e-9)

def test_fluid_properties_dispatch():
    assert "rho" in fluid_properties("air", 20.0)
    assert set(FLUIDS) >= {"air", "r134a_vap", "r410a_vap"}
```

- [ ] **Step 3: Run test to verify it fails**

Run: `cd apps/vapor_sim && python -m pytest tests/test_fluids.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'of_fluids'`.

- [ ] **Step 4: Write `of_fluids.py`**

```python
"""Fluid database + temperature-dependent air properties (ideal gas + Sutherland)."""

FLUIDS = {
    "air":       {"name": "Air",              "rho": 1.204, "mu": 1.825e-5, "R": 287.0},
    "r134a_vap": {"name": "R-134a Vapour",    "rho": 14.43, "mu": 1.08e-5,  "R": 81.49, "T_ref": 278.15},
    "r410a_vap": {"name": "R-410A Vapour",    "rho": 35.6,  "mu": 1.26e-5,  "R": 54.2,  "T_ref": 278.15},
}

# Sutherland constants for air
_MU_REF = 1.716e-5      # Pa*s at T_REF
_T_REF  = 273.15        # K
_S      = 110.4         # K
_R_AIR  = 287.05        # J/(kg*K)

def air_properties(temp_c: float, p_pa: float = 101325.0) -> dict:
    T = temp_c + 273.15
    rho = p_pa / (_R_AIR * T)
    mu  = _MU_REF * (T / _T_REF) ** 1.5 * (_T_REF + _S) / (T + _S)
    return {"rho": rho, "mu": mu, "nu": mu / rho}

def fluid_properties(fluid: str, temp_c: float, p_pa: float = 101325.0) -> dict:
    if fluid == "air":
        return air_properties(temp_c, p_pa)
    f = FLUIDS.get(fluid, FLUIDS["air"])
    T = temp_c + 273.15
    T_ref = f.get("T_ref", 278.15)
    rho = f["rho"] * (T_ref / T)      # ideal-gas density scaling from DB reference
    mu  = f["mu"]
    return {"rho": rho, "mu": mu, "nu": mu / rho}
```

- [ ] **Step 5: Run test to verify it passes**

Run: `cd apps/vapor_sim && python -m pytest tests/test_fluids.py -v`
Expected: PASS (2 passed).

- [ ] **Step 6: Commit**

```bash
git add of_fluids.py requirements-dev.txt tests/test_fluids.py
git commit -m "feat: of_fluids temperature-dependent properties module"
```

## Task 5: Test STL fixture generator

**Files:**
- Create: `apps/vapor_sim/tests/fixtures/make_test_stl.py`
- Create: `apps/vapor_sim/tests/fixtures/watertight_box.stl` (generated output, committed)

**Interfaces:**
- Produces: `write_box_stl(path, size=0.1)` → a watertight ASCII STL of a cube centered at origin (a valid solid for snappyHexMesh to wrap).

- [ ] **Step 1: Write the generator**

```python
# tests/fixtures/make_test_stl.py
"""Write a watertight ASCII STL cube — a minimal valid solid for meshing tests."""
import sys

def write_box_stl(path: str, size: float = 0.1, name: str = "model"):
    h = size / 2.0
    v = [(-h,-h,-h),(h,-h,-h),(h,h,-h),(-h,h,-h),(-h,-h,h),(h,-h,h),(h,h,h),(-h,h,h)]
    quads = [ (0,1,2,3,(0,0,-1)), (4,7,6,5,(0,0,1)), (0,4,5,1,(0,-1,0)),
              (1,5,6,2,(1,0,0)),  (2,6,7,3,(0,1,0)), (3,7,4,0,(-1,0,0)) ]
    tris = []
    for a,b,c,d,n in quads:
        tris.append((v[a],v[b],v[c],n)); tris.append((v[a],v[c],v[d],n))
    with open(path, "w") as f:
        f.write(f"solid {name}\n")
        for p1,p2,p3,n in tris:
            f.write(f"  facet normal {n[0]} {n[1]} {n[2]}\n    outer loop\n")
            for p in (p1,p2,p3):
                f.write(f"      vertex {p[0]} {p[1]} {p[2]}\n")
            f.write("    endloop\n  endfacet\n")
        f.write(f"endsolid {name}\n")

if __name__ == "__main__":
    write_box_stl(sys.argv[1] if len(sys.argv) > 1 else "watertight_box.stl")
```

- [ ] **Step 2: Generate the fixture**

Run: `cd apps/vapor_sim/tests/fixtures && python make_test_stl.py watertight_box.stl`
Expected: `watertight_box.stl` created (12 facets).

- [ ] **Step 3: Commit**

```bash
git add tests/fixtures/make_test_stl.py tests/fixtures/watertight_box.stl
git commit -m "test: watertight box STL fixture + generator"
```

## Task 6: Snappy case generator (`of_model_cases.py`)

**Files:**
- Create: `apps/vapor_sim/of_model_cases.py`
- Create: `apps/vapor_sim/tests/test_model_cases.py`

**Interfaces:**
- Consumes: `of_fluids.fluid_properties`; header/writer helpers `_w`, `_hdr` (copy the two small helpers from `of_fan_cases.py:209-224` — they are trivial and keeping the module self-contained avoids a fragile import).
- Produces: `generate_snappy_case(case_dir, stl_path, rpm, temp_c=20.0, fluid="air", layers=True) -> dict` returning `meta` (rho, mu, omega, axis, bbox, R_fan, chamber dims). Writes a complete case tree: `constant/triSurface/model.stl`, `system/{blockMeshDict,surfaceFeatureExtractDict,snappyHexMeshDict,topoSetDict,controlDict,fvSchemes,fvSolution,decomposeParDict}`, `constant/{MRFProperties,transportProperties,turbulenceProperties}`, `0/{p,U,k,omega,nut}`, `meta.json`.

**Reference (reuse, don't reinvent):** the proven-correct `MRFProperties`, `transportProperties`, `turbulenceProperties`, `0/` fields (kinematic `p [0 2 -2]`, U/k/omega/nut), `fvSchemes`, and `fvSolution` from `of_fan_cases.py` (lines ~410–647). Adapt patch names to `inlet`/`outlet`/`walls`/`model` and set `nu` from `of_fluids`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_model_cases.py
import os, json, tempfile
from of_model_cases import generate_snappy_case
from tests.fixtures.make_test_stl import write_box_stl

def test_generate_snappy_case_writes_expected_files():
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "box.stl"); write_box_stl(stl, size=0.1)
        case = os.path.join(d, "case")
        meta = generate_snappy_case(case, stl, rpm=1200, temp_c=20.0, fluid="air")
        for rel in ["constant/triSurface/model.stl", "system/blockMeshDict",
                    "system/snappyHexMeshDict", "system/topoSetDict",
                    "constant/MRFProperties", "constant/transportProperties",
                    "0/p", "0/U", "meta.json"]:
            assert os.path.exists(os.path.join(case, rel)), rel
        # kinematic pressure dimensions
        assert "[0 2 -2 0 0 0 0]" in open(os.path.join(case, "0/p")).read()
        # MRF omega derived from rpm (1200 rpm -> 125.66 rad/s)
        assert abs(meta["omega"] - 1200*3.14159265/30) < 0.1
        # snappy references the STL and a location in the open air (not inside the box)
        snappy = open(os.path.join(case, "system/snappyHexMeshDict")).read()
        assert "model.stl" in snappy and "locationInMesh" in snappy

def test_hotter_air_gives_lower_density_in_meta():
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "box.stl"); write_box_stl(stl)
        m20 = generate_snappy_case(os.path.join(d,"c20"), stl, 1200, 20.0, "air")
        m80 = generate_snappy_case(os.path.join(d,"c80"), stl, 1200, 80.0, "air")
        assert m80["rho"] < m20["rho"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd apps/vapor_sim && python -m pytest tests/test_model_cases.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'of_model_cases'`.

- [ ] **Step 3: Implement `of_model_cases.py`**

Implement `generate_snappy_case` with these concrete rules:

1. **Bounding box & chamber** — parse the STL bounding box (min/max per axis; a small ASCII+binary STL reader ~30 lines, or reuse the frontend's logic ported to Python). Let `W` = max transverse extent, `H` = axial (Z) extent. Chamber: `x,y ∈ ±(1.6·W)`, `z ∈ [z_min − 1.5·H_pad, z_max + 1.0·H_pad]` with `H_pad = max(H, W)`. `inlet` = top (max Z) face, `outlet` = bottom (min Z), `walls` = 4 sides. Background `blockMeshDict` cells ≈ `cs0 = W/12` (uniform), counts from chamber extents / `cs0`. Follow the connected-mesh vertex/ordering conventions from `of_fan_cases.py:305-386` (single hex block here — no interfaces).
2. **`surfaceFeatureExtractDict`** — extract features of `model.stl`, `includedAngle 150`.
3. **`snappyHexMeshDict`** —
   - `castellatedMesh true; snap true; addLayers <layers>;`
   - `geometry { model.stl { type triSurfaceMesh; name model; } }`
   - `refinementSurfaces { model { level (3 4); } }` (fine when `layers`, `(2 2)` for coarse retry — pass a `refine` tuple param).
   - `locationInMesh (0 0 <z_inlet_minus_a_bit>)` — a point guaranteed in open air near the inlet, never inside the box.
   - `addLayersControls { nSurfaceLayers 3; expansionRatio 1.2; finalLayerThickness 0.4; minThickness 0.1; }` when `layers`.
   - standard `castellatedMeshControls`/`snapControls`/`meshQualityControls` (copy ESI defaults).
4. **`topoSetDict`** — `cylinderToCell` about axis `(0 0 z_lo)`→`(0 0 z_hi)` spanning the part, radius `1.05·R_fan` (`R_fan` = half max transverse extent) → `cellZone fanZone` (`setToCellZone`). Mirrors `of_fan_cases.py:388-408` but cylinder not box.
5. **`MRFProperties`** — `cellZone fanZone; axis (0 0 1); origin (0 0 <z_mid>); omega <rpm*pi/30>; nonRotatingPatches (inlet outlet walls model);`.
6. **`transportProperties`** — `nu` from `of_fluids.fluid_properties(fluid, temp_c)["nu"]`.
7. **`turbulenceProperties`, `0/{p,U,k,omega,nut}`, `fvSchemes`, `fvSolution`** — reuse `of_fan_cases.py` verbatim except: patch set is `inlet/outlet/walls/model`; `model` uses `noSlip` (U), `zeroGradient` (p), and wall functions (k/omega/nut); `p` stays `[0 2 -2 0 0 0 0]`; U inlet a small axial seed `(0 0 -U_seed)` (downward), outlet `zeroGradient`.
8. **`controlDict`** — `application simpleFoam; endTime 500; writeInterval 100;` plus function objects: `forces` on patch `model` (`libs (forces); CofR (0 0 <z_mid>); rho rhoInf; rhoInf 1;` — kinematic; torque scaled by ρ in the parser), `surfaceFieldValue` areaAverage of `p` on `inlet` and `outlet`, and flux `sum` of `phi` on `outlet`.
9. **`decomposeParDict`** — `numberOfSubdomains` set by caller (Task 7 writes it at run time via `of_model_runner`; generator writes a default of 2 with `method scotch`).
10. Write `meta.json` with `{rho, mu, omega, axis:[0,0,1], bbox, R_fan, z_mid, U_seed, fluid, temp_c}`.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd apps/vapor_sim && python -m pytest tests/test_model_cases.py -v`
Expected: PASS (2 passed).

- [ ] **Step 5: Commit**

```bash
git add of_model_cases.py tests/test_model_cases.py
git commit -m "feat: snappyHexMesh case generator for uploaded STL fans"
```

## Task 7: Parallel runner + parser (`of_model_runner.py`)

**Files:**
- Create: `apps/vapor_sim/of_model_runner.py`
- Create: `apps/vapor_sim/tests/test_model_runner.py`

**Interfaces:**
- Consumes: `of_model_cases.generate_snappy_case`; OpenFOAM env via `of_fan_runner._of_env`.
- Produces:
  - `run_model_case(case_dir, cores=None, layers=True, progress_cb=None) -> None` — runs the pipeline in parallel; raises `RuntimeError` with a diagnostic on failure.
  - `parse_model_results(case_dir) -> dict` → `{dP_Pa, Q_m3s, torque_Nm, power_W, Re, fields_2d, warnings, source}`.

- [ ] **Step 1: Write the pipeline (concrete command sequence)**

`run_model_case` runs, updating `progress_cb(stage, pct)` at each step:

```
env  = of_fan_runner._of_env()            # raises if OpenFOAM missing
cores = cores or max(1, os.cpu_count())
write decomposeParDict numberOfSubdomains=cores
surfaceFeatureExtract -case CASE                             # 8%
blockMesh -case CASE                                         # 12%
decomposePar -case CASE -force                               # 15%
mpirun --allow-run-as-root -np CORES snappyHexMesh -overwrite -parallel -case CASE   # 20-55%
reconstructParMesh -constant -mergeTol 1e-6 -case CASE       # 58%
checkMesh -case CASE   → assert "Number of regions: 1"       # 60%
topoSet -case CASE                                           # 63%
decomposePar -case CASE -force                               # 65%
mpirun --allow-run-as-root -np CORES simpleFoam -parallel -case CASE   # 65-92% (stream latest "Time = N" for %)
reconstructPar -latestTime -case CASE                        # 94%
parse (95%)                                                  # 95-100%
```

- Each external step: `subprocess.run([...], cwd=case_dir, env=env, stdout=log, stderr=STDOUT, timeout=T)`. `T`: mesh steps 1200 s; solver 2700 s. On nonzero return, read the step log tail and `raise RuntimeError(f"{step} failed:\n{tail}")`.
- `checkMesh` region assertion: if not "Number of regions: 1", raise `RuntimeError("mesh split into multiple regions — STL likely not watertight")`.

- [ ] **Step 2: Write `parse_model_results`**

- Load `meta.json`. Read `postProcessing/.../surfaceFieldValue*` logs for `p` areaAverage on inlet/outlet → `dP_Pa = rho*(p_out - p_in)`. Read `phi` sum on outlet → `Q_m3s = abs(phi_out)`. Read `postProcessing/forces/.../force.dat`+`moment.dat` → moment about Z → `torque_Nm = rho * Mz` (kinematic scaling); `power_W = torque_Nm * omega`. `Re = rho*U_tip*D/mu` with `U_tip = omega*R_fan`. Build a `fields_2d` midplane slice reusing the parsing approach in `of_fan_runner.parse_fan_results` (lines 148-411). `source = "simpleFoam (MRF, snappy)"`.

- [ ] **Step 3: Write the integration test (marked slow)**

```python
# tests/test_model_runner.py
import os, tempfile, pytest
from of_model_cases import generate_snappy_case
from of_model_runner import run_model_case, parse_model_results
from tests.fixtures.make_test_stl import write_box_stl

@pytest.mark.slow
def test_pipeline_runs_on_box_stl():
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "box.stl"); write_box_stl(stl, size=0.1)
        case = os.path.join(d, "case")
        generate_snappy_case(case, stl, rpm=1200, temp_c=20.0, fluid="air", layers=False)
        run_model_case(case, cores=2, layers=False)
        res = parse_model_results(case)
        assert res["source"].startswith("simpleFoam")
        assert res["Q_m3s"] >= 0.0
        assert "torque_Nm" in res
```

- [ ] **Step 4: Run tests**

Fast: `cd apps/vapor_sim && python -m pytest tests/test_model_runner.py -v -m "not slow"` → Expected: PASS (collection only, 0 selected or import ok).
Slow (in container): `docker compose -f docker-compose.standalone.yml exec vapor-sim python -m pytest tests/test_model_runner.py -v -m slow` → Expected: PASS (runs full mesh+solve on the box, a few minutes).

- [ ] **Step 5: Commit**

```bash
git add of_model_runner.py tests/test_model_runner.py
git commit -m "feat: parallel snappy+simpleFoam runner and results parser"
```

## Task 8: API endpoints

**Files:**
- Modify: `apps/vapor_sim/vapor_server.py` (add endpoints after the fan endpoints, ~line 257)
- Modify: `apps/vapor_sim/requirements.txt` (add `python-multipart`)
- Create: `apps/vapor_sim/tests/test_api_model.py`

**Interfaces:**
- Consumes: `of_model_cases.generate_snappy_case`, `of_model_runner.run_model_case/parse_model_results`, existing `_foam_sem`, `jobs`, `_evict_old_jobs`.
- Produces: `POST /foam/model` (multipart `stl` + form fields `rpm,tempC,fluid`) → `{job_id}`; `GET /foam/model/{id}`; `GET /foam/model/{id}/fields`.

- [ ] **Step 1: Add `python-multipart` to requirements.txt**

Append line: `python-multipart`

- [ ] **Step 2: Write the endpoint (mirrors `/foam/fan`, `vapor_server.py:198-257`)**

```python
from fastapi import UploadFile, File, Form

@app.post("/foam/model", dependencies=[Depends(require_auth)])
async def foam_model_run(rpm: float = Form(1200.0), tempC: float = Form(20.0),
                         fluid: str = Form("air"), stl: UploadFile = File(...)):
    from of_model_cases import generate_snappy_case
    from of_model_runner import run_model_case, parse_model_results
    if not _foam_sem.acquire(blocking=False):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="A job is already running.")
    job_id   = str(uuid.uuid4())[:8]
    case_dir = os.path.join(tempfile.gettempdir(), f"vapmodel_{job_id}")
    os.makedirs(case_dir, exist_ok=True)
    stl_path = os.path.join(case_dir, "upload.stl")
    with open(stl_path, "wb") as f:
        f.write(await stl.read())
    jobs[job_id] = {"status": "running", "stage": "Meshing…", "progress": 5,
                    "case_dir": case_dir, "type": "model"}
    _evict_old_jobs()
    def _run():
        try:
            def cb(stage, pct): jobs[job_id].update(stage=stage, progress=pct)
            generate_snappy_case(case_dir, stl_path, rpm, tempC, fluid, layers=True)
            try:
                run_model_case(case_dir, progress_cb=cb, layers=True)
            except Exception as e_fine:
                cb("Fine mesh failed — retrying coarser…", 18)
                generate_snappy_case(case_dir, stl_path, rpm, tempC, fluid, layers=False)
                run_model_case(case_dir, progress_cb=cb, layers=False)
                jobs[job_id]["accuracy"] = "reduced"
                jobs[job_id]["retry_reason"] = str(e_fine)[:300]
            jobs[job_id].update(status="done", progress=100, stage="Complete")
        except Exception as e:
            jobs[job_id].update(status="error", detail=str(e)[:1200])
        finally:
            _foam_sem.release()
    threading.Thread(target=_run, daemon=True).start()
    return {"job_id": job_id}

@app.get("/foam/model/{job_id}", dependencies=[Depends(require_auth)])
def foam_model_status(job_id: str):
    if job_id not in jobs: raise HTTPException(404)
    return jobs[job_id]

@app.get("/foam/model/{job_id}/fields", dependencies=[Depends(require_auth)])
def foam_model_fields(job_id: str):
    if job_id not in jobs: raise HTTPException(404)
    j = jobs[job_id]
    if j["status"] != "done": raise HTTPException(400, "Job not done yet")
    from of_model_runner import parse_model_results
    try:
        return JSONResponse(parse_model_results(j["case_dir"]))
    except Exception as e:
        raise HTTPException(500, str(e))
```

- [ ] **Step 3: Write an API test (no solver — monkeypatch the pipeline)**

```python
# tests/test_api_model.py
import io, of_model_cases, of_model_runner
from fastapi.testclient import TestClient
import vapor_server

def test_post_model_accepts_stl(monkeypatch):
    monkeypatch.setattr(of_model_cases, "generate_snappy_case", lambda *a, **k: {"rho":1.2})
    monkeypatch.setattr(of_model_runner, "run_model_case", lambda *a, **k: None)
    c = TestClient(vapor_server.app)
    files = {"stl": ("box.stl", io.BytesIO(b"solid model\nendsolid model\n"), "application/octet-stream")}
    r = c.post("/foam/model", data={"rpm":"1200","tempC":"20","fluid":"air"}, files=files)
    assert r.status_code == 200 and "job_id" in r.json()
```

- [ ] **Step 4: Run tests**

Run: `cd apps/vapor_sim && python -m pytest tests/test_api_model.py -v`
Expected: PASS (1 passed).

- [ ] **Step 5: Commit**

```bash
git add vapor_server.py requirements.txt tests/test_api_model.py
git commit -m "feat: /foam/model endpoints for STL-based CFD with coarse retry"
```

## Task 9: Frontend wiring — upload STL, run, render results

**Files:**
- Modify: `apps/vapor_sim/vapor_sim.html` (the model-import handler ~line 1555 and the CFD button/readout logic ~1826-1904)

**Interfaces:**
- Consumes: `POST /foam/model`, `GET /foam/model/{id}`, `GET /foam/model/{id}/fields`.
- Produces: a working "RUN CFD (accurate)" flow when a model is loaded.

- [ ] **Step 1: Keep the raw uploaded File**

In the model-import handler, store the original `File` object (e.g. `window._uploadedSTL = file;`) alongside the parsed geometry so it can be POSTed.

- [ ] **Step 2: Add `runModelCFD()`**

```javascript
async function runModelCFD() {
  if (!window._uploadedSTL) { alert("Import an .STL model first."); return; }
  const fd = new FormData();
  fd.append("stl", window._uploadedSTL);
  fd.append("rpm", fanRPM);
  fd.append("tempC", (window.airTempC ?? 20));
  fd.append("fluid", currentFluid || "air");
  const btn = document.getElementById('btnCFD');
  btn.disabled = true; btn.textContent = "⏳ Meshing…";
  const { job_id } = await (await fetch('/foam/model', { method:'POST', body: fd })).json();
  const poll = setInterval(async () => {
    const s = await (await fetch(`/foam/model/${job_id}`)).json();
    btn.textContent = `⏳ ${s.progress|0}% ${s.stage||''}`;
    if (s.status === 'done') {
      clearInterval(poll);
      const r = await (await fetch(`/foam/model/${job_id}/fields`)).json();
      showModelResults(r, s.accuracy);       // updates ΔP/Q/torque/Re readouts + field
      btn.disabled = false; btn.textContent = "▶ RUN CFD";
    } else if (s.status === 'error') {
      clearInterval(poll); alert("CFD failed:\n" + (s.detail||"unknown"));
      btn.disabled = false; btn.textContent = "▶ RUN CFD";
    }
  }, 1500);
}
```

- [ ] **Step 3: Route the CFD button to the model flow when a model is loaded**

Where `runFanCFD()` is bound (btnCFD), branch: `if (c3 && c3.modelSolid) return runModelCFD(); else return runFanCFD();`. Add `showModelResults(r, accuracy)` to write `r.dP_Pa`, `r.Q_m3s`, `r.torque_Nm`, `r.Re` into the existing readout elements and show a "reduced accuracy" badge when `accuracy === 'reduced'`.

- [ ] **Step 4: Manual verification (in the standalone app)**

Rebuild: `docker compose -f docker-compose.standalone.yml up --build -d`. Import `tests/fixtures/watertight_box.stl`, click RUN CFD → progress advances → readouts populate with ΔP/Q/torque/Re.

- [ ] **Step 5: Commit**

```bash
git add vapor_sim.html
git commit -m "feat: frontend STL upload + accurate model CFD run/readouts"
```

---

# PHASE 3 — Temperature control, torque readout, accuracy polish

## Task 10: Air-temperature control in the UI

**Files:**
- Modify: `apps/vapor_sim/vapor_sim.html` (controls panel near the RPM/fluid inputs, and `runModelCFD` already reads `window.airTempC`)

**Interfaces:**
- Produces: a temperature slider (−20…150 °C, default 20) setting `window.airTempC`, sent as `tempC`.

- [ ] **Step 1: Add the control**

```html
<label>Air temp (°C)
  <input type="range" id="airTemp" min="-20" max="150" value="20"
         oninput="window.airTempC=+this.value;document.getElementById('airTempV').textContent=this.value;updateSliderFill(this)"/>
  <span id="airTempV">20</span>
</label>
```

- [ ] **Step 2: Initialize on load**

Add `window.airTempC = 20;` in the init block near other defaults (~line 669).

- [ ] **Step 3: Manual verification**

Run two CFD runs on the box STL at 20 °C and 120 °C; confirm the ΔP readout at 120 °C is lower than at 20 °C (hotter, less dense air → less pressure rise at fixed RPM).

- [ ] **Step 4: Commit**

```bash
git add vapor_sim.html
git commit -m "feat: air-temperature control feeding CFD fluid properties"
```

## Task 11: Torque/power readout + reduced-accuracy badge

**Files:**
- Modify: `apps/vapor_sim/vapor_sim.html` (readout panel + `showModelResults`)

**Interfaces:**
- Consumes: `parse_model_results` fields `torque_Nm`, `power_W`, `accuracy`.

- [ ] **Step 1: Add readout rows**

Add `Torque (N·m)`, `Shaft power (W)` rows to the results panel with ids `rTorque`, `rPower`, and a hidden `#accBadge` span styled as a warning chip.

- [ ] **Step 2: Populate in `showModelResults`**

```javascript
function showModelResults(r, accuracy) {
  document.getElementById('rDP').textContent     = (r.dP_Pa ?? 0).toFixed(1);
  document.getElementById('rQ').textContent      = (r.Q_m3s ?? 0).toFixed(4);
  document.getElementById('rTorque').textContent = (r.torque_Nm ?? 0).toFixed(3);
  document.getElementById('rPower').textContent  = (r.power_W ?? 0).toFixed(1);
  document.getElementById('rRe').textContent     = Math.round(r.Re ?? 0);
  const badge = document.getElementById('accBadge');
  badge.style.display = accuracy === 'reduced' ? 'inline-block' : 'none';
  if (r.fields_2d) drawFieldSlice(r.fields_2d);   // existing field renderer
}
```

- [ ] **Step 3: Manual verification**

Run the box STL CFD; confirm torque/power populate and the badge appears only when the server reports `accuracy: reduced` (force it by uploading a non-watertight STL).

- [ ] **Step 4: Commit**

```bash
git add vapor_sim.html
git commit -m "feat: torque/power readouts + reduced-accuracy badge"
```

## Task 12: STL units heuristic (mm→m) + docs

**Files:**
- Modify: `apps/vapor_sim/of_model_cases.py` (in bounding-box handling)
- Modify: `apps/vapor_sim/tests/test_model_cases.py`

**Interfaces:**
- Produces: `generate_snappy_case(..., scale=None)`; when `scale is None`, auto-scale by 0.001 if the STL bounding-box diagonal > 10 (assume millimeters), else 1.0. Stored in `meta["scale"]`.

- [ ] **Step 1: Write the failing test**

```python
def test_mm_stl_is_autoscaled_to_meters():
    import tempfile, os
    from of_model_cases import generate_snappy_case
    from tests.fixtures.make_test_stl import write_box_stl
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "big.stl"); write_box_stl(stl, size=300)  # 300 "mm"
        m = generate_snappy_case(os.path.join(d,"c"), stl, 1200, 20.0, "air")
        assert m["scale"] == 0.001
        assert m["R_fan"] < 1.0     # scaled into meters
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd apps/vapor_sim && python -m pytest tests/test_model_cases.py::test_mm_stl_is_autoscaled_to_meters -v`
Expected: FAIL (scale not applied / KeyError 'scale').

- [ ] **Step 3: Implement the heuristic**

In `generate_snappy_case`, after computing the raw bbox diagonal `diag`: `scale = scale if scale is not None else (0.001 if diag > 10 else 1.0)`. Multiply all vertex coords / bbox / derived dims by `scale`; write `meta["scale"] = scale`. Write the scaled STL to `constant/triSurface/model.stl` (apply scale on copy, or set `scale` in the snappy `triSurfaceMesh`… — apply on the copied STL coordinates for a single source of truth).

- [ ] **Step 4: Run test to verify it passes**

Run: `cd apps/vapor_sim && python -m pytest tests/test_model_cases.py -v`
Expected: PASS (all model-case tests).

- [ ] **Step 5: Commit**

```bash
git add of_model_cases.py tests/test_model_cases.py
git commit -m "feat: auto-detect mm-scale STLs and convert to meters"
```

---

## Self-Review (completed against the spec)

- **Spec coverage:** Phase 1 (Tasks 1-3: compose, launchers, README). Phase 2 (Tasks 4-9: fluids, STL fixture, snappy case gen, parallel runner+parser, API, frontend). Phase 3 (Tasks 10-12: temperature control, torque/badge, mm-scale + failure-retry which is implemented in Task 8's endpoint). Outputs ΔP/Q/torque/Re ✓. Parallel/all-cores ✓ (Task 7). Auth off ✓ (Task 1). Kinematic pressure + single-region assertion ✓ (Tasks 6-7). `--allow-run-as-root` ✓ (Task 7, Global Constraints).
- **Placeholder scan:** command sequences and code are concrete; OpenFOAM dictionaries reused from the proven `of_fan_cases.py` are referenced by exact file:line rather than duplicated (legitimate existing-codebase pattern), with the genuinely-new `snappyHexMeshDict`/`topoSet` rules spelled out explicitly.
- **Type consistency:** `generate_snappy_case(case_dir, stl_path, rpm, temp_c, fluid, layers[, scale])` and `run_model_case(case_dir, cores, layers, progress_cb)` / `parse_model_results` names are consistent across Tasks 6-9; result keys `dP_Pa/Q_m3s/torque_Nm/power_W/Re/fields_2d` match between parser (Task 7) and frontend (Tasks 9,11).
- **Known follow-up:** the failure-retry lives in the API layer (Task 8) rather than a separate task — intentional, since it composes the two existing `generate/run` calls.
