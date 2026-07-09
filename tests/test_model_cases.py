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
        m20 = generate_snappy_case(os.path.join(d, "c20"), stl, 1200, 20.0, "air")
        m80 = generate_snappy_case(os.path.join(d, "c80"), stl, 1200, 80.0, "air")
        assert m80["rho"] < m20["rho"]


def test_binary_stl_bbox_supported():
    """Real uploads are often binary STL; the reader must handle both formats."""
    import struct
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "box_bin.stl")
        h = 0.05
        v = [(-h, -h, -h), (h, -h, -h), (h, h, -h), (-h, h, -h),
             (-h, -h, h), (h, -h, h), (h, h, h), (-h, h, h)]
        quads = [(0, 1, 2, 3, (0, 0, -1)), (4, 7, 6, 5, (0, 0, 1)),
                 (0, 4, 5, 1, (0, -1, 0)), (1, 5, 6, 2, (1, 0, 0)),
                 (2, 6, 7, 3, (0, 1, 0)), (3, 7, 4, 0, (-1, 0, 0))]
        tris = []
        for a, b, c, dd, n in quads:
            tris.append((v[a], v[b], v[c], n)); tris.append((v[a], v[c], v[dd], n))
        with open(stl, "wb") as f:
            f.write(b"\x00" * 80)
            f.write(struct.pack("<I", len(tris)))
            for p1, p2, p3, n in tris:
                f.write(struct.pack("<3f", *n))
                for p in (p1, p2, p3):
                    f.write(struct.pack("<3f", *p))
                f.write(struct.pack("<H", 0))
        case = os.path.join(d, "case")
        meta = generate_snappy_case(case, stl, rpm=1200, temp_c=20.0, fluid="air")
        assert meta["bbox"]["min"][0] < -0.04
        assert meta["bbox"]["max"][0] > 0.04
        assert os.path.exists(os.path.join(case, "constant/triSurface/model.stl"))


def test_meta_fields_present_and_locationinmesh_outside_box():
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "box.stl"); write_box_stl(stl, size=0.1)
        case = os.path.join(d, "case")
        meta = generate_snappy_case(case, stl, rpm=3000, temp_c=20.0, fluid="air")
        for k in ["rho", "mu", "omega", "axis", "bbox", "R_fan", "z_mid", "U_seed", "fluid", "temp_c"]:
            assert k in meta, k
        assert meta["axis"] == [0, 0, 1]
        # locationInMesh point must be above the box's top face (in open air)
        snappy = open(os.path.join(case, "system/snappyHexMeshDict")).read()
        import re
        m = re.search(r"locationInMesh\s*\(([-0-9.eE]+)\s+([-0-9.eE]+)\s+([-0-9.eE]+)\)", snappy)
        assert m is not None
        z_loc = float(m.group(3))
        z_max = meta["bbox"]["max"][2]
        assert z_loc > z_max  # strictly above the STL, i.e. in open air near inlet


def test_layers_false_uses_coarse_refinement_and_no_addlayers():
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "box.stl"); write_box_stl(stl, size=0.1)
        case = os.path.join(d, "case")
        generate_snappy_case(case, stl, rpm=1200, temp_c=20.0, fluid="air", layers=False)
        snappy = open(os.path.join(case, "system/snappyHexMeshDict")).read()
        import re
        m = re.search(r"addLayers\s+(true|false);", snappy)
        assert m is not None and m.group(1) == "false"
        assert "(2 2)" in snappy


def test_controldict_has_forces_and_surfacefieldvalue_functions():
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "box.stl"); write_box_stl(stl, size=0.1)
        case = os.path.join(d, "case")
        generate_snappy_case(case, stl, rpm=1200, temp_c=20.0, fluid="air")
        ctrl = open(os.path.join(case, "system/controlDict")).read()
        assert "application     simpleFoam;" in ctrl
        assert "forces" in ctrl
        assert "surfaceFieldValue" in ctrl
        assert "inlet" in ctrl and "outlet" in ctrl


def test_mm_stl_is_autoscaled_to_meters():
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "big.stl"); write_box_stl(stl, size=300)  # 300 "mm"
        m = generate_snappy_case(os.path.join(d, "c"), stl, 1200, 20.0, "air")
        assert m["scale"] == 0.001
        assert m["R_fan"] < 1.0     # scaled into meters


def test_written_stl_is_physically_scaled():
    """The written constant/triSurface/model.stl must have scaled coordinates,
    not just the meta dict — snappyHexMesh meshes around the STL's actual
    coordinates, so a naive copy would produce a physically broken case."""
    from of_model_cases import read_stl_bbox
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "big.stl"); write_box_stl(stl, size=300)
        case = os.path.join(d, "case")
        generate_snappy_case(case, stl, rpm=1200, temp_c=20.0, fluid="air")
        written = read_stl_bbox(os.path.join(case, "constant/triSurface/model.stl"))
        extent = written["max"][0] - written["min"][0]
        assert abs(extent - 0.3) < 1e-6  # 300mm * 0.001 = 0.3 m, not 300


def test_decomposepardict_and_mrf_nonrotating_patches():
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "box.stl"); write_box_stl(stl, size=0.1)
        case = os.path.join(d, "case")
        generate_snappy_case(case, stl, rpm=1200, temp_c=20.0, fluid="air")
        decomp = open(os.path.join(case, "system/decomposeParDict")).read()
        assert "numberOfSubdomains" in decomp and "scotch" in decomp
        mrf = open(os.path.join(case, "constant/MRFProperties")).read()
        assert "fanZone" in mrf
        assert "nonRotatingPatches" in mrf
        assert "inlet" in mrf and "outlet" in mrf and "walls" in mrf and "model" in mrf
