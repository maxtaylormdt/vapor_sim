import os
import tempfile

import pytest

from of_model_cases import generate_snappy_case
from of_model_runner import (
    run_model_case,
    parse_model_results,
    _read_last_dat_row,
    _read_forces_moment_z,
    _read_dat_value_series,
)
from tests.fixtures.make_test_stl import write_box_stl


# Real OpenFOAM 2406 moment.dat sample, captured by running the actual
# snappyHexMesh+simpleFoam pipeline (forces function object) on the box
# fixture in the container (see task-7-report.md "Fix pass" section):
#
#   # Moment
#   # CofR          : (0.00000000e+00 0.00000000e+00 0.00000000e+00)
#   #
#   # Time          	total_x total_y total_z	pressure_x pressure_y pressure_z	viscous_x viscous_y viscous_z
#   100              -1.76249735e-06 -2.76991415e-06 -7.35604410e-05 -1.47187219e-06 -2.79696788e-06 -7.61006488e-05 -2.90625159e-07 2.70537243e-08 2.54020776e-06
#
# i.e. NOT parenthesised vector groups — plain space-separated scalars,
# with the first post-Time triplet being the TOTAL moment (Mx, My, Mz).
REAL_MOMENT_DAT_HEADER = (
    "# Moment        \n"
    "# CofR          : (0.00000000e+00 0.00000000e+00 0.00000000e+00)\n"
    "#\n"
    "# Time          \ttotal_x total_y total_z\tpressure_x pressure_y pressure_z\tviscous_x viscous_y viscous_z\n"
)
REAL_MOMENT_DAT_ROW = (
    "100              -1.76249735e-06 -2.76991415e-06 -7.35604410e-05 "
    "-1.47187219e-06 -2.79696788e-06 -7.61006488e-05 "
    "-2.90625159e-07 2.70537243e-08 2.54020776e-06\n"
)

# A synthetic row using the PARENTHESISED vector form some OpenFOAM
# configurations write, to prove the parser is robust to both formats.
PARENTHESIZED_MOMENT_DAT_ROW = (
    "0.1  (0 0 1.234)  (0 0 1.1)  (0 0 0.134)\n"
)


def test_moment_dat_parsing():
    """Defect 1/2 regression: parsing must not crash on parenthesised vector
    tokens, and must extract the correct total Mz (first post-Time triplet's
    z-component), per the confirmed real OF 2406 moment.dat layout."""
    with tempfile.TemporaryDirectory() as d:
        case_dir = os.path.join(d, "case")
        dat_dir = os.path.join(case_dir, "postProcessing", "forces", "0")
        os.makedirs(dat_dir)
        with open(os.path.join(dat_dir, "moment.dat"), "w") as f:
            f.write(REAL_MOMENT_DAT_HEADER)
            f.write(REAL_MOMENT_DAT_ROW)

        row = _read_last_dat_row(os.path.join(dat_dir, "moment.dat"))
        assert row == pytest.approx(
            [100, -1.76249735e-06, -2.76991415e-06, -7.35604410e-05,
             -1.47187219e-06, -2.79696788e-06, -7.61006488e-05,
             -2.90625159e-07, 2.70537243e-08, 2.54020776e-06]
        )

        Mz = _read_forces_moment_z(case_dir)
        assert Mz == pytest.approx(-7.35604410e-05)


def test_moment_dat_parsing_parenthesized_vectors_no_crash():
    """The parser must also not crash on parenthesised vector groups (an
    alternate format some OpenFOAM configs use) and must still extract the
    correct total Mz (z-component of the first vector group)."""
    with tempfile.TemporaryDirectory() as d:
        case_dir = os.path.join(d, "case")
        dat_dir = os.path.join(case_dir, "postProcessing", "forces", "0")
        os.makedirs(dat_dir)
        with open(os.path.join(dat_dir, "moment.dat"), "w") as f:
            f.write("# Moment\n")
            f.write(PARENTHESIZED_MOMENT_DAT_ROW)

        row = _read_last_dat_row(os.path.join(dat_dir, "moment.dat"))
        assert row == pytest.approx([0.1, 0, 0, 1.234, 0, 0, 1.1, 0, 0, 0.134])

        Mz = _read_forces_moment_z(case_dir)
        assert Mz == pytest.approx(1.234)


# Real OpenFOAM 2406 surfaceFieldValue.dat sample, captured by running the
# actual snappyHexMesh+simpleFoam pipeline (pressureDrop_in / pressureDrop_out
# / fluxOut function objects, controlDict in of_model_cases.py) on the box
# fixture in the container (see task-7-report.md "Final-review fix wave"
# section):
#
#   # Region type : patch inlet
#   # Faces         : 1444
#   # Area          : 1.02400000e-01
#   # Scale factor  : 1.00000000e+00
#   # Time          	areaAverage(p)
#   500             	2.75959263e-01
#
# i.e. two whitespace/tab-separated columns per data row — Time, then the
# single scalar value column (areaAverage(p) or sum(phi)) — NOT the string
# "areaAverage(p) = ..." that the old (broken) regex searched for anywhere
# in the file/log. This is the FIX 1 regression test: it would have caught
# the bug where dP_Pa/Q_m3s always parsed to 0.
REAL_SURFACE_FIELD_VALUE_DAT_HEADER = (
    "# Region type : patch inlet\n"
    "# Faces         : 1444\n"
    "# Area          : 1.02400000e-01\n"
    "# Scale factor  : 1.00000000e+00\n"
    "# Time          \tareaAverage(p)\n"
)
REAL_SURFACE_FIELD_VALUE_DAT_ROW = "500             \t2.75959263e-01\n"


def test_surface_field_value_dat_parsing_real_format():
    """FIX 1 regression: parse a real-format surfaceFieldValue.dat (the
    pressureDrop_in/out and fluxOut function-object output) and assert the
    KNOWN non-zero value is returned — not the 0-fallback that the old,
    wrong `areaAverage(p)\\s*=\\s*(...)` / `sum(phi)\\s*=\\s*(...)` regexes
    produced (they never matched this real file/log format)."""
    with tempfile.TemporaryDirectory() as d:
        dat_dir = os.path.join(d, "postProcessing", "pressureDrop_in", "0")
        os.makedirs(dat_dir)
        dat_path = os.path.join(dat_dir, "surfaceFieldValue.dat")
        with open(dat_path, "w") as f:
            f.write(REAL_SURFACE_FIELD_VALUE_DAT_HEADER)
            f.write(REAL_SURFACE_FIELD_VALUE_DAT_ROW)

        series = _read_dat_value_series(dat_path)
        assert series == pytest.approx([2.75959263e-01])
        assert series[-1] != 0.0


def test_parse_model_results_uses_dat_not_zero_fallback():
    """FIX 1 end-to-end regression: build a minimal case_dir with the real
    postProcessing/<name>/<time>/surfaceFieldValue.dat layout for
    pressureDrop_in, pressureDrop_out, and fluxOut (plus a bare time
    directory so parse_model_results doesn't early-return), and assert
    dP_Pa and Q_m3s come out clearly non-zero and match the known fixture
    values, with no "Could not find areaAverage(p)/sum(phi)" warnings."""
    with tempfile.TemporaryDirectory() as d:
        case_dir = os.path.join(d, "case")
        os.makedirs(case_dir)

        # bare latest-time dir so _latest_time_dir() succeeds (no p/U fields
        # needed for this test — fields_2d is allowed to be None)
        os.makedirs(os.path.join(case_dir, "500"))

        def _write_dat(name, header_field, value):
            dat_dir = os.path.join(case_dir, "postProcessing", name, "0")
            os.makedirs(dat_dir)
            with open(os.path.join(dat_dir, "surfaceFieldValue.dat"), "w") as f:
                f.write(
                    "# Region type : patch x\n"
                    "# Faces         : 1444\n"
                    "# Area          : 1.02400000e-01\n"
                    "# Scale factor  : 1.00000000e+00\n"
                    f"# Time          \t{header_field}\n"
                    f"500             \t{value:.8e}\n"
                )

        # Known non-zero fixture values, distinct so dP_Pa is unambiguous.
        p_in_val = 2.75959263e-01
        p_out_val = 5.0  # clearly non-zero, unlike the real sealed-box case
        phi_val = 1.47708585e-01

        _write_dat("pressureDrop_in", "areaAverage(p)", p_in_val)
        _write_dat("pressureDrop_out", "areaAverage(p)", p_out_val)
        _write_dat("fluxOut", "sum(phi)", phi_val)

        meta = {"rho": 1.204, "mu": 1.8e-5, "omega": 100.0, "R_fan": 0.1,
                 "z_mid": 0.0}
        with open(os.path.join(case_dir, "meta.json"), "w") as f:
            import json
            json.dump(meta, f)

        res = parse_model_results(case_dir)

        assert not any("areaAverage(p)" in w for w in res["warnings"])
        assert not any("sum(phi)" in w for w in res["warnings"])

        # parse_model_results() rounds dP_Pa to 3 decimals / Q_m3s to 6, so
        # compare with an absolute tolerance that accounts for that rounding.
        expected_dP = 1.204 * (p_out_val - p_in_val)
        assert res["dP_Pa"] == pytest.approx(expected_dP, abs=1e-3)
        assert res["dP_Pa"] != 0.0

        assert res["Q_m3s"] == pytest.approx(phi_val, abs=1e-6)
        assert res["Q_m3s"] != 0.0


@pytest.mark.slow
def test_pipeline_runs_on_box_stl():
    with tempfile.TemporaryDirectory() as d:
        stl = os.path.join(d, "box.stl")
        write_box_stl(stl, size=0.1)
        case = os.path.join(d, "case")
        generate_snappy_case(case, stl, rpm=1200, temp_c=20.0, fluid="air", layers=False)
        run_model_case(case, cores=2, layers=False)
        res = parse_model_results(case)
        assert res["source"].startswith("simpleFoam")
        assert res["Q_m3s"] >= 0.0
        assert "torque_Nm" in res
        import math
        assert math.isfinite(res["torque_Nm"])
        assert res["fields_2d"] is None or isinstance(res["fields_2d"], dict)
