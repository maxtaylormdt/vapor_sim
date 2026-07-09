"""
OpenFOAM snappyHexMesh case generator for uploaded fan STL geometry.

Given an arbitrary fan STL (real-world upload, either ASCII or binary format),
this module builds a complete simpleFoam + MRF case:

  1. reads the STL bounding box (ascii or binary),
  2. writes a single-block background `blockMeshDict` chamber sized from the
     bbox (inlet at top/+Z, outlet at bottom/-Z, walls on the 4 sides),
  3. writes `surfaceFeatureExtractDict` + `snappyHexMeshDict` to wrap a mesh
     around the STL (castellatedMesh + snap + optional boundary layers),
  4. writes `topoSetDict` to carve a rotating cylindrical `fanZone` about the
     vertical (Z) axis for `MRFProperties`,
  5. writes the proven-correct `transportProperties` / `turbulenceProperties`
     (k-omega SST) / `0/` fields / `fvSchemes` / `fvSolution` from
     of_fan_cases.py, adapted to patches inlet/outlet/walls/model,
  6. writes `controlDict` (simpleFoam + forces/surfaceFieldValue function
     objects) and `decomposeParDict`,
  7. writes `meta.json` with the physical properties + geometry summary
     needed by the (later) runner/parser.

Conventions:
  z-axis = fan rotation axis (axial direction), inlet = +Z (top), outlet = -Z
  (bottom). Kinematic pressure p has dimensions [0 2 -2 0 0 0 0] throughout —
  simpleFoam solves per unit mass; a downstream parser multiplies by rho to
  recover Pa.
"""

import json
import math
import os
import struct

from of_fluids import fluid_properties


# ──────────────────────────────────────────────────────────────────────────────
# File writer helpers (copied from of_fan_cases.py to keep this module
# self-contained — see task brief: do NOT import them).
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
# STL reader — bounding box only. Supports both ASCII and binary STL, since
# real-world uploads (from CAD/slicer tools) are frequently binary.
# ──────────────────────────────────────────────────────────────────────────────

def _is_ascii_stl(path: str) -> bool:
    """Sniff whether an STL file is ASCII or binary.

    A binary STL always starts with an 80-byte header (often all zero or
    containing arbitrary text — sometimes even the word 'solid'!) followed by
    a 4-byte triangle count. The most robust check is: does the file size
    match the binary layout (80 + 4 + 50*N)? If yes, treat as binary; only
    fall back to the "starts with 'solid'" ASCII heuristic otherwise.
    """
    size = os.path.getsize(path)
    if size >= 84:
        with open(path, "rb") as f:
            header = f.read(80)
            count_bytes = f.read(4)
        if len(count_bytes) == 4:
            (ntri,) = struct.unpack("<I", count_bytes)
            if size == 84 + 50 * ntri:
                return False
    # Fall back: ASCII STLs start with "solid" (case-insensitive) and contain
    # "vertex" lines; binary files that happen to start with "solid" but
    # don't match the exact byte layout above are rare malformed cases we
    # don't need to support.
    with open(path, "rb") as f:
        head = f.read(512)
    return head.lstrip().lower().startswith(b"solid")


def read_stl_bbox(path: str) -> dict:
    """Return {'min': [x,y,z], 'max': [x,y,z]} for the STL at `path`."""
    if _is_ascii_stl(path):
        return _read_ascii_stl_bbox(path)
    return _read_binary_stl_bbox(path)


def _read_ascii_stl_bbox(path: str) -> dict:
    xmin = ymin = zmin = math.inf
    xmax = ymax = zmax = -math.inf
    with open(path, "r", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s.startswith("vertex"):
                continue
            parts = s.split()
            if len(parts) < 4:
                continue
            x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
            xmin, xmax = min(xmin, x), max(xmax, x)
            ymin, ymax = min(ymin, y), max(ymax, y)
            zmin, zmax = min(zmin, z), max(zmax, z)
    if xmin is math.inf:
        raise ValueError(f"no vertices found in ASCII STL: {path}")
    return {"min": [xmin, ymin, zmin], "max": [xmax, ymax, zmax]}


def _read_ascii_stl_triangles(path: str):
    """Return a list of (normal, v1, v2, v3) tuples, each a 3-tuple of floats."""
    tris = []
    normal = (0.0, 0.0, 0.0)
    verts = []
    with open(path, "r", errors="replace") as f:
        for line in f:
            s = line.strip()
            if s.startswith("facet normal"):
                parts = s.split()
                normal = (float(parts[2]), float(parts[3]), float(parts[4]))
                verts = []
            elif s.startswith("vertex"):
                parts = s.split()
                verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            elif s.startswith("endfacet"):
                if len(verts) == 3:
                    tris.append((normal, verts[0], verts[1], verts[2]))
    return tris


def _read_binary_stl_triangles(path: str):
    tris = []
    with open(path, "rb") as f:
        f.read(80)  # header (ignored)
        (ntri,) = struct.unpack("<I", f.read(4))
        for _ in range(ntri):
            rec = f.read(50)
            if len(rec) < 50:
                break
            vals = struct.unpack("<12fH", rec)
            normal = (vals[0], vals[1], vals[2])
            v1 = (vals[3], vals[4], vals[5])
            v2 = (vals[6], vals[7], vals[8])
            v3 = (vals[9], vals[10], vals[11])
            tris.append((normal, v1, v2, v3))
    return tris


def read_stl_triangles(path: str) -> list:
    """Return all triangles in the STL at `path` as (normal, v1, v2, v3) tuples,
    each element a 3-tuple of floats. Supports both ASCII and binary STL."""
    if _is_ascii_stl(path):
        return _read_ascii_stl_triangles(path)
    return _read_binary_stl_triangles(path)


def write_ascii_stl(path: str, triangles: list, name: str = "model"):
    """Write `triangles` (list of (normal, v1, v2, v3)) as an ASCII STL."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(f"solid {name}\n")
        for n, p1, p2, p3 in triangles:
            f.write(f"  facet normal {n[0]} {n[1]} {n[2]}\n    outer loop\n")
            for p in (p1, p2, p3):
                f.write(f"      vertex {p[0]} {p[1]} {p[2]}\n")
            f.write("    endloop\n  endfacet\n")
        f.write(f"endsolid {name}\n")


def _read_binary_stl_bbox(path: str) -> dict:
    xmin = ymin = zmin = math.inf
    xmax = ymax = zmax = -math.inf
    with open(path, "rb") as f:
        f.read(80)  # header (ignored)
        (ntri,) = struct.unpack("<I", f.read(4))
        for _ in range(ntri):
            rec = f.read(50)
            if len(rec) < 50:
                break
            # 12 floats: normal(3) + v1(3) + v2(3) + v3(3), then uint16 attr
            vals = struct.unpack("<12fH", rec)
            for i in range(3):  # 3 vertices, skip the leading normal
                x, y, z = vals[3 + 3 * i], vals[4 + 3 * i], vals[5 + 3 * i]
                xmin, xmax = min(xmin, x), max(xmax, x)
                ymin, ymax = min(ymin, y), max(ymax, y)
                zmin, zmax = min(zmin, z), max(zmax, z)
    if xmin is math.inf:
        raise ValueError(f"no triangles found in binary STL: {path}")
    return {"min": [xmin, ymin, zmin], "max": [xmax, ymax, zmax]}


# ──────────────────────────────────────────────────────────────────────────────
# snappyHexMesh case generation
# ──────────────────────────────────────────────────────────────────────────────

def generate_snappy_case(
    case_dir: str,
    stl_path: str,
    rpm: float,
    temp_c: float = 20.0,
    fluid: str = "air",
    layers: bool = True,
    scale: float | None = None,
) -> dict:
    """Generate a complete snappyHexMesh + simpleFoam/MRF case around `stl_path`.

    OpenFOAM works in SI units (meters), but CAD tools frequently export STL
    files in millimeters. When `scale` is not given explicitly, it is
    auto-detected from the raw bounding-box diagonal: if the diagonal is
    implausibly large for a real-world fan (> 10 "units"), the STL is assumed
    to be in millimeters and scaled by 0.001; otherwise scale is 1.0 (already
    meters). The scale is applied both to all derived chamber/MRF/topoSet
    dimensions AND to the STL geometry physically written to
    `constant/triSurface/model.stl`, since snappyHexMesh meshes around the
    STL's actual coordinates.

    Returns the `meta` dict (also written to `case_dir/meta.json`).
    """
    props = fluid_properties(fluid, temp_c)
    rho, mu, nu = props["rho"], props["mu"], props["nu"]

    raw_bbox = read_stl_bbox(stl_path)
    rxmin, rymin, rzmin = raw_bbox["min"]
    rxmax, rymax, rzmax = raw_bbox["max"]
    diag = math.sqrt((rxmax - rxmin) ** 2 + (rymax - rymin) ** 2 + (rzmax - rzmin) ** 2)
    scale = scale if scale is not None else (0.001 if diag > 10 else 1.0)

    # Scale the bbox immediately so all downstream math (chamber, MRF,
    # topoSet, cylinder radius/endpoints) is automatically in meters.
    bbox = {
        "min": [c * scale for c in raw_bbox["min"]],
        "max": [c * scale for c in raw_bbox["max"]],
    }
    xmin, ymin, zmin = bbox["min"]
    xmax, ymax, zmax = bbox["max"]

    # Transverse extent (max of X/Y span) and axial (Z) extent.
    W = max(xmax - xmin, ymax - ymin)
    if W <= 0:
        W = 1e-3
    H = zmax - zmin
    if H <= 0:
        H = 1e-3

    R_fan = W / 2.0
    z_mid = (zmin + zmax) / 2.0

    omega_rads = rpm * math.pi / 30.0

    # ── Rule 1: background chamber ────────────────────────────────────────
    H_pad = max(H, W)
    half_xy = 1.6 * W
    z_lo = zmin - 1.5 * H_pad   # outlet end (bottom)
    z_hi = zmax + 1.0 * H_pad   # inlet end (top)

    cs0 = W / 12.0
    if cs0 <= 0:
        cs0 = 1e-3
    nx = max(6, round((2 * half_xy) / cs0))
    ny = nx
    nz = max(6, round((z_hi - z_lo) / cs0))

    U_seed = max(0.1, min(5.0, R_fan * abs(omega_rads) * 0.15 + 0.5))

    _write_scaled_stl(stl_path, os.path.join(case_dir, "constant", "triSurface", "model.stl"), scale)
    _write_block_mesh_dict(case_dir, half_xy, z_lo, z_hi, nx, ny, nz)
    _write_surface_feature_extract_dict(case_dir)

    # location in open air: on the vertical axis, safely above the STL top
    # face but still well inside the background chamber.
    z_loc = zmax + 0.3 * H_pad
    refine = (3, 4) if layers else (2, 2)
    _write_snappy_hex_mesh_dict(case_dir, refine, layers, z_loc)

    _write_topo_set_dict(case_dir, z_lo, z_hi, R_fan)
    _write_mrf_properties(case_dir, omega_rads, z_mid)
    _write_transport_properties(case_dir, nu)
    _write_turbulence_properties(case_dir)
    _write_zero_fields(case_dir, U_seed)
    _write_fv_schemes(case_dir)
    _write_fv_solution(case_dir)
    _write_control_dict(case_dir, z_mid)
    _write_decompose_par_dict(case_dir)

    meta = {
        "rho": rho,
        "mu": mu,
        "omega": omega_rads,
        "axis": [0, 0, 1],
        "bbox": bbox,
        "R_fan": R_fan,
        "z_mid": z_mid,
        "U_seed": U_seed,
        "fluid": fluid,
        "temp_c": temp_c,
        "scale": scale,
    }
    _w(os.path.join(case_dir, "meta.json"), json.dumps(meta, indent=2))
    return meta


# ──────────────────────────────────────────────────────────────────────────────
# Individual file writers
# ──────────────────────────────────────────────────────────────────────────────

def _write_scaled_stl(src_path: str, dst_path: str, scale: float):
    """Read all triangles from `src_path` (ascii or binary), multiply every
    vertex coordinate by `scale`, and write the result as an ASCII STL to
    `dst_path`. snappyHexMesh meshes around the STL's actual coordinates, so
    the geometry must be physically scaled — not just the derived metadata."""
    triangles = read_stl_triangles(src_path)
    scaled = [
        (n, tuple(c * scale for c in v1), tuple(c * scale for c in v2), tuple(c * scale for c in v3))
        for n, v1, v2, v3 in triangles
    ]
    write_ascii_stl(dst_path, scaled, name="model")


def _write_block_mesh_dict(case_dir, half_xy, z_lo, z_hi, nx, ny, nz):
    hw = half_xy

    def v(x, y, z):
        return f"    ({x:.6f} {y:.6f} {z:.6f})"

    vertices = [
        v(-hw, -hw, z_lo),  # 0
        v(hw, -hw, z_lo),   # 1
        v(hw, hw, z_lo),    # 2
        v(-hw, hw, z_lo),   # 3
        v(-hw, -hw, z_hi),  # 4
        v(hw, -hw, z_hi),   # 5
        v(hw, hw, z_hi),    # 6
        v(-hw, hw, z_hi),   # 7
    ]
    verts_str = "\n".join(vertices)

    content = _hdr("dictionary", "blockMeshDict", "constant/polyMesh") + f"""
scale   1;

vertices
(
{verts_str}
);

blocks
(
    // Single background chamber block: (localX localY localZ) cell counts.
    // outlet at z_lo (bottom, min Z), inlet at z_hi (top, max Z).
    hex (0 1 2 3 4 5 6 7) ({nx} {ny} {nz}) simpleGrading (1 1 1)
);

boundary
(
    outlet
    {{
        type patch;
        faces ((0 3 2 1));
    }}
    inlet
    {{
        type patch;
        faces ((4 5 6 7));
    }}
    walls
    {{
        type wall;
        faces
        (
            (0 1 5 4) (1 2 6 5) (2 3 7 6) (3 0 4 7)
        );
    }}
);
"""
    _w(os.path.join(case_dir, "system", "blockMeshDict"), content)


def _write_surface_feature_extract_dict(case_dir):
    content = _hdr("dictionary", "surfaceFeatureExtractDict", "system") + """
model.stl
{
    extractionMethod    extractFromSurface;
    extractFromSurfaceCoeffs
    {
        includedAngle   150;
    }
    writeObj            no;
}
"""
    _w(os.path.join(case_dir, "system", "surfaceFeatureExtractDict"), content)


def _write_snappy_hex_mesh_dict(case_dir, refine, layers, z_loc):
    layers_str = "true" if layers else "false"
    level_str = f"({refine[0]} {refine[1]})"

    layers_controls = ""
    if layers:
        layers_controls = """
addLayersControls
{
    relativeSizes       true;
    layers
    {
        model
        {
            nSurfaceLayers  3;
        }
    }
    expansionRatio          1.2;
    finalLayerThickness     0.4;
    minThickness            0.1;
    nGrow                   0;
    featureAngle            130;
    nRelaxIter              3;
    nSmoothSurfaceNormals   1;
    nSmoothNormals          3;
    nSmoothThickness        10;
    maxFaceThicknessRatio   0.5;
    maxThicknessToMedialRatio 0.3;
    minMedialAxisAngle      90;
    nBufferCellsNoExtrude   0;
    nLayerIter              50;
}
"""
    else:
        layers_controls = """
addLayersControls
{
    relativeSizes       true;
    layers              {}
    expansionRatio          1.2;
    finalLayerThickness     0.4;
    minThickness            0.1;
    nGrow                   0;
    featureAngle            130;
    nRelaxIter              3;
    nSmoothSurfaceNormals   1;
    nSmoothNormals          3;
    nSmoothThickness        10;
    maxFaceThicknessRatio   0.5;
    maxThicknessToMedialRatio 0.3;
    minMedialAxisAngle      90;
    nBufferCellsNoExtrude   0;
    nLayerIter              50;
}
"""

    content = _hdr("dictionary", "snappyHexMeshDict", "system") + f"""
castellatedMesh    true;
snap               true;
addLayers          {layers_str};

geometry
{{
    model.stl
    {{
        type    triSurfaceMesh;
        name    model;
    }}
}}

castellatedMeshControls
{{
    maxLocalCells           1000000;
    maxGlobalCells          4000000;
    minRefinementCells      10;
    maxLoadUnbalance        0.10;
    nCellsBetweenLevels     3;

    features
    (
        {{
            file    "model.eMesh";
            level   {refine[1]};
        }}
    );

    refinementSurfaces
    {{
        model
        {{
            level   {level_str};
        }}
    }}

    resolveFeatureAngle     30;

    refinementRegions
    {{
    }}

    locationInMesh          ({0:.6f} {0:.6f} {z_loc:.6f});
    allowFreeStandingZoneFaces true;
}}

snapControls
{{
    nSmoothPatch            3;
    tolerance               2.0;
    nSolveIter              30;
    nRelaxIter              5;

    nFeatureSnapIter        10;
    implicitFeatureSnap     false;
    explicitFeatureSnap     true;
    multiRegionFeatureSnap  false;
}}
{layers_controls}
meshQualityControls
{{
    maxNonOrtho             65;
    maxBoundarySkewness     20;
    maxInternalSkewness     4;
    maxConcave              80;
    minVol                  1e-13;
    minTetQuality           1e-30;
    minArea                 -1;
    minTwist                0.02;
    minDeterminant          0.001;
    minFaceWeight           0.02;
    minVolRatio             0.01;
    minTriangleTwist        -1;

    nSmoothScale            4;
    errorReduction          0.75;
}}

mergeTolerance    1e-6;
debug             0;
"""
    _w(os.path.join(case_dir, "system", "snappyHexMeshDict"), content)


def _write_topo_set_dict(case_dir, z_lo, z_hi, R_fan):
    r_zone = 1.05 * R_fan
    content = _hdr("dictionary", "topoSetDict", "system") + f"""
actions
(
    {{
        name    fanZone;
        type    cellSet;
        action  new;
        source  cylinderToCell;
        p1      (0 0 {z_lo:.6f});
        p2      (0 0 {z_hi:.6f});
        radius  {r_zone:.6f};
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
    _w(os.path.join(case_dir, "system", "topoSetDict"), content)


def _write_mrf_properties(case_dir, omega_rads, z_mid):
    content = _hdr("dictionary", "MRFProperties", "constant") + f"""
MRF1
{{
    cellZone            fanZone;
    active              true;
    nonRotatingPatches  (inlet outlet walls model);
    origin              (0 0 {z_mid:.6f});
    axis                (0 0 1);
    omega               {omega_rads:.6f};
}}
"""
    _w(os.path.join(case_dir, "constant", "MRFProperties"), content)


def _write_transport_properties(case_dir, nu):
    content = _hdr("dictionary", "transportProperties", "constant") + f"""
transportModel  Newtonian;
nu              {nu:.6e};
"""
    _w(os.path.join(case_dir, "constant", "transportProperties"), content)


def _write_turbulence_properties(case_dir):
    content = _hdr("dictionary", "turbulenceProperties", "constant") + """
simulationType  RAS;
RAS
{
    RASModel        kOmegaSST;
    turbulence      on;
    printCoeffs     on;
}
"""
    _w(os.path.join(case_dir, "constant", "turbulenceProperties"), content)


def _write_zero_fields(case_dir, U_seed):
    p_ref = 0.0

    # p — kinematic pressure (p/rho), dimensions [0 2 -2 0 0 0 0]. model uses
    # zeroGradient (no penetration handled via U noSlip).
    p_bc = (
        "    inlet\n    {\n        type    zeroGradient;\n    }\n"
        f"    outlet\n    {{\n        type    fixedValue;\n        value   uniform {p_ref};\n    }}\n"
        "    walls\n    {\n        type    zeroGradient;\n    }\n"
        "    model\n    {\n        type    zeroGradient;\n    }\n"
    )
    _w(os.path.join(case_dir, "0", "p"),
       f"{_hdr('volScalarField', 'p', '0')}\n"
       f"dimensions      [0 2 -2 0 0 0 0];\n"
       f"internalField   uniform {p_ref};\n"
       f"boundaryField\n{{\n{p_bc}}}\n")

    # U — axial seed pointing downward (from inlet at +Z toward outlet at -Z).
    U_bc = (
        f"    inlet\n    {{\n        type    fixedValue;\n        value   uniform (0 0 {-U_seed:.6f});\n    }}\n"
        "    outlet\n    {\n        type    zeroGradient;\n    }\n"
        "    walls\n    {\n        type    noSlip;\n    }\n"
        "    model\n    {\n        type    noSlip;\n    }\n"
    )
    _w(os.path.join(case_dir, "0", "U"),
       f"{_hdr('volVectorField', 'U', '0')}\n"
       f"dimensions      [0 1 -1 0 0 0 0];\n"
       f"internalField   uniform (0 0 {-U_seed:.6f});\n"
       f"boundaryField\n{{\n{U_bc}}}\n")

    # Turbulence inlet quantities (5% intensity, chamber-scale length).
    I_in = 0.05
    L_turb = 0.07 * max(U_seed, 1e-3)
    k_in = 1.5 * (I_in * U_seed) ** 2
    omega_in = math.sqrt(max(k_in, 1e-12)) / (0.09 ** 0.25 * max(L_turb, 1e-6))
    nut_in = k_in / max(omega_in, 1e-8)

    k_bc = (
        f"    inlet\n    {{\n        type    fixedValue;\n        value   uniform {k_in:.6e};\n    }}\n"
        "    outlet\n    {\n        type    zeroGradient;\n    }\n"
        f"    walls\n    {{\n        type    kqRWallFunction;\n        value   uniform {k_in:.6e};\n    }}\n"
        f"    model\n    {{\n        type    kqRWallFunction;\n        value   uniform {k_in:.6e};\n    }}\n"
    )
    _w(os.path.join(case_dir, "0", "k"),
       f"{_hdr('volScalarField', 'k', '0')}\n"
       f"dimensions      [0 2 -2 0 0 0 0];\n"
       f"internalField   uniform {k_in:.6e};\n"
       f"boundaryField\n{{\n{k_bc}}}\n")

    om_bc = (
        f"    inlet\n    {{\n        type    fixedValue;\n        value   uniform {omega_in:.4f};\n    }}\n"
        "    outlet\n    {\n        type    zeroGradient;\n    }\n"
        f"    walls\n    {{\n        type    omegaWallFunction;\n        value   uniform {omega_in:.4f};\n    }}\n"
        f"    model\n    {{\n        type    omegaWallFunction;\n        value   uniform {omega_in:.4f};\n    }}\n"
    )
    _w(os.path.join(case_dir, "0", "omega"),
       f"{_hdr('volScalarField', 'omega', '0')}\n"
       f"dimensions      [0 0 -1 0 0 0 0];\n"
       f"internalField   uniform {omega_in:.4f};\n"
       f"boundaryField\n{{\n{om_bc}}}\n")

    nut_bc = (
        f"    inlet\n    {{\n        type    calculated;\n        value   uniform {nut_in:.6e};\n    }}\n"
        "    outlet\n    {\n        type    calculated;\n        value   uniform 0;\n    }\n"
        "    walls\n    {\n        type    nutkWallFunction;\n        value   uniform 0;\n    }\n"
        "    model\n    {\n        type    nutkWallFunction;\n        value   uniform 0;\n    }\n"
    )
    _w(os.path.join(case_dir, "0", "nut"),
       f"{_hdr('volScalarField', 'nut', '0')}\n"
       f"dimensions      [0 2 -1 0 0 0 0];\n"
       f"internalField   uniform {nut_in:.6e};\n"
       f"boundaryField\n{{\n{nut_bc}}}\n")


def _write_fv_schemes(case_dir):
    content = _hdr("dictionary", "fvSchemes", "system") + """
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
    _w(os.path.join(case_dir, "system", "fvSchemes"), content)


def _write_fv_solution(case_dir):
    content = _hdr("dictionary", "fvSolution", "system") + """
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
    _w(os.path.join(case_dir, "system", "fvSolution"), content)


def _write_control_dict(case_dir, z_mid):
    content = _hdr("dictionary", "controlDict", "system") + f"""
application     simpleFoam;

startFrom       startTime;
startTime       0;
stopAt          endTime;
endTime         500;

deltaT          1;

writeControl    timeStep;
writeInterval   100;
purgeWrite      3;

writePrecision  8;
writeFormat     ascii;

runTimeModifiable yes;

functions
{{
    forces
    {{
        type            forces;
        libs            (forces);
        patches         (model);
        CofR            (0 0 {z_mid:.6f});
        rho             rhoInf;
        rhoInf          1;
        log             true;
        writeControl    timeStep;
        writeInterval   100;
    }}
    pressureDrop_in
    {{
        type            surfaceFieldValue;
        libs            (fieldFunctionObjects);
        fields          (p);
        operation       areaAverage;
        regionType      patch;
        name            inlet;
        writeFields     false;
        log             true;
    }}
    pressureDrop_out
    {{
        type            surfaceFieldValue;
        libs            (fieldFunctionObjects);
        fields          (p);
        operation       areaAverage;
        regionType      patch;
        name            outlet;
        writeFields     false;
        log             true;
    }}
    fluxOut
    {{
        type            surfaceFieldValue;
        libs            (fieldFunctionObjects);
        fields          (phi);
        operation       sum;
        regionType      patch;
        name            outlet;
        writeFields     false;
        log             true;
    }}
    residuals
    {{
        type            residuals;
        libs            (utilityFunctionObjects);
        fields          (p U k omega);
    }}
}}
"""
    _w(os.path.join(case_dir, "system", "controlDict"), content)


def _write_decompose_par_dict(case_dir):
    content = _hdr("dictionary", "decomposeParDict", "system") + """
numberOfSubdomains  2;
method              scotch;
"""
    _w(os.path.join(case_dir, "system", "decomposeParDict"), content)
