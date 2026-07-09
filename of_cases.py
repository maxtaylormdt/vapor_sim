"""
OpenFOAM case generator for low-pressure water vapor simulations.
Solver: buoyantPimpleFoam (compressible, buoyant, transient PIMPLE)
EOS:    perfectGas (valid at low pressure <100 kPa, Z≈1)
"""
import os


# Physical constants for water vapor
MOL_WEIGHT = 18.015   # g/mol
R_SPECIFIC = 8314.0 / MOL_WEIGHT  # = 461.5 J/(kg·K)
CP         = 1875.0   # J/(kg·K) — specific heat at constant pressure
MU_REF     = 1.20e-5  # Pa·s — dynamic viscosity at ~300K
PRANDTL    = 0.72     # Prandtl number for water vapor


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(content)


def openfoam_header(cls, obj, loc):
    return f"""FoamFile
{{
    version     2.0;
    format      ascii;
    class       {cls};
    location    "{loc}";
    object      {obj};
}}
"""


def generate_block_mesh(case_dir: str, nx: int, ny: int, lx: float, ly: float):
    """
    2D mesh: lx × ly metres, nx × ny cells, 1 cell deep in z (2D simulation).
    blockMesh vertex ordering: bottom-left → bottom-right → top-right → top-left,
    then same repeated at z=δz.
    """
    dz = lx / nx  # cell depth = cell width for isotropic z
    content = openfoam_header("dictionary", "blockMeshDict", "constant/polyMesh")
    content += f"""
scale   1;

vertices
(
    (0    0    0   )   // 0
    ({lx} 0    0   )   // 1
    ({lx} {ly} 0   )   // 2
    (0    {ly} 0   )   // 3
    (0    0    {dz})   // 4
    ({lx} 0    {dz})   // 5
    ({lx} {ly} {dz})   // 6
    (0    {ly} {dz})   // 7
);

blocks
(
    hex (0 1 2 3 4 5 6 7) ({nx} {ny} 1) simpleGrading (1 1 1)
);

boundary
(
    inlet
    {{
        type patch;
        faces ((0 4 7 3));
    }}
    outlet
    {{
        type patch;
        faces ((1 2 6 5));
    }}
    top
    {{
        type wall;
        faces ((3 7 6 2));
    }}
    bottom
    {{
        type wall;
        faces ((0 1 5 4));
    }}
    frontAndBack
    {{
        type empty;
        faces
        (
            (0 3 2 1)
            (4 5 6 7)
        );
    }}
);
"""
    _write(os.path.join(case_dir, "constant", "polyMesh", "blockMeshDict"), content)


def generate_thermo_properties(case_dir: str):
    content = openfoam_header("dictionary", "thermophysicalProperties", "constant")
    content += f"""
thermoType
{{
    type            heRhoThermo;
    mixture         pureMixture;
    transport       const;
    thermo          hConst;
    equationOfState perfectGas;
    specie          specie;
    energy          sensibleEnthalpy;
}}

mixture
{{
    specie
    {{
        nMoles      1;
        molWeight   {MOL_WEIGHT};
    }}
    thermodynamics
    {{
        Cp          {CP};
        Hf          0;
    }}
    transport
    {{
        mu          {MU_REF};
        Pr          {PRANDTL};
    }}
}}
"""
    _write(os.path.join(case_dir, "constant", "thermophysicalProperties"), content)


def generate_turbulence_properties(case_dir: str):
    content = openfoam_header("dictionary", "turbulenceProperties", "constant")
    content += """
simulationType  laminar;
"""
    _write(os.path.join(case_dir, "constant", "turbulenceProperties"), content)


def generate_gravity(case_dir: str, gx: float = 0.0, gy: float = -9.81):
    content = openfoam_header("uniformDimensionedVectorField", "g", "constant")
    content += f"""
dimensions  [0 1 -2 0 0 0 0];
value       ({gx} {gy} 0);
"""
    _write(os.path.join(case_dir, "constant", "g"), content)


def generate_control_dict(case_dir: str, end_time: float = 5.0, delta_t: float = 0.002,
                           write_interval: float = 0.5):
    content = openfoam_header("dictionary", "controlDict", "system")
    content += f"""
application     buoyantPimpleFoam;

startFrom       startTime;
startTime       0;
stopAt          endTime;
endTime         {end_time};
deltaT          {delta_t};

writeControl    adjustableRunTime;
writeInterval   {write_interval};
purgeWrite      2;

writePrecision  8;
writeFormat     ascii;
timePrecision   6;
runTimeModifiable yes;

adjustTimeStep  yes;
maxCo           0.5;
maxDeltaT       {delta_t * 10};
"""
    _write(os.path.join(case_dir, "system", "controlDict"), content)


def generate_fv_schemes(case_dir: str):
    content = openfoam_header("dictionary", "fvSchemes", "system")
    content += """
ddtSchemes      { default Euler; }

gradSchemes
{
    default         Gauss linear;
    grad(p_rgh)     Gauss linear;
}

divSchemes
{
    default         none;
    div(phi,U)      Gauss linearUpwind grad(U);
    div(phi,h)      Gauss linearUpwind grad(h);
    div(phi,K)      Gauss linear;
    div(((rho*nuEff)*dev2(T(grad(U))))) Gauss linear;
}

laplacianSchemes { default Gauss linear corrected; }

interpolationSchemes { default linear; }

snGradSchemes   { default corrected; }
"""
    _write(os.path.join(case_dir, "system", "fvSchemes"), content)


def generate_fv_solution(case_dir: str):
    content = openfoam_header("dictionary", "fvSolution", "system")
    content += """
solvers
{
    rho
    {
        solver          PCG;
        preconditioner  DIC;
        tolerance       1e-7;
        relTol          0;
    }
    rhoFinal  { $rho; }

    p_rgh
    {
        solver          PCG;
        preconditioner  DIC;
        tolerance       1e-7;
        relTol          0.01;
    }
    p_rghFinal
    {
        $p_rgh;
        relTol 0;
    }
    "(U|h|e|k|epsilon|omega)"
    {
        solver          PBiCGStab;
        preconditioner  DILU;
        tolerance       1e-7;
        relTol          0.1;
    }
    "(U|h|e|k|epsilon|omega)Final"
    {
        $U;
        relTol 0;
    }
}

PIMPLE
{
    nOuterCorrectors    2;
    nCorrectors         2;
    nNonOrthogonalCorrectors 1;
    momentumPredictor   yes;
}

relaxationFactors
{
    equations
    {
        U    0.9;
        h    0.9;
    }
}
"""
    _write(os.path.join(case_dir, "system", "fvSolution"), content)


def _field_header(cls, obj, dimensions, internal_field, boundary_field):
    return f"""{openfoam_header(cls, obj, "0")}
dimensions      {dimensions};

internalField   {internal_field};

boundaryField
{{
{boundary_field}}}
"""


def generate_p(case_dir: str, P_ref: float = 12350.0):
    """Total pressure p (required alongside p_rgh by buoyantPimpleFoam)."""
    bf = f"""    inlet       {{ type calculated; value uniform {P_ref}; }}
    outlet      {{ type calculated; value uniform {P_ref}; }}
    top         {{ type calculated; value uniform {P_ref}; }}
    bottom      {{ type calculated; value uniform {P_ref}; }}
    frontAndBack{{ type empty; }}
"""
    content = _field_header(
        "volScalarField", "p", "[1 -1 -2 0 0 0 0]",
        f"uniform {P_ref}", bf
    )
    _write(os.path.join(case_dir, "0", "p"), content)


def generate_U(case_dir: str, U_in: float = 0.01, preset: str = 'natconv'):
    if preset in ('natconv', 'vacuum'):
        inlet_bc   = "fixedValue; value uniform (0 0 0);"
        outlet_bc  = "zeroGradient;"
    else:
        inlet_bc   = f"fixedValue; value uniform ({U_in} 0 0);"
        outlet_bc  = "zeroGradient;"

    bf = f"""    inlet
    {{
        type  {inlet_bc}
    }}
    outlet
    {{
        type  {outlet_bc}
    }}
    top
    {{
        type    noSlip;
    }}
    bottom
    {{
        type    noSlip;
    }}
    frontAndBack
    {{
        type    empty;
    }}
"""
    content = _field_header(
        "volVectorField", "U", "[0 1 -1 0 0 0 0]",
        "uniform (0 0 0)", bf
    )
    _write(os.path.join(case_dir, "0", "U"), content)


def generate_p_rgh(case_dir: str, P_ref: float = 12350.0):
    bf = f"""    inlet
    {{
        type    zeroGradient;
    }}
    outlet
    {{
        type    fixedValue;
        value   uniform {P_ref};
    }}
    top
    {{
        type    zeroGradient;
    }}
    bottom
    {{
        type    zeroGradient;
    }}
    frontAndBack
    {{
        type    empty;
    }}
"""
    content = _field_header(
        "volScalarField", "p_rgh", "[1 -1 -2 0 0 0 0]",
        f"uniform {P_ref}", bf
    )
    _write(os.path.join(case_dir, "0", "p_rgh"), content)


def generate_T(case_dir: str, T_init: float = 323.15,
               T_bottom: float = 383.15, T_top: float = 293.15,
               preset: str = 'natconv'):
    if preset == 'natconv':
        bot_bc = f"fixedValue; value uniform {T_bottom};"
        top_bc = f"fixedValue; value uniform {T_top};"
        in_bc  = "zeroGradient;"
        out_bc = "zeroGradient;"
    elif preset == 'condenser':
        bot_bc = f"fixedValue; value uniform {T_top};"
        top_bc = f"fixedValue; value uniform {T_top};"
        in_bc  = f"fixedValue; value uniform {T_bottom};"
        out_bc = "zeroGradient;"
    else:
        bot_bc = "zeroGradient;"
        top_bc = "zeroGradient;"
        in_bc  = f"fixedValue; value uniform {T_init};"
        out_bc = "zeroGradient;"

    bf = f"""    inlet
    {{
        type    {in_bc}
    }}
    outlet
    {{
        type    {out_bc}
    }}
    top
    {{
        type    {top_bc}
    }}
    bottom
    {{
        type    {bot_bc}
    }}
    frontAndBack
    {{
        type    empty;
    }}
"""
    content = _field_header(
        "volScalarField", "T", "[0 0 0 1 0 0 0]",
        f"uniform {T_init}", bf
    )
    _write(os.path.join(case_dir, "0", "T"), content)


def generate_alphat(case_dir: str):
    bf = """    inlet       { type  calculated; value uniform 0; }
    outlet      { type  calculated; value uniform 0; }
    top         { type  compressible::alphatWallFunction; value uniform 0; }
    bottom      { type  compressible::alphatWallFunction; value uniform 0; }
    frontAndBack{ type  empty; }
"""
    content = _field_header(
        "volScalarField", "alphat", "[1 -1 -1 0 0 0 0]",
        "uniform 0", bf
    )
    _write(os.path.join(case_dir, "0", "alphat"), content)


def generate_case(preset: str, case_dir: str, params: dict) -> str:
    """
    Generate a complete buoyantPimpleFoam case for a given preset.
    Returns the case_dir path.

    params keys:
        U_in       — inlet velocity (m/s)
        baseTemp   — domain reference temperature (°C)
        rho_out    — outlet reference density (LBM units, not used directly)
        tau        — LBM relaxation (not used in OF, but logged)
    """
    T_ref    = params.get('baseTemp', 50.0) + 273.15       # K
    T_hot    = T_ref + 30.0                                 # K (hot wall)
    T_cold   = max(273.15, T_ref - 30.0)                   # K (cold wall)
    U_in     = params.get('U_in', 0.03) * 12.0             # scale LBM → physical m/s
    P_ref    = 12350.0                                      # Pa (saturation at 50°C)

    # Physical domain size — keep aspect ratio matching LBM grid
    NX       = params.get('nx', 200)
    NY       = params.get('ny', 120)
    lx       = 0.10                                         # 10 cm wide
    ly       = lx * NY / NX                                # ≈6 cm tall

    # Preset-specific overrides
    if preset == 'condenser':
        end_time, dt = 4.0,  0.002
        T_hot  = T_ref + 40
        T_cold = max(273.15, T_ref - 20)
    elif preset == 'flash':
        end_time, dt = 3.0,  0.001
    elif preset == 'pipe':
        end_time, dt = 6.0,  0.002
    elif preset == 'vacuum':
        end_time, dt = 4.0,  0.002
        P_ref = 3000.0       # 0.03 atm — vacuum-ish
    else:  # natconv
        end_time, dt = 8.0,  0.005

    # Mesh — coarser for faster turnaround (OF is slower than LBM)
    cx, cy = max(40, NX // 5), max(24, NY // 5)

    os.makedirs(case_dir, exist_ok=True)
    generate_block_mesh(case_dir, cx, cy, lx, ly)
    generate_thermo_properties(case_dir)
    generate_turbulence_properties(case_dir)
    generate_gravity(case_dir)
    generate_control_dict(case_dir, end_time=end_time, delta_t=dt, write_interval=end_time/4)
    generate_fv_schemes(case_dir)
    generate_fv_solution(case_dir)
    generate_U(case_dir, U_in=U_in, preset=preset)
    generate_p_rgh(case_dir, P_ref=P_ref)
    generate_p(case_dir, P_ref=P_ref)
    generate_T(case_dir, T_init=T_ref, T_bottom=T_hot, T_top=T_cold, preset=preset)
    generate_alphat(case_dir)

    return case_dir
