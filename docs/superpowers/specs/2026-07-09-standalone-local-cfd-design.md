# Standalone Local Max-Accuracy CFD — Design Spec

**Date:** 2026-07-09
**Status:** Approved (design), pending implementation plan
**Project:** vapor_sim (fan/compressor CFD web app)

## Summary

Turn the existing vapor_sim app into a **standalone application** that a user can pull
from GitHub and run on their own strong PC via a one-click script, getting
**real, max-accuracy OpenFOAM CFD** on an uploaded fan geometry. The compute runs
locally in Docker using the machine's full cores/RAM — sidestepping the small
(2-core/3 GB) production server, where genuine fine-mesh CFD is infeasible.

Primary user: Max's dad, who has a strong PC and wants accurate results.

This is **sub-project #1** of a larger effort. Siblings (separate specs, later):
- **#2** Browser WebGPU Lattice-Boltzmann solver — approximate, real-time, per-visitor, for the public website.
- **#3** Shared UI that selects a compute backend (local OpenFOAM / browser LBM / hosted server).

## Goals

- One-click launch on Windows/Mac/Linux after `git clone` (install Docker Desktop once).
- Upload an `.STL` fan, set **RPM**, **air temperature**, and **fluid**; run real OpenFOAM CFD around that geometry.
- Use **all** local cores/RAM; "max accuracy" = fine `snappyHexMesh` + boundary layers.
- Outputs: **ΔP produced, flow rate Q, shaft torque, tip Reynolds**, plus a 3D field (velocity/pressure/thermal) in the existing viewer.
- Robust failure handling: fine → auto-retry coarse → clear diagnostic; never fabricate numbers.

## Non-goals

- No native (non-Docker) install; no packaged `.exe` (Electron/Tauri).
- No heat-transfer/buoyancy solve — temperature only sets fluid density & viscosity (isothermal `simpleFoam`+MRF).
- Axial through-flow test chamber only (air drawn top→bottom through the fan); not radial/centrifugal test rigs.
- Browser LBM solver is sub-project #2, not covered here.

## Context / existing architecture (reused)

- `vapor_server.py` — FastAPI server, port 7888, HTTP Basic auth optional, one-OpenFOAM-job-at-a-time semaphore, in-memory job store with progress.
- `of_fan_cases.py` / `of_fan_runner.py` — parametric fan case generator + runner. Recently fixed: `simpleFoam` (not removed `MRFSimpleFoam`), **kinematic pressure** `[0 2 -2]`, and a **single connected mesh** (shared blockMesh vertices). MRF via `constant/MRFProperties`.
- `Dockerfile` — Ubuntu 22.04 + ESI OpenFOAM v2406; code baked via `COPY . .` (rebuild, don't just restart).
- `docker-compose.yml` (in `apps/kogi/`) — the production server deployment (Tailscale + cloudflared, localhost-only, no resource caps defined).
- Frontend `vapor_sim.html` — Three.js viewer, already parses `.OBJ/.STL` client-side and voxelizes into an obstacle field; particle system; RPM/fluid controls.

## Architecture

Same FastAPI + OpenFOAM-in-Docker stack, run **locally** with full hardware and a
new geometry-aware meshing pipeline. Frontend sends the uploaded STL to a new
endpoint; server meshes around it with `snappyHexMesh`, solves with `simpleFoam`+MRF
(parallel), and returns performance numbers + a field for the viewer.

```
Dad's PC
 ┌───────────────────────────────────────────────────────────┐
 │ run.bat / run.sh                                           │
 │   → docker compose -f docker-compose.standalone.yml up     │
 │       (all cores/RAM, auth off, localhost:7888)            │
 │   → poll /health → open browser                            │
 └───────────────────────────────────────────────────────────┘
         │ browser (vapor_sim.html)
         │  upload STL + rpm + tempC + fluid → POST /foam/model
         ▼
 ┌───────────────────────────────────────────────────────────┐
 │ FastAPI (vapor_server.py)                                  │
 │  job store + progress; one job at a time                   │
 │   of_model_cases.generate_snappy_case()                    │
 │   of_model_runner.run_model_case()  (parallel OpenFOAM)    │
 └───────────────────────────────────────────────────────────┘
         │ poll /foam/model/{id} → GET /foam/model/{id}/fields
         ▼  ΔP, Q, torque, Re + 3D field → Three.js viewer
```

## Phase 1 — Standalone launcher + compose (independently shippable)

Goal: dad can run **today's** app at full power.

- **`docker-compose.standalone.yml`** (new, in `apps/vapor_sim/`):
  - Only the `vapor-sim` service (build from local Dockerfile).
  - `ports: "127.0.0.1:7888:7888"`; no Tailscale/cloudflared.
  - **Auth off** (no `VAPOR_USER`/`VAPOR_PASS`) — local single-user app. (Confirmed acceptable.)
  - No resource caps; container sees all host cores/RAM. Pass `OMP_NUM_THREADS`/parallel core count via env derived from `nproc` at runtime (runner reads `nproc`).
- **`run.sh`** (Mac/Linux) and **`run.bat`** (Windows):
  1. Check Docker is installed and the daemon is running; if not, print a friendly message + Docker Desktop download link and exit.
  2. `docker compose -f docker-compose.standalone.yml up --build -d`.
  3. Poll `http://localhost:7888/health` until `{"status":"ok"}` (timeout ~5 min for first build).
  4. Open the default browser to `http://localhost:7888`.
- **`README.md`** section for non-developers: install Docker Desktop → clone → double-click the script.
- **Verification:** on a clean machine (or a fresh clone), the script builds and serves; `/health` reports `openfoam: true`; the existing parametric fan `RUN CFD` works end-to-end.

## Phase 2 — STL → snappyHexMesh → solve (the real model CFD)

New modules mirroring the fixed fan modules; new endpoints.

### API
- `POST /foam/model` — multipart: `stl` file + JSON params `{ rpm, tempC, fluid, quality? }`. Returns `{ job_id }`.
- `GET /foam/model/{job_id}` — status/progress/stage/detail.
- `GET /foam/model/{job_id}/fields` — ΔP, Q, torque, Re, 3D field, warnings, source.

### `of_model_cases.generate_snappy_case(case_dir, stl_path, rpm, tempC, fluid, quality)`
1. Copy STL → `constant/triSurface/model.stl`.
2. **Chamber `blockMeshDict`**: background box sized from STL bounding box — padded transversely (~3× part width) and elongated on the **vertical/flow axis** (inlet plane above the part, outlet below). Patches: `inlet` (top), `outlet` (bottom), `walls` (sides). Uniform background cell size chosen for `snappyHexMesh` refinement levels.
3. `surfaceFeatureExtractDict` for the STL (feature edges).
4. **`snappyHexMeshDict`**: `castellatedMesh` + `snap` + `addLayers` (boundary layers). Refinement around `model` surface; `locationInMesh` a known open point (chamber center, offset from the solid). STL becomes wall patch `model`.
5. `topoSetDict`: **cylinder** `cellZone` `fanZone` around the part (from bbox, axis = vertical flow axis, radius/half-length from bbox) → `MRFProperties` (`omega` from RPM, axis = flow axis, `nonRotatingPatches` = inlet/outlet/walls/model as appropriate).
6. `transportProperties`: `nu` from temperature+fluid (see Phase 3).
7. `0/` fields: kinematic `p` `[0 2 -2]`, `U` inlet uniform (small axial seed) at top / `zeroGradient` outlet, k-ω SST (`k`, `omega`, `nut`), wall functions on `walls` + `model`.
8. `controlDict` with `forces`/`forceCoeffs` function object on patch `model` (for torque), plus `surfaceFieldValue` on inlet/outlet (ΔP) and outlet flux (Q). `fvSchemes`/`fvSolution` from the working fan case (SIMPLE, consistent).

### `of_model_runner.run_model_case(case_dir, cores, progress_cb)`
Parallel pipeline with granular progress:
`surfaceFeatureExtract` → `blockMesh` → `decomposePar` → `mpirun -np <cores> snappyHexMesh -overwrite -parallel` → `reconstructParMesh` → `checkMesh` (assert 1 region) → `topoSet` → `decomposePar` → `mpirun -np <cores> simpleFoam -parallel` (stream residuals for %; long timeout ~45 min) → `reconstructPar` → parse.
- `cores` = `nproc` (or `nproc-1`).
- Progress stages surfaced to the job store: extract, mesh-castellate, mesh-snap, mesh-layers, decompose, solve iteration N/endTime, reconstruct, parse.

### `parse_model_results(case_dir)`
- **ΔP** = ρ·(p_outlet − p_inlet) area-averages (kinematic p → ×ρ).
- **Q** = |U·n| flux through the outlet plane.
- **Torque** from the `forces` function-object output about the fan axis; report shaft power = torque·ω.
- **Re** tip Reynolds from ω, radius, ρ, μ.
- **3D field** sampled for the viewer (velocity/pressure/thermal), reusing the existing field-parse approach.

## Phase 3 — Temperature, torque, accuracy tuning, failure retry

- **Temperature → properties** (`of_fluids.py` helper): for gases, `ρ = P/(R·T)` (ideal gas, P = 1 atm default), `μ(T)` via Sutherland's law; `ν = μ/ρ`. For refrigerant vapors, use fluid-DB baseline scaled by T (documented approximation). UI adds a **temperature (°C)** control alongside RPM/fluid.
- **Torque output** wired into the readouts panel (shaft torque + power).
- **Accuracy tuning:** default = fine mesh + boundary layers (`quality` fixed to "max" for standalone; the `quality` param exists for future reuse by the hosted server).
- **Failure handling (per approved choice):**
  1. Attempt fine (with layers).
  2. On mesh failure / non-convergence / OOM-kill / timeout → **auto-retry once, coarser** (fewer refinement levels, **no** boundary layers). Mark result `accuracy: reduced` with a note.
  3. If retry also fails → return a **specific diagnostic** (e.g. parsed `checkMesh`/solver error: "STL not watertight near (x,y,z)", "diverged at iteration N"). **Never** fabricate/estimate numbers.
- Timeouts raised well above the current 360 s (≈45 min), with the watchdog reporting the last solver iteration for progress.

## Data flow summary

Upload STL (client already has it parsed) → `POST /foam/model` (STL + params) →
background thread meshes+solves in parallel → client polls status/progress →
on `done`, `GET .../fields` → viewer renders field + readouts (ΔP, Q, torque, Re).

## Testing strategy

- **Phase 1:** fresh-clone smoke test — script builds, `/health` ok, parametric `RUN CFD` completes; verify container sees all cores (`nproc` inside == host).
- **Phase 2:** a known-good watertight test STL (simple axial fan / disk) → pipeline reaches `done`, `checkMesh` = 1 region, ΔP/Q/torque returned and physically sane (ΔP>0, Q>0, torque sign matches spin). Deliberately-broken STL (non-watertight) → coarse retry, then clear diagnostic.
- **Phase 3:** temperature sweep — higher T → lower ρ → lower ΔP at fixed RPM (monotonic trend). Torque scales with RPM² trend. Fluid swap (air vs R-134a vapor) changes ρ and thus ΔP as expected.
- Compare a parametric-fan-equivalent STL against the analytical Euler prediction for order-of-magnitude sanity.

## Risks & mitigations

- **snappyHexMesh on messy STLs** — mitigated by coarse retry + diagnostics; document STL prep (watertight, correct scale/units) in README.
- **Units/scale of uploaded STL** — assume meters; expose a scale factor if parts come in mm (common). (Add a scale input; default mm→m detection heuristic from bbox size.)
- **Long runs / browser polling** — granular progress + high timeout; job store already supports it.
- **Fan axis assumption** — default fan axis = vertical flow axis; document that parts should be oriented axis-vertical (or add an axis selector later).
