import os
import tempfile

import pytest

from of_model_cases import generate_snappy_case
from of_model_runner import (
    run_model_case,
    parse_model_results,
    _read_last_dat_row,
    _read_forces_moment_z,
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
