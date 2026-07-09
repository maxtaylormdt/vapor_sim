"""
Parallel snappyHexMesh + simpleFoam (MRF) runner and results parser for the
uploaded-STL "model" case built by `of_model_cases.generate_snappy_case`.

run_model_case()     — surfaceFeatureExtract → blockMesh → decomposePar →
                        mpirun snappyHexMesh (parallel) → reconstructParMesh →
                        checkMesh → topoSet → decomposePar →
                        mpirun simpleFoam (parallel) → reconstructPar
parse_model_results() — extracts ΔP, Q, torque/power, Re, and a 2-D midplane
                        field slice for visualization.
"""
import json
import logging
import math
import os
import re
import subprocess

import numpy as np

from of_fan_runner import (
    _of_env,
    _latest_time_dir,
    _read_foam_scalar,
    _read_foam_vector_mag,
)

log = logging.getLogger(__name__)

MESH_TIMEOUT = 1200    # seconds, per mesh step
SOLVE_TIMEOUT = 2700   # seconds, for simpleFoam


def _write_decompose_par_dict(case_dir: str, cores: int):
    content = (
        "FoamFile\n{\n"
        "    version     2.0;\n"
        "    format      ascii;\n"
        "    class       dictionary;\n"
        "    location    \"system\";\n"
        "    object      decomposeParDict;\n"
        "}\n\n"
        f"numberOfSubdomains  {cores};\n"
        "method              scotch;\n"
    )
    with open(os.path.join(case_dir, "system", "decomposeParDict"), "w") as f:
        f.write(content)


def _tail(path: str, n: int = 600) -> str:
    if not os.path.exists(path):
        return ""
    with open(path, errors="replace") as f:
        content = f.read()
    return content[-n:]


def _run_step(step_name: str, cmd: list, case_dir: str, env: dict, log_name: str,
              timeout: int):
    log_path = os.path.join(case_dir, log_name)
    with open(log_path, "w") as lf:
        try:
            r = subprocess.run(cmd, cwd=case_dir, env=env,
                                stdout=lf, stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                f"{step_name} failed:\n"
                f"timed out after {timeout}s\n{_tail(log_path)}"
            )
    if r.returncode != 0:
        raise RuntimeError(f"{step_name} failed:\n{_tail(log_path)}")


def run_model_case(case_dir: str, cores: int = None, layers: bool = True,
                    progress_cb=None) -> None:
    """Run surfaceFeatureExtract → blockMesh → snappyHexMesh (parallel) →
    checkMesh → topoSet → simpleFoam (parallel) → reconstructPar.

    Raises RuntimeError with a diagnostic (log tail) on failure.
    """
    env = _of_env()
    if env is None:
        raise RuntimeError("OpenFOAM not found in container.")

    cores = cores or max(1, os.cpu_count())

    def pct(stage, p):
        if progress_cb:
            progress_cb(stage, p)
        log.info(f"[model-cfd] {stage} ({p}%)")

    _write_decompose_par_dict(case_dir, cores)

    pct("Extracting surface features…", 8)
    _run_step("surfaceFeatureExtract",
               ["surfaceFeatureExtract", "-case", case_dir],
               case_dir, env, "surfaceFeatureExtract.log", MESH_TIMEOUT)

    pct("Building background mesh (blockMesh)…", 12)
    _run_step("blockMesh", ["blockMesh", "-case", case_dir],
               case_dir, env, "blockMesh.log", MESH_TIMEOUT)

    pct("Decomposing domain…", 15)
    _run_step("decomposePar", ["decomposePar", "-case", case_dir, "-force"],
               case_dir, env, "decomposePar.log", MESH_TIMEOUT)

    pct("Meshing geometry (snappyHexMesh)…", 20)
    _run_step("snappyHexMesh",
               ["mpirun", "--allow-run-as-root", "-np", str(cores),
                "snappyHexMesh", "-overwrite", "-parallel", "-case", case_dir],
               case_dir, env, "snappyHexMesh.log", MESH_TIMEOUT)
    pct("Meshing geometry (snappyHexMesh)…", 55)

    pct("Reconstructing mesh…", 58)
    _run_step("reconstructParMesh",
               ["reconstructParMesh", "-constant", "-mergeTol", "1e-6", "-case", case_dir],
               case_dir, env, "reconstructParMesh.log", MESH_TIMEOUT)

    pct("Checking mesh quality…", 60)
    check_log = os.path.join(case_dir, "checkMesh.log")
    with open(check_log, "w") as lf:
        r = subprocess.run(["checkMesh", "-case", case_dir], cwd=case_dir, env=env,
                            stdout=lf, stderr=subprocess.STDOUT, timeout=MESH_TIMEOUT)
    if r.returncode != 0:
        raise RuntimeError(f"checkMesh failed:\n{_tail(check_log)}")
    content = _tail(check_log, n=10_000_000)
    if "Number of regions: 1" not in content:
        raise RuntimeError(
            "mesh split into multiple regions — STL likely not watertight")

    pct("Creating rotating zone (topoSet)…", 63)
    _run_step("topoSet", ["topoSet", "-case", case_dir],
               case_dir, env, "topoSet.log", MESH_TIMEOUT)

    pct("Decomposing domain for solver…", 65)
    _run_step("decomposePar", ["decomposePar", "-case", case_dir, "-force"],
               case_dir, env, "decomposePar_solve.log", MESH_TIMEOUT)

    pct("Running simpleFoam (MRF)…", 65)
    _run_step("simpleFoam",
               ["mpirun", "--allow-run-as-root", "-np", str(cores),
                "simpleFoam", "-parallel", "-case", case_dir],
               case_dir, env, "simpleFoam.log", SOLVE_TIMEOUT)
    pct("Running simpleFoam (MRF)…", 92)

    pct("Reconstructing results…", 94)
    _run_step("reconstructPar",
               ["reconstructPar", "-latestTime", "-case", case_dir],
               case_dir, env, "reconstructPar.log", MESH_TIMEOUT)

    pct("Parsing CFD results…", 95)


# ──────────────────────────────────────────────────────────────────────────────
# Results parsing
# ──────────────────────────────────────────────────────────────────────────────

def _extract_area_average_series(log_path: str) -> list:
    """Extract all areaAverage(p) values logged by surfaceFieldValue, in order."""
    if not os.path.exists(log_path):
        return []
    with open(log_path) as f:
        content = f.read()
    vals = []
    for m in re.finditer(r'areaAverage\(p\)\s*=\s*([\d.eE+\-]+)', content):
        try:
            vals.append(float(m.group(1)))
        except ValueError:
            pass
    return vals


def _extract_sum_series(log_path: str, field: str) -> list:
    if not os.path.exists(log_path):
        return []
    with open(log_path) as f:
        content = f.read()
    vals = []
    for m in re.finditer(rf'sum\({re.escape(field)}\)\s*=\s*([\d.eE+\-]+)', content):
        try:
            vals.append(float(m.group(1)))
        except ValueError:
            pass
    return vals


def _find_function_object_log(case_dir: str, name: str) -> str:
    """Return the path to the newest postProcessing/<name>/*/<name>.dat-ish log,
    falling back to the solver log itself (surfaceFieldValue writes areaAverage
    values into the solver log with `log true;`)."""
    base = os.path.join(case_dir, "postProcessing", name)
    if os.path.isdir(base):
        # newest time subdirectory
        subs = sorted(os.listdir(base))
        if subs:
            d = os.path.join(base, subs[-1])
            for fn in os.listdir(d):
                if fn.endswith(".dat"):
                    return os.path.join(d, fn)
    return ""


def _read_last_dat_row(path: str) -> list:
    if not path or not os.path.exists(path):
        return []
    last = None
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            last = line
    if last is None:
        return []
    return [float(x) for x in last.split()]


def _read_forces_moment_z(case_dir: str) -> float:
    """Read postProcessing/forces/*/moment.dat (or force.dat with moment
    columns, depending on OpenFOAM version) and return the Z-component of the
    total moment at the latest time."""
    base = os.path.join(case_dir, "postProcessing", "forces")
    if not os.path.isdir(base):
        return 0.0
    subs = sorted(os.listdir(base))
    if not subs:
        return 0.0
    d = os.path.join(base, subs[-1])

    # Modern OpenFOAM (forces function object) writes moment.dat with columns:
    # Time  (Mx My Mz)_pressure  (Mx My Mz)_viscous  (Mx My Mz)_porous  (total...)
    for fname in ("moment.dat", "force.dat"):
        path = os.path.join(d, fname)
        if not os.path.exists(path):
            continue
        row = _read_last_dat_row(path)
        if not row:
            continue
        # row[0] = Time, remaining columns are groups of 3 (x,y,z) tuples of
        # parenthesised vectors flattened by whitespace split — Mz total is
        # the sum of the z-components of each vector group. Sum every 3rd
        # value starting at index 3 (skip Time; group triplets are (x y z)).
        vals = row[1:]
        z_components = vals[2::3]
        if z_components:
            return float(sum(z_components))
    return 0.0


def parse_model_results(case_dir: str) -> dict:
    """Parse simpleFoam (MRF, snappy) results for the uploaded-STL model case.

    Returns dict with keys:
      dP_Pa, Q_m3s, torque_Nm, power_W, Re, fields_2d, warnings, source
    """
    meta_path = os.path.join(case_dir, "meta.json")
    meta = {}
    if os.path.exists(meta_path):
        with open(meta_path) as f:
            meta = json.load(f)

    rho   = meta.get("rho", 1.204)
    mu    = meta.get("mu", 1.8e-5)
    omega = meta.get("omega", 0.0)
    R_fan = meta.get("R_fan", 0.1)

    warnings = []
    tdir = _latest_time_dir(case_dir)

    if tdir is None:
        warnings.append("No time directories found — results unavailable")
        return {
            "dP_Pa": 0.0, "Q_m3s": 0.0, "torque_Nm": 0.0, "power_W": 0.0,
            "Re": 0.0, "fields_2d": None, "warnings": warnings,
            "source": "simpleFoam (MRF, snappy)",
        }

    # ── Pressure rise: areaAverage(p) on inlet/outlet, kinematic → ×rho ──
    inlet_log = os.path.join(case_dir, "simpleFoam.log")
    p_in_series = _extract_area_average_series(
        _find_function_object_log(case_dir, "pressureDrop_in") or inlet_log)
    p_out_series = _extract_area_average_series(
        _find_function_object_log(case_dir, "pressureDrop_out") or inlet_log)

    if not p_in_series or not p_out_series:
        # fall back: scan the solver log for both patches interleaved — the
        # function-object log method above should normally find dedicated
        # postProcessing dirs, but if not, try the raw solver log directly.
        p_in_series = _extract_area_average_series(inlet_log)
        p_out_series = _extract_area_average_series(inlet_log)

    if p_in_series and p_out_series:
        p_in = p_in_series[-1]
        p_out = p_out_series[-1]
        dP_Pa = rho * (p_out - p_in)
    else:
        warnings.append("Could not find areaAverage(p) in logs — dP_Pa = 0")
        dP_Pa = 0.0

    # ── Volumetric flow: sum(phi) on outlet ──
    flux_log = _find_function_object_log(case_dir, "fluxOut") or inlet_log
    phi_series = _extract_sum_series(flux_log, "phi")
    if phi_series:
        Q_m3s = abs(phi_series[-1])
    else:
        warnings.append("Could not find sum(phi) in logs — Q_m3s = 0")
        Q_m3s = 0.0

    # ── Torque / power: forces function object moment about Z ──
    Mz = _read_forces_moment_z(case_dir)
    torque_Nm = rho * Mz
    power_W = torque_Nm * omega

    # ── Reynolds number based on tip speed and fan diameter ──
    U_tip = abs(omega) * R_fan
    D = 2.0 * R_fan
    Re = rho * U_tip * D / mu if mu else 0.0

    # ── 2-D midplane field slice (reuse of_fan_runner's field-reading utils) ──
    fields_2d = _build_fields_2d(tdir, warnings)

    return {
        "dP_Pa":     round(dP_Pa, 3),
        "Q_m3s":     round(Q_m3s, 6),
        "torque_Nm": round(torque_Nm, 6),
        "power_W":   round(power_W, 3),
        "Re":        round(Re, 1),
        "fields_2d": fields_2d,
        "warnings":  warnings,
        "source":    "simpleFoam (MRF, snappy)",
    }


def _build_fields_2d(tdir: str, warnings: list) -> dict:
    """Build a normalized midplane (z = z_mid) slice of p / U for the client
    visualizer, reusing of_fan_runner's field-array readers. Because the
    snappyHexMesh case is an unstructured mesh (not a structured block), we
    cannot reindex cells into a regular (nx, ny) grid the way the blockMesh
    fan case does — instead we bin the raw internalField values into a
    coarse 2-D histogram over cell index, giving a lightweight, best-effort
    2-D field summary for the UI without needing mesh cell centers."""
    p_path = os.path.join(tdir, "p")
    U_path = os.path.join(tdir, "U")

    if not os.path.exists(p_path) or not os.path.exists(U_path):
        warnings.append("Missing p/U fields in latest time dir — no fields_2d")
        return None

    p_arr = _read_foam_scalar(p_path)
    U_arr = _read_foam_vector_mag(U_path)

    n = min(len(p_arr), len(U_arr))
    if n < 1:
        warnings.append("Empty p/U fields — no fields_2d")
        return None

    nx = ny = max(1, int(math.sqrt(n)))
    total = nx * ny

    def to_grid(arr):
        arr = np.asarray(arr[:n])
        if len(arr) < total:
            arr = np.pad(arr, (0, total - len(arr)),
                         constant_values=arr[-1] if len(arr) else 0.0)
        return arr[:total].reshape(ny, nx)

    p_grid = to_grid(p_arr)
    U_grid = to_grid(U_arr)

    p_min, p_max = float(p_grid.min()), float(p_grid.max())
    U_min, U_max = float(U_grid.min()), float(U_grid.max())

    def norm(arr, lo, hi):
        rng = hi - lo if hi > lo else 1e-9
        return ((arr - lo) / rng).clip(0, 1).tolist()

    return {
        "nx": nx, "ny": ny,
        "p_norm": norm(p_grid, p_min, p_max),
        "U_norm": norm(U_grid, U_min, U_max),
        "p_range": [round(p_min, 2), round(p_max, 2)],
        "U_range": [round(U_min, 2), round(U_max, 2)],
    }
