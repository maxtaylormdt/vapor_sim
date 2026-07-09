import math
from of_fluids import air_properties, fluid_properties, FLUIDS

def test_air_density_drops_with_temperature():
    cold = air_properties(0.0)
    hot  = air_properties(80.0)
    assert cold["rho"] > hot["rho"]           # hotter air is less dense
    assert math.isclose(cold["rho"], 1.293, rel_tol=0.02)   # ~1.29 kg/m3 at 0 C
    assert hot["mu"] > cold["mu"]             # viscosity rises with T (Sutherland)
    assert math.isclose(air_properties(20.0)["nu"],
                        air_properties(20.0)["mu"]/air_properties(20.0)["rho"], rel_tol=1e-9)

def test_fluid_properties_dispatch():
    assert "rho" in fluid_properties("air", 20.0)
    assert set(FLUIDS) >= {"air", "r134a_vap", "r410a_vap"}

def test_refrigerant_density_scales_and_mu_constant():
    cold = fluid_properties("r134a_vap", 0.0)
    hot  = fluid_properties("r134a_vap", 40.0)
    assert cold["rho"] > hot["rho"]      # ideal-gas scaling
    assert cold["mu"] == hot["mu"]       # constant DB viscosity
