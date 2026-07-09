"""
OpenFOAM MRFSimpleFoam case generator for rotating fan / compressor analysis.

Two outputs:
  compute_euler_performance() — instant Euler turbomachinery prediction, no OF required.
  generate_fan_mrf_case()     — full MRFSimpleFoam case (blockMesh + topoSet + k-ω SST).

Physics basis:
  Euler turbomachinery equation:  ΔP_th = ρ · U₂ · Cu₂ = ρ · U₂² · (1 – φ₂·cot β₂)
  Fan affinity laws:              Q ∝ N,  ΔP ∝ N²ρ,  P ∝ N³ρ
  Tip vortex turbulence:          TI ≈ f(r/R) — empirical correlation for axial/centrifugal fans

Conventions:
  z-axis = fan rotation axis (axial direction)
  Domain: duct –Lup → 0 → Ldown along z, square cross-section ±W/2 in x,y
"""

import math
import os

# ──────────────────────────────────────────────────────────────────────────────
# Fluid database
# ──────────────────────────────────────────────────────────────────────────────

FLUIDS = {
    "air": {
        "name": "Air (20 °C, 1 atm)",
        "rho": 1.204,      # kg/m³
        "mu":  1.825e-5,   # Pa·s
        "gamma": 1.4,
        "Cp": 1005,        # J/(kg·K)
        "R":  287,         # J/(kg·K)
    },
    "r134a_vap": {
        "name": "R-134a Vapour (5 °C, 300 kPa)",
        "rho": 14.43,      # kg/m³  (sat. vapour, NIST)
        "mu":  1.08e-5,    # Pa·s
        "gamma": 1.137,
        "Cp": 935,
        "R":  81.49,
    },
    "r410a_vap": {
        "name": "R-410A Vapour (5 °C, 800 kPa)",
        "rho": 35.6,
        "mu":  1.26e-5,
        "gamma": 1.18,
        "Cp": 820,
        "R":  54.2,
    },
}


# ──────────────────────────────────────────────────────────────────────────────
# Analytical Euler prediction
# ──────────────────────────────────────────────────────────────────────────────

def compute_euler_performance(
    rpm: float,
    D_fan: float,      # outer diameter, m
    fluid: str = "air",
    rho_override: float | None = None,
    mu_override: float | None = None,
    beta2_deg: float = 25.0,   # blade exit angle from tangential, degrees (backward-curved)
    phi2: float = 0.18,        # meridional velocity coefficient Cm2/U2
    eta_h: float = 0.82,       # hydraulic efficiency
    eta_mech: float = 0.95,    # mechanical efficiency
    b2_D2: float = 0.05,       # blade width/diameter ratio at outlet
    n_blades: int = 7,
) -> dict:
    """
    Euler turbomachinery equation — centrifugal impeller with backward-curved blades.

    Returns a comprehensive dict with performance metrics AND a fan curve
    (list of (Q_m3s, dP_Pa) operating points from shutoff to free-delivery).
    """
    fluid_props = FLUIDS.get(fluid, FLUIDS["air"])
    rho = rho_override if rho_override is not None else fluid_props["rho"]
    mu  = mu_override  if mu_override  is not None else fluid_props["mu"]
    Cp  = fluid_props["Cp"]
    gamma = fluid_props["gamma"]

    N     = rpm / 60.0           # rev/s
    omega = 2 * math.pi * N      # rad/s
    R2    = D_fan / 2.0          # tip radius, m
    U2    = omega * R2           # tip speed, m/s

    # Meridional velocity at outlet
    Cm2 = phi2 * U2

    # Tangential velocity at outlet (Euler, with no pre-swirl at inlet: Cu1=0)
    beta2 = math.radians(beta2_deg)
    Cu2   = U2 - Cm2 / math.tan(beta2)   # Whirl component at exit

    # Theoretical specific work (Euler)
    Eu_th = U2 * Cu2        # J/kg   (= g·H_th for incompressible)

    # Isentropic head (incompressible)
    H_th   = Eu_th / 9.81       # m
    H_act  = H_th * eta_h       # m  (hydraulic losses included)

    # Pressure rise
    dP_Pa  = rho * Eu_th * eta_h          # Pa
    dP_kPa = dP_Pa / 1000.0

    # Volume flow at design point
    b2  = b2_D2 * D_fan     # blade passage width at outlet, m
    A2  = math.pi * D_fan * b2  # outlet passage area, m²
    Q   = A2 * Cm2          # m³/s

    # Shaft power
    P_ideal = dP_Pa * Q                              # W  (hydraulic power)
    P_shaft = P_ideal / (eta_h * eta_mech)           # W  (shaft input)

    # Specific speed (dimensionless, Cordier)
    if H_act > 0 and Q > 0:
        Ns = N * math.sqrt(Q) / (9.81 * H_act) ** 0.75
    else:
        Ns = 0.0

    # Speed of sound in fluid (ideal gas approximation)
    T_ref = 293.15   # K assumed if not provided
    R_gas = fluid_props["R"]
    c_sound = math.sqrt(gamma * R_gas * T_ref)
    Ma_tip  = U2 / c_sound

    # Reynolds number (impeller tip, characteristic length = D_fan)
    Re = rho * U2 * D_fan / mu

    # Isentropic temperature rise (compressible, ideal gas)
    dT_is = Eu_th * eta_h / Cp      # K

    # Turbulence intensity at blade tip (empirical fan model)
    # TI rises steeply in the last 20% radius toward tip, peaks at tip clearance
    TI_tip  = min(0.25, 0.05 + 0.15 * min(1.0, Ma_tip / 0.4))  # tip vortex
    TI_hub  = 0.08   # horseshoe vortex at hub
    TI_mid  = 0.04   # boundary-layer TI at mid-span

    # Fan curve: parabolic approximation for backward-curved impeller
    # ΔP_shutoff ≈ ρU₂²ψ₀ (ψ₀≈0.65, no-flow theoretical head coefficient)
    psi0     = 0.65
    dP_shutoff = rho * U2**2 * psi0
    Q_max    = Q * 1.85   # free-delivery (zero pressure) flow estimate
    fan_curve = []
    for i in range(31):
        qi = i / 30.0 * Q_max
        # Approximation: ΔP = dP_shutoff · (1 – (Q/Qmax)^n) with n≈2
        # Plus small positive slope near shutoff from slip, then drops off
        dPi = dP_shutoff * (1.0 - (qi / Q_max) ** 1.85) if Q_max > 0 else 0.0
        fan_curve.append({"Q_m3s": round(qi, 6), "dP_Pa": round(max(0, dPi), 2)})

    # Operating point on system curve (for reference line)
    sys_curve = []
    for i in range(21):
        qi = i / 20.0 * Q_max
        # Typical system: ΔP_sys = k·Q² where k = dP_design/Q_design²
        k_sys = dP_Pa / Q**2 if Q > 0 else 1e6
        sys_curve.append({"Q_m3s": round(qi, 6), "dP_Pa": round(k_sys * qi**2, 2)})

    # Turbulence profile (r/R → TI) for 3D model coloring
    turb_profile = []
    for ri in range(21):
        r_norm = ri / 20.0
        if r_norm < 0.15:
            ti = TI_hub * (1 - r_norm / 0.15) + TI_mid * (r_norm / 0.15)
        elif r_norm < 0.75:
            ti = TI_mid + (TI_tip - TI_mid) * ((r_norm - 0.15) / 0.60) ** 2
        else:
            # Tip region: sharp spike at tip clearance
            ti = TI_mid + (TI_tip - TI_mid) * ((r_norm - 0.15) / 0.85) ** 1.5
        turb_profile.append({"r_norm": round(r_norm, 2), "TI": round(min(1, ti), 4)})

    return {
        "method": "Euler turbomachinery + blade element theory",
        "fluid_name": fluid_props["name"],
        "rpm": rpm,
        "omega_rads": round(omega, 3),
        "D_fan_m": D_fan,
        "R_tip_m": R2,
        "b2_m": round(b2, 4),
        "U_tip_mps": round(U2, 2),
        "Ma_tip": round(Ma_tip, 4),
        "Re": round(Re, 0),
        "Cm2_mps": round(Cm2, 3),
        "Cu2_mps": round(Cu2, 3),
        "H_th_m": round(H_th, 2),
        "H_act_m": round(H_act, 2),
        "dP_Pa": round(dP_Pa, 1),
        "dP_kPa": round(dP_kPa, 3),
        "Q_m3s": round(Q, 5),
        "Q_m3h": round(Q * 3600, 2),
        "P_shaft_W": round(P_shaft, 1),
        "P_shaft_kW": round(P_shaft / 1000, 3),
        "eta_total": round(eta_h * eta_mech, 3),
        "dT_is_K": round(dT_is, 2),
        "Ns": round(Ns, 4),
        "n_blades": n_blades,
        "TI_tip_pct": round(TI_tip * 100, 1),
        "TI_hub_pct": round(TI_hub * 100, 1),
        "fan_curve": fan_curve,
        "system_curve": sys_curve,
        "turb_profile": turb_profile,
    }


# ──────────────────────────────────────────────────────────────────────────────
# OpenFOAM file writer helpers
# ──────────────────────────────────────────────────────────────────────────────

def _w(path: str, content: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def _hdr(cls, obj, loc):
    return (
        f"FoamFile\n{{\n"
        f"    version     2.0;\n"
        f"    format      ascii;\n"
        f"    class       {cls};\n"
        f"    location    \"{loc}\";\n"
        f"    object      {obj};\n"
        f"}}\n"
    )


# ──────────────────────────────────────────────────────────────────────────────
# MRFSimpleFoam case generation
# ──────────────────────────────────────────────────────────────────────────────

def generate_fan_mrf_case(
    case_dir: str,
    rpm: float,
    D_fan: float,
    fluid: str = "air",
    rho_override: float | None = None,
    mu_override: float | None = None,
    Q_design: float | None = None,   # m³/s — if None, computed from Euler
) -> str:
    """
    Generate a complete MRFSimpleFoam case for a centrifugal/axial fan.

    Domain: rectangular duct, fan disk centred at origin.
      - Axial (z): –1.5 m → +2.0 m
      - Cross-section: ±0.5 m in x and y
      - Rotating zone: cylinder approx as ±0.25 m box in z, ±D_fan/2 in x,y

    Turbulence: k-ω SST (industry standard for rotating machinery).
    Mesh: blockMesh — ~18 k cells (fast, ~60–120 s wall-clock).
    """
    props = FLUIDS.get(fluid, FLUIDS["air"])
    rho   = rho_override if rho_override is not None else props["rho"]
    mu    = mu_override  if mu_override  is not None else props["mu"]
    nu    = mu / rho     # kinematic viscosity

    omega_rads = rpm * math.pi / 30.0   # rad/s

    # Design flow from Euler if not provided
    if Q_design is None:
        euler = compute_euler_performance(rpm, D_fan, fluid, rho_override, mu_override)
        Q_design = euler["Q_m3s"]

    R_fan = D_fan / 2.0
    # Duct cross-section is larger than fan to simulate housing
    W_duct = max(0.8, D_fan * 2.2)     # duct half-width
    half_w = W_duct / 2.0

    # Fan disk zone dimensions (rectangular approximation of cylinder)
    rz = min(R_fan, 0.22)              # rotating zone half-size in x,y
    dz = 0.20                           # rotating zone half-length in z

    # Inlet velocity (U_in = Q / A_inlet)
    A_inlet = W_duct * W_duct           # m²
    U_in    = max(0.01, Q_design / A_inlet)

    # Turbulence inlet values
    I_in   = 0.05                       # 5% inlet turbulence intensity
    L_turb = 0.07 * W_duct              # turbulent length scale
    k_in   = 1.5 * (I_in * U_in) ** 2
    omega_in = math.sqrt(k_in) / (0.09 ** 0.25 * L_turb)
    nut_in   = k_in / max(omega_in, 1e-8)

    # Reference values
    p_ref = 0.0       # gauge pressure

    # ── blockMeshDict ──────────────────────────────────────────────────────────
    # 3 sections in z: upstream (-1.5→-dz), fan zone (-dz→+dz), downstream (+dz→2.0)
    L_up   = 1.5
    L_down = 2.0
    half_w_str = f"{half_w:.4f}"
    neg_hw  = f"{-half_w:.4f}"
    dz_str  = f"{dz:.4f}"
    neg_dz  = f"{-dz:.4f}"
    rz_str  = f"{rz:.4f}"
    neg_rz  = f"{-rz:.4f}"

    # Mesh resolution (keep it fast but useful)
    nx_fan  = max(8, int(rz * 20))          # cells across fan radius
    nz_up   = 20                            # upstream cells in z
    nz_fan  = 8                             # fan zone cells in z
    nz_down = 24                            # downstream cells in z

    # Block structure: 3 z-slabs × 1 x-y block
    # Vertex indices follow standard blockMesh convention
    def v(x, y, z):
        return f"    ({x:.4f} {y:.4f} {z:.4f})"

    hw = half_w
    # 16 SHARED vertices — four z-planes, each block reuses the next plane's
    # corners so adjacent blocks are topologically connected (single region).
    vertices = [
        # plane z = -L_up
        v(-hw, -hw, -L_up),  # 0
        v( hw, -hw, -L_up),  # 1
        v( hw,  hw, -L_up),  # 2
        v(-hw,  hw, -L_up),  # 3
        # plane z = -dz  (upstream top / fan bottom)
        v(-hw, -hw,   -dz),  # 4
        v( hw, -hw,   -dz),  # 5
        v( hw,  hw,   -dz),  # 6
        v(-hw,  hw,   -dz),  # 7
        # plane z = +dz  (fan top / downstream bottom)
        v(-hw, -hw,    dz),  # 8
        v( hw, -hw,    dz),  # 9
        v( hw,  hw,    dz),  # 10
        v(-hw,  hw,    dz),  # 11
        # plane z = +L_down
        v(-hw, -hw, L_down), # 12
        v( hw, -hw, L_down), # 13
        v( hw,  hw, L_down), # 14
        v(-hw,  hw, L_down), # 15
    ]
    verts_str = "\n".join(vertices)

    n_xy = nx_fan * 2   # cells across full duct width
    block_content = _hdr("dictionary", "blockMeshDict", "constant/polyMesh") + f"""
scale   1;

vertices
(
{verts_str}
);

blocks
(
    // Cell counts are (localX localY localZ) = (transverse transverse AXIAL).
    // Transverse must be identical (n_xy) on every block so the shared
    // interface faces at z=±dz are conformal and blockMesh merges the blocks
    // into ONE connected region (non-conformal interfaces stay disconnected →
    // singular pressure matrix). Axial refinement varies per block.
    // upstream block   (z: -L_up → -dz)
    hex (0 1 2 3 4 5 6 7)   ({n_xy} {n_xy} {nz_up}) simpleGrading (1 1 1)
    // fan zone block    (z: -dz → +dz) — cell zone assigned by topoSet
    hex (4 5 6 7 8 9 10 11) ({n_xy} {n_xy} {nz_fan}) simpleGrading (1 1 1)
    // downstream block  (z: +dz → +L_down)
    hex (8 9 10 11 12 13 14 15) ({n_xy} {n_xy} {nz_down}) simpleGrading (1 1 1)
);

boundary
(
    inlet
    {{
        type patch;
        faces ((0 3 2 1));
    }}
    outlet
    {{
        type patch;
        faces ((12 13 14 15));
    }}
    walls
    {{
        type wall;
        faces
        (
            // upstream walls (4 sides)
            (0 1 5 4) (1 2 6 5) (2 3 7 6) (3 0 4 7)
            // fan zone walls
            (4 5 9 8) (5 6 10 9) (6 7 11 10) (7 4 8 11)
            // downstream walls
            (8 9 13 12) (9 10 14 13) (10 11 15 14) (11 8 12 15)
        );
    }}
);
"""
    _w(os.path.join(case_dir, "constant", "polyMesh", "blockMeshDict"), block_content)

    # ── topoSetDict — select fan zone cells ───────────────────────────────────
    topo = _hdr("dictionary", "topoSetDict", "system") + f"""
actions
(
    {{
        name    fanZone;
        type    cellSet;
        action  new;
        source  boxToCell;
        box     ({neg_rz} {neg_rz} {neg_dz}) ({rz_str} {rz_str} {dz_str});
    }}
    {{
        name    fanZone;
        type    cellZoneSet;
        action  new;
        source  setToCellZone;
        set     fanZone;
    }}
);
"""
    _w(os.path.join(case_dir, "system", "topoSetDict"), topo)

    # ── MRFProperties ─────────────────────────────────────────────────────────
    mrf = _hdr("dictionary", "MRFProperties", "constant") + f"""
MRF1
{{
    cellZone            fanZone;
    active              true;
    nonRotatingPatches  (inlet outlet walls);
    origin              (0 0 0);
    axis                (0 0 1);          // axial = z direction
    omega               {omega_rads:.4f}; // rad/s  (={rpm:.0f} RPM)
}}
"""
    _w(os.path.join(case_dir, "constant", "MRFProperties"), mrf)

    # ── transportProperties ───────────────────────────────────────────────────
    trans = _hdr("dictionary", "transportProperties", "constant") + f"""
transportModel  Newtonian;
nu              {nu:.6e};    // m²/s  (ρ={rho:.4f} kg/m³, μ={mu:.4e} Pa·s)
"""
    _w(os.path.join(case_dir, "constant", "transportProperties"), trans)

    # ── turbulenceProperties (k-ω SST) ────────────────────────────────────────
    turb = _hdr("dictionary", "turbulenceProperties", "constant") + """
simulationType  RAS;
RAS
{
    RASModel        kOmegaSST;
    turbulence      on;
    printCoeffs     on;
}
"""
    _w(os.path.join(case_dir, "constant", "turbulenceProperties"), turb)

    # ── 0/ fields ─────────────────────────────────────────────────────────────

    def bc_patch(name, t_type, extra=""):
        return f"    {name}\n    {{\n        type    {t_type};\n{extra}    }}\n"

    # p — kinematic pressure (p/ρ) in m²/s². simpleFoam is incompressible and
    # solves the momentum equation per unit mass, so p MUST have dimensions
    # [0 2 -2], not dynamic-pressure Pa [1 -1 -2]. The parser multiplies the
    # resulting Δp by ρ to recover a pressure rise in Pa.
    p_bc = (
        bc_patch("inlet",  "zeroGradient") +
        bc_patch("outlet", "fixedValue", f"        value   uniform {p_ref};\n") +
        bc_patch("walls",  "zeroGradient")
    )
    _w(os.path.join(case_dir, "0", "p"),
       f"{_hdr('volScalarField','p','0')}\n"
       f"dimensions      [0 2 -2 0 0 0 0];\n"
       f"internalField   uniform {p_ref};\n"
       f"boundaryField\n{{\n{p_bc}}}\n")

    # U
    U_bc = (
        f"    inlet\n    {{\n        type    fixedValue;\n        value   uniform (0 0 {U_in:.6f});\n    }}\n"
        f"    outlet\n    {{\n        type    zeroGradient;\n    }}\n"
        f"    walls\n    {{\n        type    noSlip;\n    }}\n"
    )
    _w(os.path.join(case_dir, "0", "U"),
       f"{_hdr('volVectorField','U','0')}\n"
       f"dimensions      [0 1 -1 0 0 0 0];\n"
       f"internalField   uniform (0 0 {U_in:.6f});\n"
       f"boundaryField\n{{\n{U_bc}}}\n")

    # k
    k_bc = (
        f"    inlet\n    {{\n        type    fixedValue;\n        value   uniform {k_in:.6e};\n    }}\n"
        f"    outlet\n    {{\n        type    zeroGradient;\n    }}\n"
        f"    walls\n    {{\n        type    kqRWallFunction;\n        value   uniform {k_in:.6e};\n    }}\n"
    )
    _w(os.path.join(case_dir, "0", "k"),
       f"{_hdr('volScalarField','k','0')}\n"
       f"dimensions      [0 2 -2 0 0 0 0];\n"
       f"internalField   uniform {k_in:.6e};\n"
       f"boundaryField\n{{\n{k_bc}}}\n")

    # omega
    om_bc = (
        f"    inlet\n    {{\n        type    fixedValue;\n        value   uniform {omega_in:.4f};\n    }}\n"
        f"    outlet\n    {{\n        type    zeroGradient;\n    }}\n"
        f"    walls\n    {{\n        type    omegaWallFunction;\n        value   uniform {omega_in:.4f};\n    }}\n"
    )
    _w(os.path.join(case_dir, "0", "omega"),
       f"{_hdr('volScalarField','omega','0')}\n"
       f"dimensions      [0 0 -1 0 0 0 0];\n"
       f"internalField   uniform {omega_in:.4f};\n"
       f"boundaryField\n{{\n{om_bc}}}\n")

    # nut (turbulent viscosity)
    nut_bc = (
        f"    inlet\n    {{\n        type    calculated;\n        value   uniform {nut_in:.6e};\n    }}\n"
        f"    outlet\n    {{\n        type    calculated;\n        value   uniform {nut_in:.6e};\n    }}\n"
        f"    walls\n    {{\n        type    nutkWallFunction;\n        value   uniform 0;\n    }}\n"
    )
    _w(os.path.join(case_dir, "0", "nut"),
       f"{_hdr('volScalarField','nut','0')}\n"
       f"dimensions      [0 2 -1 0 0 0 0];\n"
       f"internalField   uniform {nut_in:.6e};\n"
       f"boundaryField\n{{\n{nut_bc}}}\n")

    # ── controlDict ────────────────────────────────────────────────────────────
    ctrl = _hdr("dictionary", "controlDict", "system") + """
application     simpleFoam;

startFrom       startTime;
startTime       0;
stopAt          endTime;
endTime         300;

deltaT          1;

writeControl    timeStep;
writeInterval   50;
purgeWrite      3;

writePrecision  8;
writeFormat     ascii;

runTimeModifiable yes;

functions
{
    pressureDrop
    {
        type            surfaceFieldValue;
        libs            (fieldFunctionObjects);
        fields          (p);
        operation       areaAverage;
        regionType      patch;
        name            inlet;
        writeFields     false;
        log             true;
    }
    pressureDrop_out
    {
        type            surfaceFieldValue;
        libs            (fieldFunctionObjects);
        fields          (p);
        operation       areaAverage;
        regionType      patch;
        name            outlet;
        writeFields     false;
        log             true;
    }
    massFlow
    {
        type            surfaceFieldValue;
        libs            (fieldFunctionObjects);
        fields          (U);
        operation       sum;
        regionType      patch;
        name            outlet;
        writeFields     false;
        log             true;
    }
    residuals
    {
        type            residuals;
        libs            (utilityFunctionObjects);
        fields          (p U k omega);
    }
}
"""
    _w(os.path.join(case_dir, "system", "controlDict"), ctrl)

    # ── fvSchemes ──────────────────────────────────────────────────────────────
    schemes = _hdr("dictionary", "fvSchemes", "system") + """
ddtSchemes      { default steadyState; }

gradSchemes
{
    default         Gauss linear;
    grad(U)         Gauss linear;
}

divSchemes
{
    default             none;
    div(phi,U)          Gauss linearUpwindV grad(U);
    div(phi,k)          Gauss upwind;
    div(phi,omega)      Gauss upwind;
    div((nuEff*dev2(T(grad(U))))) Gauss linear;
}

laplacianSchemes { default Gauss linear corrected; }

interpolationSchemes { default linear; }

snGradSchemes { default corrected; }

wallDist { method meshWave; }
"""
    _w(os.path.join(case_dir, "system", "fvSchemes"), schemes)

    # ── fvSolution ─────────────────────────────────────────────────────────────
    solution = _hdr("dictionary", "fvSolution", "system") + """
solvers
{
    p
    {
        solver          GAMG;
        smoother        GaussSeidel;
        tolerance       1e-6;
        relTol          0.01;
    }
    U
    {
        solver          PBiCGStab;
        preconditioner  DILU;
        tolerance       1e-6;
        relTol          0.1;
    }
    "(k|omega)"
    {
        solver          PBiCGStab;
        preconditioner  DILU;
        tolerance       1e-6;
        relTol          0.1;
    }
}

SIMPLE
{
    nNonOrthogonalCorrectors 1;
    consistent               yes;
    residualControl
    {
        p       1e-4;
        U       1e-4;
        "(k|omega)" 1e-4;
    }
}

relaxationFactors
{
    fields     { p    0.3; }
    equations  { U    0.7;  k 0.5;  omega 0.5; }
}
"""
    _w(os.path.join(case_dir, "system", "fvSolution"), solution)

    # Store metadata for runner
    import json
    meta = {
        "rpm": rpm, "D_fan": D_fan, "fluid": fluid,
        "rho": rho, "mu": mu, "Q_design": Q_design,
        "U_in": U_in, "W_duct": W_duct, "nz_fan": nz_fan,
        "n_xy": n_xy, "nz_up": nz_up, "nz_down": nz_down,
    }
    with open(os.path.join(case_dir, "meta.json"), "w") as f:
        json.dump(meta, f)

    return case_dir
