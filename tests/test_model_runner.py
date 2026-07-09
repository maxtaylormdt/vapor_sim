import os
import tempfile

import pytest

from of_model_cases import generate_snappy_case
from of_model_runner import run_model_case, parse_model_results
from tests.fixtures.make_test_stl import write_box_stl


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
