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
import os
import re
import subprocess
import time

import numpy as np

from of_fan_runner import (
    _of_env,
    _latest_time_dir,
    _read_foam_scalar,
    _read_foam_vector_mag,
    _read_foam_vector_component,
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


def _read_end_time(case_dir: str, default: float = 500.0) -> float:
    """Read endTime from system/controlDict so solver progress can be scaled."""
    try:
        txt = open(os.path.join(case_dir, "system", "controlDict")).read()
        m = re.search(r"^\s*endTime\s+([\d.eE+\-]+)\s*;", txt, re.M)
        if m:
            return float(m.group(1))
    except Exception:
        pass
    return default


def _run_solver_streaming(step_name: str, cmd: list, case_dir: str, env: dict,
                          log_name: str, timeout: int, progress_cb,
                          p_lo: int, p_hi: int) -> None:
    """Run a solver, streaming live progress from its 'Time = N' log lines so the
    progress bar advances during the (long) solve instead of freezing. Scales the
    latest iteration against endTime into [p_lo, p_hi]. Same failure/timeout
    semantics as _run_step."""
    log_path = os.path.join(case_dir, log_name)
    end_time = _read_end_time(case_dir)
    with open(log_path, "w") as lf:
        proc = subprocess.Popen(cmd, cwd=case_dir, env=env,
                                stdout=lf, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + timeout
    while proc.poll() is None:
        if time.monotonic() > deadline:
            proc.kill()
            raise RuntimeError(
                f"{step_name} failed:\ntimed out after {timeout}s\n{_tail(log_path)}")
        time.sleep(3.0)
        if progress_cb:
            try:
                content = _tail(log_path, n=20000)
                for line in reversed(content.splitlines()):
                    mt = re.match(r"^Time = ([\d.eE+\-]+)", line)
                    if mt:
                        t = float(mt.group(1))
                        frac = min(1.0, t / end_time) if end_time > 0 else 0.0
                        progress_cb(
                            f"Solving (simpleFoam MRF) — iteration {int(t)}/{int(end_time)}…",
                            p_lo + int((p_hi - p_lo) * frac))
                        break
            except Exception:
                pass
    if proc.returncode != 0:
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

    pct("Solving (simpleFoam MRF)…", 65)
    _run_solver_streaming("simpleFoam",
               ["mpirun", "--allow-run-as-root", "-np", str(cores),
                "simpleFoam", "-parallel", "-case", case_dir],
               case_dir, env, "simpleFoam.log", SOLVE_TIMEOUT,
               progress_cb, 65, 92)
    pct("Solve complete…", 92)

    pct("Reconstructing results…", 94)
    _run_step("reconstructPar",
               ["reconstructPar", "-latestTime", "-case", case_dir],
               case_dir, env, "reconstructPar.log", MESH_TIMEOUT)

    pct("Writing cell centres…", 94)
    # Best-effort: needed for a real spatial fields_2d midplane slice. If it
    # fails, parse_model_results() falls back to fields_2d=None with a
    # warning rather than fabricating a scrambled grid.
    try:
        _run_step("writeCellCentres",
                   ["postProcess", "-func", "writeCellCentres", "-latestTime",
                    "-case", case_dir],
                   case_dir, env, "writeCellCentres.log", MESH_TIMEOUT)
    except RuntimeError as e:
        log.warning(f"[model-cfd] writeCellCentres failed (non-fatal): {e}")

    pct("Parsing CFD results…", 95)


# ──────────────────────────────────────────────────────────────────────────────
# Results parsing
# ──────────────────────────────────────────────────────────────────────────────

def _extract_area_average_series(log_path: str) -> list:
    """CORRECTED fallback: extract areaAverage(<region>) of p values from the
    raw solver log, in order.

    Confirmed real OpenFOAM 2406 solver-log line format (captured in
    container, see task-7-report.md "Final-review fix wave" section):

        areaAverage(inlet) of p = 1.9506436
        areaAverage(outlet) of p = 0

    i.e. `areaAverage(<region>) of <field> = <value>` — NOT
    `areaAverage(p) = <value>` (the previous, wrong pattern), which never
    matched and silently produced dP_Pa = 0 on every real run.

    This function is only used as a fallback when the dedicated
    postProcessing/<name>/*/surfaceFieldValue.dat file (the primary source,
    see _read_last_dat_row / parse_model_results) is unavailable.
    """
    if not os.path.exists(log_path):
        return []
    with open(log_path) as f:
        content = f.read()
    vals = []
    for m in re.finditer(r'areaAverage\([^)]+\)\s+of\s+p\s*=\s*([\d.eE+\-]+)', content):
        try:
            vals.append(float(m.group(1)))
        except ValueError:
            pass
    return vals


def _extract_sum_series(log_path: str, field: str) -> list:
    """CORRECTED fallback: extract sum(<region>) of <field> values from the
    raw solver log, in order.

    Confirmed real OpenFOAM 2406 solver-log line format:

        sum(outlet) of phi = 0.14768065

    i.e. `sum(<region>) of <field> = <value>` — NOT `sum(phi) = <value>`
    (the previous, wrong pattern).
    """
    if not os.path.exists(log_path):
        return []
    with open(log_path) as f:
        content = f.read()
    vals = []
    for m in re.finditer(
            rf'sum\([^)]+\)\s+of\s+{re.escape(field)}\s*=\s*([\d.eE+\-]+)', content):
        try:
            vals.append(float(m.group(1)))
        except ValueError:
            pass
    return vals


def _read_dat_value_series(path: str) -> list:
    """Parse ALL data rows of a surfaceFieldValue.dat file (the PRIMARY
    source for areaAverage(p)/sum(phi)) into a list of the single value
    column (the column after Time).

    Confirmed real OpenFOAM 2406 `surfaceFieldValue.dat` format (captured in
    container, see task-7-report.md "Final-review fix wave" section):

        # Region type : patch inlet
        # Faces         : 1444
        # Area          : 1.02400000e-01
        # Scale factor  : 1.00000000e+00
        # Time          	areaAverage(p)
        1               	1.95064357e+00
        2               	2.28618077e+00
        ...

    i.e. two whitespace/tab-separated columns per row: Time, then the single
    scalar value (areaAverage(p) or sum(phi)) — no parentheses, no vector
    groups. Reuses _read_last_dat_row's tokenizing approach but returns every
    row's value (index 1, since index 0 is Time) rather than just the last.
    """
    if not path or not os.path.exists(path):
        return []
    vals = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            tokens = re.findall(r'[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?', line)
            if len(tokens) >= 2:
                try:
                    vals.append(float(tokens[1]))
                except ValueError:
                    pass
    return vals


def _find_function_object_log(case_dir: str, name: str) -> str:
    """Return the path to the newest postProcessing/<name>/*/surfaceFieldValue.dat,
    falling back to "" (caller falls back to the solver log itself, which
    also carries these values inline via `log true;`)."""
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
    """Parse the last data row of an OpenFOAM function-object .dat file into
    a flat list of floats.

    OpenFOAM 2406's `forces` function object writes moment.dat / force.dat
    rows as plain whitespace-separated scalars (NOT parenthesised vector
    groups), e.g.:

        # Time    total_x total_y total_z  pressure_x pressure_y pressure_z  viscous_x viscous_y viscous_z
        100       -1.76e-06 -2.77e-06 -7.36e-05  ...

    Some OpenFOAM configurations/versions DO wrap vector components in
    parentheses, e.g. `100  (0 0 1.234) (0 0 1.1)`. Strip any parentheses
    before splitting so both forms parse safely — this also makes the
    parser robust to malformed/partial tokens instead of raising
    ValueError on a str.split() token like "(0" or "1.234)".
    """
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
    cleaned = last.replace("(", " ").replace(")", " ")
    tokens = re.findall(r'[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?', cleaned)
    return [float(x) for x in tokens]


def _read_forces_moment_z(case_dir: str) -> float:
    """Read postProcessing/forces/*/moment.dat (or force.dat with moment
    columns, depending on OpenFOAM version) and return the Z-component of the
    total moment at the latest time.

    Confirmed real OpenFOAM 2406 moment.dat column layout (see
    task-7-report.md "Fix pass" section for the captured sample):

        # Time  total_x total_y total_z  pressure_x pressure_y pressure_z  viscous_x viscous_y viscous_z

    i.e. after Time, the FIRST group of 3 values is the TOTAL moment
    (Mx, My, Mz) — so Mz is simply row[3] (index 2 of the post-Time
    values), not a sum over every 3rd column.
    """
    base = os.path.join(case_dir, "postProcessing", "forces")
    if not os.path.isdir(base):
        return 0.0
    subs = sorted(os.listdir(base))
    if not subs:
        return 0.0
    d = os.path.join(base, subs[-1])

    for fname in ("moment.dat", "force.dat"):
        path = os.path.join(d, fname)
        if not os.path.exists(path):
            continue
        row = _read_last_dat_row(path)
        if not row:
            continue
        # row[0] = Time, row[1:4] = total (x, y, z) — Mz total is row[3].
        vals = row[1:]
        if len(vals) >= 3:
            return float(vals[2])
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
    z_mid = meta.get("z_mid", 0.0)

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
    # PRIMARY source: postProcessing/<name>/<time>/surfaceFieldValue.dat
    # (confirmed real OF 2406 columnar format — Time <tab> value, see
    # _read_dat_value_series docstring). SECONDARY/fallback: the raw solver
    # log, using the CORRECTED pattern `areaAverage(<region>) of p = value`
    # (the old `areaAverage(p) = value` pattern never matched real output).
    solver_log = os.path.join(case_dir, "simpleFoam.log")

    p_in_dat = _find_function_object_log(case_dir, "pressureDrop_in")
    p_out_dat = _find_function_object_log(case_dir, "pressureDrop_out")
    p_in_series = _read_dat_value_series(p_in_dat)
    p_out_series = _read_dat_value_series(p_out_dat)

    if not p_in_series or not p_out_series:
        # fall back: scan the raw solver log with the corrected pattern.
        p_in_series = _extract_area_average_series(solver_log)
        p_out_series = _extract_area_average_series(solver_log)

    if p_in_series and p_out_series:
        p_in = p_in_series[-1]
        p_out = p_out_series[-1]
        dP_Pa = rho * (p_out - p_in)
    else:
        warnings.append("Could not find areaAverage(p) in logs — dP_Pa = 0")
        dP_Pa = 0.0

    # ── Volumetric flow: sum(phi) on outlet ──
    flux_dat = _find_function_object_log(case_dir, "fluxOut")
    phi_series = _read_dat_value_series(flux_dat)
    if not phi_series:
        phi_series = _extract_sum_series(solver_log, "phi")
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
    fields_2d = _build_fields_2d(tdir, z_mid, R_fan, warnings)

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


def _build_fields_2d(tdir: str, z_mid: float, R_fan: float, warnings: list,
                      nx: int = 48, ny: int = 48) -> dict:
    """Build a genuine z ≈ z_mid midplane slice of p / U for the client
    visualizer.

    The snappyHexMesh case is an unstructured mesh — cell ordering in the
    internalField list has NO relation to physical space, so directly
    reshaping a flat cell array into a (nx, ny) grid (the old behaviour)
    produced a scrambled, meaningless image. Instead we need the actual
    mesh cell centres (written by `postProcess -func writeCellCentres`,
    which run_model_case() invokes after reconstructPar and stores as the
    volVectorField `C` in the latest time directory), select the subset of
    cells whose z-centre falls within a thin band around meta["z_mid"], and
    rasterize their (x, y) positions + field values into a regular grid via
    a simple binned scatter (nearest-cell-per-bin, last-write-wins).

    If cell centres are unavailable for any reason (e.g. writeCellCentres
    was skipped/failed) we return None and append a warning — we do NOT
    fall back to a scrambled non-spatial grid.
    """
    p_path = os.path.join(tdir, "p")
    U_path = os.path.join(tdir, "U")
    C_path = os.path.join(tdir, "C")

    if not os.path.exists(p_path) or not os.path.exists(U_path):
        warnings.append("Missing p/U fields in latest time dir — no fields_2d")
        return None

    if not os.path.exists(C_path):
        warnings.append("fields_2d unavailable")
        return None

    Cx = _read_foam_vector_component(C_path, 0)
    Cy = _read_foam_vector_component(C_path, 1)
    Cz = _read_foam_vector_component(C_path, 2)
    p_arr = _read_foam_scalar(p_path)
    U_arr = _read_foam_vector_mag(U_path)

    n = min(len(Cx), len(Cy), len(Cz), len(p_arr), len(U_arr))
    if n < 1:
        warnings.append("fields_2d unavailable")
        return None

    Cx, Cy, Cz = Cx[:n], Cy[:n], Cz[:n]
    p_arr, U_arr = p_arr[:n], U_arr[:n]

    # Thin band around the midplane — half-width scaled to the fan radius
    # (falls back to a small absolute value if R_fan is degenerate).
    band = max(0.05 * R_fan, 1e-4)
    mask = np.abs(Cz - z_mid) <= band
    if not np.any(mask):
        # widen the band once if nothing fell inside (e.g. sparse mesh)
        band *= 4
        mask = np.abs(Cz - z_mid) <= band
    if not np.any(mask):
        warnings.append("fields_2d unavailable")
        return None

    x = Cx[mask]
    y = Cy[mask]
    p_vals = p_arr[mask]
    U_vals = U_arr[mask]

    x_min, x_max = float(x.min()), float(x.max())
    y_min, y_max = float(y.min()), float(y.max())
    x_rng = x_max - x_min if x_max > x_min else 1e-9
    y_rng = y_max - y_min if y_max > y_min else 1e-9

    ix = np.clip(((x - x_min) / x_rng * (nx - 1)).astype(int), 0, nx - 1)
    iy = np.clip(((y - y_min) / y_rng * (ny - 1)).astype(int), 0, ny - 1)

    p_grid = np.full((ny, nx), np.nan)
    U_grid = np.full((ny, nx), np.nan)
    p_grid[iy, ix] = p_vals
    U_grid[iy, ix] = U_vals

    # fill any un-hit bins with the slice mean so the grid has no gaps
    p_fill = float(np.nanmean(p_vals)) if p_vals.size else 0.0
    U_fill = float(np.nanmean(U_vals)) if U_vals.size else 0.0
    p_grid = np.nan_to_num(p_grid, nan=p_fill)
    U_grid = np.nan_to_num(U_grid, nan=U_fill)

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
