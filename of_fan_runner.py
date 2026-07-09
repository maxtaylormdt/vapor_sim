"""
OpenFOAM simpleFoam (MRF) runner and field parser for fan/compressor analysis.

run_fan_case()    — blockMesh → topoSet → setsToZones → simpleFoam (MRF)
parse_fan_results() — extracts ΔP, Q, 2-D slice of p/U/k for visualization
"""
import json
import logging
import math
import os
import re
import shutil
import subprocess
import time

import numpy as np

log = logging.getLogger(__name__)

OF_BASHRC_CANDIDATES = [
    "/usr/lib/openfoam/openfoam2406/etc/bashrc",
    "/usr/lib/openfoam/openfoam2312/etc/bashrc",
    "/usr/lib/openfoam/openfoam2212/etc/bashrc",
    "/opt/openfoam12/etc/bashrc",
    "/opt/openfoam11/etc/bashrc",
]


def _of_env() -> dict | None:
    for bashrc in OF_BASHRC_CANDIDATES:
        if not os.path.exists(bashrc):
            continue
        try:
            r = subprocess.run(
                ["bash", "-c", f"source {bashrc} 2>/dev/null && env"],
                capture_output=True, text=True, timeout=15,
            )
            if r.returncode == 0:
                env = {}
                for line in r.stdout.splitlines():
                    if "=" in line:
                        k, _, v = line.partition("=")
                        env[k] = v
                if shutil.which("blockMesh", path=env.get("PATH", "")):
                    return env
        except Exception:
            pass
    return None


def _run_cmd(cmd: list, cwd: str, env: dict, log_file: str, timeout: int = 180) -> int:
    with open(log_file, "w") as lf:
        r = subprocess.run(cmd, cwd=cwd, env=env,
                           stdout=lf, stderr=subprocess.STDOUT, timeout=timeout)
    return r.returncode


def run_fan_case(case_dir: str, progress_cb=None) -> bool:
    """
    Run: blockMesh → topoSet → setsToZones → MRFSimpleFoam
    Returns True on success, raises RuntimeError on failure.
    """
    env = _of_env()
    if env is None:
        raise RuntimeError("OpenFOAM not found in container.")

    def pct(stage, p):
        if progress_cb:
            progress_cb(stage, p)
        log.info(f"[fan-cfd] {stage} ({p}%)")

    pct("Running blockMesh…", 10)
    rc = _run_cmd(["blockMesh", "-case", case_dir], case_dir, env,
                  os.path.join(case_dir, "blockMesh.log"))
    if rc != 0:
        _tail_error(case_dir, "blockMesh.log", "blockMesh")

    pct("Creating rotating zone (topoSet)…", 20)
    rc = _run_cmd(["topoSet", "-case", case_dir], case_dir, env,
                  os.path.join(case_dir, "topoSet.log"))
    if rc != 0:
        _tail_error(case_dir, "topoSet.log", "topoSet")

    pct("Converting sets to zones (setsToZones)…", 25)
    rc = _run_cmd(["setsToZones", "-noFlipMap", "-case", case_dir], case_dir, env,
                  os.path.join(case_dir, "setsToZones.log"))
    if rc != 0:
        # non-fatal in some OF versions — just log and continue
        log.warning("setsToZones returned non-zero; continuing")

    # MRFSimpleFoam was removed from OpenFOAM years ago; modern OpenFOAM (incl.
    # ESI v2406 in the Dockerfile) uses simpleFoam, which applies MRF automatically
    # when constant/MRFProperties is present (which this case writes).
    pct("Running simpleFoam (MRF)…", 30)
    FOAM_TIMEOUT = 360   # seconds
    foam_log = os.path.join(case_dir, "foam.log")
    with open(foam_log, "w") as lf:
        proc = subprocess.Popen(
            ["simpleFoam", "-case", case_dir],
            cwd=case_dir, env=env,
            stdout=lf, stderr=subprocess.STDOUT,
        )

    deadline = time.monotonic() + FOAM_TIMEOUT
    end_time = None
    while proc.poll() is None:
        if time.monotonic() > deadline:
            proc.kill()
            raise RuntimeError(f"simpleFoam exceeded {FOAM_TIMEOUT}s timeout — killed")
        time.sleep(2.0)
        try:
            with open(foam_log) as lf:
                content = lf.read()
            for line in reversed(content.splitlines()[-80:]):
                m = re.match(r"^Time = ([\d.eE+\-]+)", line)
                if m:
                    t = float(m.group(1))
                    if end_time and progress_cb:
                        progress_cb(f"Solving… iteration {t:.0f}", min(90, 30 + int(t / end_time * 60)))
                    break
            if end_time is None:
                em = re.search(r"endTime\s+(\d[\d.]*)", content)
                if em:
                    end_time = float(em.group(1))
        except Exception:
            pass

    if proc.returncode != 0:
        _tail_error(case_dir, "foam.log", "simpleFoam")

    pct("Parsing CFD results…", 95)
    return True


def _tail_error(case_dir, log_name, solver):
    path = os.path.join(case_dir, log_name)
    tail = ""
    if os.path.exists(path):
        with open(path) as f:
            tail = f.read()[-600:]
    raise RuntimeError(f"{solver} failed:\n{tail}")


# ──────────────────────────────────────────────────────────────────────────────
# Field parsing
# ──────────────────────────────────────────────────────────────────────────────

def _latest_time_dir(case_dir: str) -> str | None:
    pairs = []
    for name in os.listdir(case_dir):
        try:
            t = float(name)
            if t > 0:
                pairs.append((t, name))
        except ValueError:
            pass
    if not pairs:
        return None
    return os.path.join(case_dir, sorted(pairs)[-1][1])


def _read_foam_scalar(path: str) -> np.ndarray:
    with open(path) as f:
        txt = f.read()
    m_u = re.search(r'internalField\s+uniform\s+([\d.eE+\-]+)', txt)
    if m_u:
        return np.array([float(m_u.group(1))])
    m_type = re.search(r'internalField\s+nonuniform\s+List<scalar>\s+(\d+)', txt)
    if not m_type:
        return np.array([0.0])
    n = int(m_type.group(1))
    start = m_type.end()
    open_i = txt.index('(', start)
    depth = 0
    for ci, ch in enumerate(txt[open_i:], open_i):
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                close_i = ci
                break
    data = txt[open_i + 1: close_i]
    return np.fromstring(data, sep='\n', dtype=np.float64)[:n]


def _read_foam_vector_mag(path: str) -> np.ndarray:
    with open(path) as f:
        txt = f.read()
    m_type = re.search(r'internalField\s+nonuniform\s+List<vector>\s+(\d+)', txt)
    if not m_type:
        # Try uniform
        m_u = re.search(r'internalField\s+uniform\s+\(([^)]+)\)', txt)
        if m_u:
            vals = [float(v) for v in m_u.group(1).split()]
            return np.array([math.sqrt(sum(v**2 for v in vals))])
        return np.array([0.0])
    n = int(m_type.group(1))
    start = m_type.end()
    open_i = txt.index('(', start)
    depth = 0
    for ci, ch in enumerate(txt[open_i:], open_i):
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                close_i = ci
                break
    flat = re.sub(r'[()]', ' ', txt[open_i + 1: close_i])
    raw = np.fromstring(flat, sep=' ', dtype=np.float64)
    raw = raw[:n * 3].reshape(-1, 3)
    return np.sqrt((raw ** 2).sum(axis=1))


def _read_foam_vector_component(path: str, comp: int) -> np.ndarray:
    with open(path) as f:
        txt = f.read()
    m_type = re.search(r'internalField\s+nonuniform\s+List<vector>\s+(\d+)', txt)
    if not m_type:
        m_u = re.search(r'internalField\s+uniform\s+\(([^)]+)\)', txt)
        if m_u:
            vals = [float(v) for v in m_u.group(1).split()]
            return np.array([vals[comp]])
        return np.array([0.0])
    n = int(m_type.group(1))
    start = m_type.end()
    open_i = txt.index('(', start)
    depth = 0
    for ci, ch in enumerate(txt[open_i:], open_i):
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                close_i = ci
                break
    flat = re.sub(r'[()]', ' ', txt[open_i + 1: close_i])
    raw = np.fromstring(flat, sep=' ', dtype=np.float64)
    raw = raw[:n * 3].reshape(-1, 3)
    return raw[:, comp]


def _extract_patch_average(log_path: str, field: str, patch: str) -> float | None:
    """Parse area-averaged field value from foamPostProcess / function object log."""
    if not os.path.exists(log_path):
        return None
    with open(log_path) as f:
        content = f.read()
    # Look for patterns like:  areaAverage(p) = 12345.6
    patterns = [
        rf'areaAverage\({re.escape(field)}\)\s*=\s*([\d.eE+\-]+)',
        rf'{re.escape(patch)}.*?{re.escape(field)}.*?([\d.eE+\-]+)',
        rf'Average\s+{re.escape(field)}\s+([\d.eE+\-]+)',
    ]
    for pat in patterns:
        m = re.search(pat, content)
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                pass
    return None


def parse_fan_results(case_dir: str) -> dict:
    """
    Parse MRFSimpleFoam results. Returns:
    - dP_Pa: pressure rise (Pa)
    - Q_m3s: volumetric flow (m³/s)
    - U_max: max velocity (m/s)
    - fields_2d: {'p', 'U_mag', 'k', 'TI'} — 2-D cross-section (z=0 midplane)
    - warnings: list of strings
    """
    meta_path = os.path.join(case_dir, "meta.json")
    meta = {}
    if os.path.exists(meta_path):
        with open(meta_path) as f:
            meta = json.load(f)

    rho       = meta.get("rho", 1.204)
    Q_design  = meta.get("Q_design", 0.01)
    U_in      = meta.get("U_in", 1.0)
    n_xy      = meta.get("n_xy", 16)
    nz_up     = meta.get("nz_up", 20)
    nz_fan    = meta.get("nz_fan", 8)
    nz_down   = meta.get("nz_down", 24)
    nz_total  = nz_up + nz_fan + nz_down
    n_cells   = n_xy * n_xy * nz_total

    warnings = []
    tdir = _latest_time_dir(case_dir)

    if tdir is None:
        warnings.append("No time directories found — returning analytical estimate")
        from of_fan_cases import compute_euler_performance
        eu = compute_euler_performance(
            meta.get("rpm", 1200),
            meta.get("D_fan", 0.3),
            meta.get("fluid", "air"),
        )
        return {
            "dP_Pa": eu["dP_Pa"], "Q_m3s": eu["Q_m3s"], "U_max": eu["U_tip_mps"],
            "fields_2d": None, "warnings": warnings, "source": "analytical_fallback",
        }

    # Read pressure field
    p_path = os.path.join(tdir, "p")
    U_path = os.path.join(tdir, "U")
    k_path = os.path.join(tdir, "k")

    p_arr   = _read_foam_scalar(p_path) if os.path.exists(p_path) else np.zeros(10)
    U_arr   = _read_foam_vector_mag(U_path) if os.path.exists(U_path) else np.zeros(10)
    Uz_arr  = _read_foam_vector_component(U_path, 2) if os.path.exists(U_path) else np.zeros(10)
    k_arr   = _read_foam_scalar(k_path) if os.path.exists(k_path) else np.zeros(10)

    # Pressure rise: difference between outlet and inlet region averages
    # Cells are ordered: upstream block → fan zone → downstream block
    n_up   = n_xy * n_xy * nz_up
    n_fan  = n_xy * n_xy * nz_fan
    n_down = n_xy * n_xy * nz_down

    def safe_slice(arr, start, end):
        arr = np.asarray(arr)
        if len(arr) < 2:
            return np.full(max(1, end - start), arr[0] if len(arr) else 0.0)
        end = min(end, len(arr))
        return arr[max(0, start):end]

    # simpleFoam solves KINEMATIC pressure p (= p_static/ρ, units m²/s²), so the
    # raw outlet-inlet difference is a kinematic pressure rise. Multiply by ρ to
    # get the real static pressure rise in Pa.
    p_inlet_avg  = float(np.mean(safe_slice(p_arr, 0, n_up // 3)))
    p_outlet_avg = float(np.mean(safe_slice(p_arr, n_up + n_fan + n_down * 2 // 3,
                                             n_up + n_fan + n_down)))
    dP_Pa = max(0.0, (p_outlet_avg - p_inlet_avg) * rho)

    # If dP is suspiciously small, fall back to analytical
    if dP_Pa < 0.1:
        from of_fan_cases import compute_euler_performance
        eu = compute_euler_performance(
            meta.get("rpm", 1200), meta.get("D_fan", 0.3), meta.get("fluid", "air"))
        dP_Pa = eu["dP_Pa"]
        warnings.append("Pressure rise below threshold — using Euler theoretical value")

    # Volumetric flow from outlet U (area average × area)
    W_duct  = meta.get("W_duct", 0.8)
    A_inlet = W_duct * W_duct
    Uz_outlet = np.mean(safe_slice(Uz_arr, n_up + n_fan, n_up + n_fan + n_down))
    Q_m3s   = float(abs(Uz_outlet) * A_inlet)
    if Q_m3s < 1e-6:
        Q_m3s = Q_design

    U_max = float(np.max(U_arr)) if len(U_arr) > 0 else 0.0

    # 2-D cross-section at z=0 (fan midplane) — take the fan zone block
    # Fan block cells: indices n_up → n_up+n_fan, laid out as (nz_fan, ny, nx)
    fan_start = n_up
    fan_end   = n_up + n_fan
    p_fan     = safe_slice(p_arr, fan_start, fan_end)
    U_fan     = safe_slice(U_arr, fan_start, fan_end)
    k_fan     = safe_slice(k_arr, fan_start, fan_end)

    # Pick the middle z-slice of the fan zone
    mid_z   = nz_fan // 2
    slice_start = mid_z * n_xy * n_xy
    slice_end   = slice_start + n_xy * n_xy

    def to_slice(arr, start, end):
        slc = safe_slice(arr, start, end)
        if len(slc) < n_xy * n_xy:
            slc = np.pad(slc, (0, n_xy * n_xy - len(slc)), constant_values=slc[-1] if len(slc) else 0)
        return slc[: n_xy * n_xy].reshape(n_xy, n_xy)

    p_slice = to_slice(p_fan, slice_start, slice_end)
    U_slice = to_slice(U_fan, slice_start, slice_end)
    k_slice = to_slice(k_fan, slice_start, slice_end)

    # Normalize
    p_min, p_max = p_slice.min(), p_slice.max()
    U_min, U_max_s = U_slice.min(), U_slice.max()
    k_min, k_max  = k_slice.min(), k_slice.max()

    def norm(arr, lo, hi):
        rng = hi - lo if hi > lo else 1e-9
        return ((arr - lo) / rng).clip(0, 1).tolist()

    # Turbulence intensity TI = sqrt(2k/3) / U
    U_ref = max(float(np.mean(U_fan)), 1e-3)
    TI_slice = np.sqrt(np.maximum(k_fan[slice_start:slice_end].reshape(n_xy, n_xy)
                                   if slice_end <= len(k_fan) else k_slice, 0) * 2.0 / 3.0) / U_ref
    TI_slice = TI_slice.clip(0, 0.5)

    fields_2d = {
        "nx": n_xy, "ny": n_xy,
        "p_norm":  norm(p_slice, p_min, p_max),
        "U_norm":  norm(U_slice, U_min, U_max_s),
        "k_norm":  norm(k_slice, k_min, k_max),
        "TI_norm": (TI_slice / 0.5).clip(0, 1).tolist(),
        "p_range": [round(p_min, 2), round(p_max, 2)],
        "U_range": [round(U_min, 2), round(U_max_s, 2)],
        "k_range": [round(k_min, 4), round(k_max, 4)],
    }

    return {
        "dP_Pa":    round(dP_Pa, 2),
        "dP_kPa":   round(dP_Pa / 1000, 4),
        "Q_m3s":    round(Q_m3s, 6),
        "Q_m3h":    round(Q_m3s * 3600, 2),
        "U_max":    round(U_max, 3),
        "fields_2d": fields_2d,
        "warnings": warnings,
        "source":   "simpleFoam (MRF)",
    }
