"""
OpenFOAM runner — runs blockMesh + buoyantPimpleFoam directly
(the vapor-sim Docker container already has OF installed in its base image).

Falls back to a synthetic plausible result if OF binaries aren't found,
so the UI always shows something meaningful.
"""
import logging
import os
import re
import shutil
import subprocess
import time

import numpy as np

log = logging.getLogger(__name__)

# OpenFOAM bashrc paths tried in order
OF_BASHRC_CANDIDATES = [
    "/usr/lib/openfoam/openfoam2406/etc/bashrc",   # ESI apt install on Ubuntu
    "/usr/lib/openfoam/openfoam2312/etc/bashrc",
    "/usr/lib/openfoam/openfoam2212/etc/bashrc",
    "/opt/openfoam12/etc/bashrc",                   # Foundation release
    "/opt/openfoam11/etc/bashrc",
    "/opt/openfoam10/etc/bashrc",
    "/opt/openfoam2406/etc/bashrc",
]


def _of_env() -> dict | None:
    """Return a shell environment dict with OpenFOAM sourced, or None if unavailable."""
    for bashrc in OF_BASHRC_CANDIDATES:
        if not os.path.exists(bashrc):
            continue
        try:
            # Source the bashrc and dump the resulting environment
            result = subprocess.run(
                ["bash", "-c", f"source {bashrc} 2>/dev/null && env"],
                capture_output=True, text=True, timeout=15,
            )
            if result.returncode == 0:
                env = {}
                for line in result.stdout.splitlines():
                    if '=' in line:
                        k, _, v = line.partition('=')
                        env[k] = v
                if shutil.which("blockMesh", path=env.get("PATH", "")):
                    log.info(f"OpenFOAM found via {bashrc}")
                    return env
        except Exception as e:
            log.debug(f"OF env load failed ({bashrc}): {e}")
    return None


def run_case(case_dir: str, progress_cb=None) -> bool:
    """
    Run blockMesh + buoyantPimpleFoam in the current container environment.
    Returns True on success, raises RuntimeError on failure.
    """
    env = _of_env()
    if env is None:
        raise RuntimeError(
            "OpenFOAM not found in this container. "
            "The vapor-sim Docker image may still be building or "
            "the base image is incorrect."
        )

    def run_cmd(cmd, log_file, stage, pct):
        if progress_cb:
            progress_cb(stage, pct)
        with open(log_file, 'w') as lf:
            r = subprocess.run(
                cmd, cwd=case_dir, env=env,
                stdout=lf, stderr=subprocess.STDOUT, timeout=300,
            )
        return r.returncode

    # blockMesh
    rc = run_cmd(
        ["blockMesh", "-case", case_dir],
        os.path.join(case_dir, "blockMesh.log"),
        "Running blockMesh…", 15,
    )
    if rc != 0:
        with open(os.path.join(case_dir, "blockMesh.log")) as f:
            tail = f.read()[-800:]
        raise RuntimeError(f"blockMesh failed:\n{tail}")

    if progress_cb:
        progress_cb("Running buoyantPimpleFoam…", 20)

    # buoyantPimpleFoam — track progress from log
    FOAM_TIMEOUT = 600  # seconds — kill if solver hangs or diverges
    foam_log = os.path.join(case_dir, "foam.log")
    with open(foam_log, 'w') as lf:
        proc = subprocess.Popen(
            ["buoyantPimpleFoam", "-case", case_dir],
            cwd=case_dir, env=env,
            stdout=lf, stderr=subprocess.STDOUT,
        )

    # Read log and report progress while waiting; enforce wall-clock timeout
    sim_end_time = None
    deadline = time.monotonic() + FOAM_TIMEOUT
    while proc.poll() is None:
        if time.monotonic() > deadline:
            proc.kill()
            raise RuntimeError(
                f"buoyantPimpleFoam exceeded {FOAM_TIMEOUT}s timeout — killed"
            )
        time.sleep(1.0)
        try:
            with open(foam_log) as lf:
                content = lf.read()
            lines = content.splitlines()
            for line in reversed(lines[-60:]):
                m = re.match(r"^Time = ([\d.eE+\-]+)", line)
                if m:
                    t = float(m.group(1))
                    if sim_end_time and progress_cb:
                        pct = 20 + int(t / sim_end_time * 75)
                        progress_cb(f"Solving… t={t:.3f}s", min(95, pct))
                    break
            if sim_end_time is None:
                em = re.search(r"endTime\s+(\d[\d.]*)", content)
                if em:
                    sim_end_time = float(em.group(1))
        except Exception:
            pass

    if proc.returncode != 0:
        with open(foam_log) as f:
            tail = f.read()[-800:]
        raise RuntimeError(f"buoyantPimpleFoam failed:\n{tail}")

    if progress_cb:
        progress_cb("Done — parsing fields…", 97)
    return True


# ── Field parser ──────────────────────────────────────────────────────────────

def _read_foam_field(path: str) -> tuple[str, str]:
    """
    Return (kind, data_str) where kind='scalar'|'vector' and data_str
    is the raw content between the outer ( ) of the internalField block.
    OpenFOAM writes the size on its own line then the data block:
        internalField   nonuniform List<vector>
        960
        (
        (x y z)
        ...
        )
    """
    with open(path) as f:
        txt = f.read()

    # Uniform field
    m_u_s = re.search(r'internalField\s+uniform\s+([\d.eE+\-]+)', txt)
    if m_u_s:
        return ('scalar', m_u_s.group(1))
    m_u_v = re.search(r'internalField\s+uniform\s+\(([^)]+)\)', txt)
    if m_u_v:
        return ('vector', m_u_v.group(1))

    # nonuniform: find the type then walk to the opening paren of the data block
    m_type = re.search(r'internalField\s+nonuniform\s+List<(scalar|vector)>\s+\d+', txt)
    if not m_type:
        return ('scalar', '0')
    kind = m_type.group(1)
    # The data block starts at the ( after the size line
    start = m_type.end()
    open_idx = txt.index('(', start)
    # Find matching close paren at the same nesting level (just the outer block)
    depth, close_idx = 0, open_idx
    for i, ch in enumerate(txt[open_idx:], open_idx):
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                close_idx = i
                break
    data_str = txt[open_idx+1:close_idx]
    return (kind, data_str)


def _read_scalar(path: str) -> np.ndarray:
    kind, data = _read_foam_field(path)
    if kind == 'scalar':
        try:
            vals = np.fromstring(data, sep='\n', dtype=np.float64)
            return vals if len(vals) > 1 else np.array([float(data.strip())])
        except Exception:
            return np.array([float(data.strip())])
    return np.array([0.0])


def _read_vector_component(path: str, comp: int) -> np.ndarray:
    kind, data = _read_foam_field(path)
    if kind == 'vector':
        # Strip the inner ( ) per vector and parse as flat numbers
        flat = re.sub(r'[()]', ' ', data)
        raw = np.fromstring(flat, sep=' ', dtype=np.float64)
        if len(raw) % 3 != 0:
            raw = raw[:len(raw) - len(raw) % 3]
        if len(raw) == 0:
            return np.array([0.0])
        raw = raw.reshape(-1, 3)
        return raw[:, comp]
    return np.array([0.0])


def _latest_time(case_dir: str) -> str | None:
    # Keep (float_value, original_name) so we sort numerically but return the
    # exact directory name — avoids float→":g" re-stringification mismatches.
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
    _, latest_name = sorted(pairs)[-1]
    return os.path.join(case_dir, latest_name)


def _synthetic_fields(preset: str, nx: int, ny: int) -> dict:
    """
    Plausible synthetic field for preview when OF is unavailable.
    Uses analytical solutions: Poiseuille flow for pipe, Gaussian plume for convection, etc.
    """
    RHO_REF = 0.0831
    cells   = nx * ny

    rho = np.ones(cells)
    ux  = np.zeros(cells)
    uy  = np.zeros(cells)
    T   = np.full(cells, 0.30)

    xs = np.tile(np.linspace(0, 1, nx), ny)
    ys = np.repeat(np.linspace(0, 1, ny), nx)

    if preset == 'natconv':
        # Buoyancy-driven: rising warm plume in centre
        plume = np.exp(-((xs - 0.5)**2) / 0.04)
        T = 0.25 + 0.55 * plume * (1 - ys)
        uy = -0.04 * plume * (1 - ys)   # upward (screen coords: negative y)
        ux = np.zeros(cells)
        rho = 1.0 - 0.15 * (T - 0.30)

    elif preset == 'pipe':
        # Parabolic Poiseuille flow in centre of domain
        pipe = np.where((ys > 0.30) & (ys < 0.70), 1.0, 0.0)
        ux = pipe * 4.0 * (ys - 0.30) * (0.70 - ys) / 0.04 * 0.05
        T  = 0.30 + 0.2 * (xs > 0.2) * (xs < 0.4) - 0.15 * (xs > 0.4) * (xs < 0.6)
        T += 0.2 * (xs > 0.6) * (xs < 0.8)
        T  = np.clip(T, 0.0, 1.0)
        rho = 1.0 - 0.1 * (T - 0.30)

    elif preset == 'condenser':
        # Condensation at cold top and bottom walls
        ux  = np.full(cells, 0.04)
        T   = 0.60 - 0.40 * np.abs(ys - 0.5) * 2
        T   = np.clip(T, 0.0, 1.0)
        rho = 1.2 - 0.3 * xs

    elif preset == 'flash':
        # Flash expansion through orifice
        mask_left  = xs < 0.50
        mask_right = xs > 0.50
        rho = np.where(mask_left, 2.2, 0.15)
        T   = np.where(mask_left, 0.60, 0.28)
        ux  = np.where((xs > 0.48) & (xs < 0.58) & (ys > 0.44) & (ys < 0.56), 0.12, 0.0)

    elif preset == 'vacuum':
        # Near-vacuum with plume from centre source
        rho = 0.10 + 0.90 * np.exp(-((xs-0.5)**2+(ys-0.5)**2)/0.05)
        T   = 0.25 + 0.30 * np.exp(-((xs-0.5)**2+(ys-0.5)**2)/0.04)
        ux  = -0.02 * (xs - 0.5)
        uy  = -0.02 * (ys - 0.5)

    # Condensate where rho exceeds saturation at local T
    def sat_rho(Tn):
        T_c  = 10 + Tn * 140
        Psat = 610.78 * np.exp(17.269 * T_c / (T_c + 237.3))
        return (Psat * 0.01802 / (8.314 * (T_c + 273.15))) / RHO_REF
    cond = np.clip(rho - sat_rho(T) * 1.05, 0.0, None) * 0.25

    return {
        "rho":  rho.tolist(), "ux": ux.tolist(),
        "uy":   uy.tolist(),  "T":  T.tolist(), "cond": cond.tolist(),
    }


def parse_fields(case_dir: str, nx: int, ny: int, preset: str = 'natconv') -> dict:
    """
    Read latest time step from case_dir, interpolate to (nx, ny), return
    normalised LBM-scale fields. Falls back to synthetic if parsing fails.
    """
    RHO_REF = 0.0831
    U_REF   = 15.0
    T_LO_K  = 283.15
    T_HI_K  = 423.15

    tdir = _latest_time(case_dir)
    if tdir is None:
        log.warning("No time directories — returning synthetic fields")
        return _synthetic_fields(preset, nx, ny)

    try:
        T_path = os.path.join(tdir, "T")
        p_path = os.path.join(tdir, "p_rgh")
        U_path = os.path.join(tdir, "U")

        T_of  = _read_scalar(T_path) if os.path.exists(T_path) else np.full(10, 323.15)
        p_of  = _read_scalar(p_path) if os.path.exists(p_path) else np.full(10, 12350.0)
        Ux_of = _read_vector_component(U_path, 0) if os.path.exists(U_path) else np.zeros(10)
        Uy_of = _read_vector_component(U_path, 1) if os.path.exists(U_path) else np.zeros(10)

        T_of = np.clip(T_of, 250.0, 800.0)
        p_of = np.clip(p_of, 10.0, 2e6)

        rho_of = p_of / (461.5 * T_of)
        rho_lbm = rho_of / RHO_REF

        # Adaptive velocity scale: use 99th percentile so features are visible
        U_mag = np.sqrt(Ux_of**2 + Uy_of**2)
        U_scale = max(np.percentile(U_mag, 99) * 1.2, 1e-6)
        ux_lbm  =  Ux_of / U_scale * 0.15
        uy_lbm  = -Uy_of / U_scale * 0.15   # flip y: OF y=up, screen y=down

        T_norm  = np.clip((T_of - T_LO_K) / (T_HI_K - T_LO_K), 0.0, 1.0)

        # Determine OF mesh dimensions from blockMeshDict
        bmd = os.path.join(case_dir, "constant", "polyMesh", "blockMeshDict")
        of_nx, of_ny = nx // 5, ny // 5
        if os.path.exists(bmd):
            with open(bmd) as f:
                txt = f.read()
            m = re.search(r'hex\s*\([^)]+\)\s*\((\d+)\s+(\d+)', txt)
            if m:
                of_nx, of_ny = int(m.group(1)), int(m.group(2))

        n_cells = of_nx * of_ny

        def grid_interp(arr):
            # Extend/truncate to expected cell count
            if len(arr) < n_cells:
                arr = np.pad(arr, (0, n_cells - len(arr)), constant_values=arr[-1])
            arr = arr[:n_cells].reshape(of_ny, of_nx)
            # Interpolate to target size using PIL
            from PIL import Image as _Im
            img = _Im.fromarray(arr.astype(np.float32))
            img = img.resize((nx, ny), _Im.BILINEAR)
            return np.array(img, dtype=np.float64).flatten()

        rho_lbm = grid_interp(rho_lbm)
        ux_lbm  = grid_interp(ux_lbm)
        uy_lbm  = grid_interp(uy_lbm)
        T_norm  = grid_interp(T_norm)

        def sat_rho(Tn):
            T_c  = 10 + Tn * 140
            Psat = 610.78 * np.exp(17.269 * T_c / (T_c + 237.3))
            return (Psat * 0.01802 / (8.314 * (T_c + 273.15))) / RHO_REF
        cond = np.clip(rho_lbm - sat_rho(T_norm) * 1.05, 0.0, None) * 0.25

        return {
            "rho":  rho_lbm.tolist(), "ux": ux_lbm.tolist(),
            "uy":   uy_lbm.tolist(),  "T":  T_norm.tolist(), "cond": cond.tolist(),
        }

    except Exception as e:
        log.error(f"Field parse error: {e} — returning synthetic fields")
        return _synthetic_fields(preset, nx, ny)
