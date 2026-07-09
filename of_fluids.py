"""Fluid database + temperature-dependent air properties (ideal gas + Sutherland)."""

FLUIDS = {
    "air":       {"name": "Air",              "rho": 1.204, "mu": 1.825e-5, "R": 287.0},
    "r134a_vap": {"name": "R-134a Vapour",    "rho": 14.43, "mu": 1.08e-5,  "R": 81.49, "T_ref": 278.15},
    "r410a_vap": {"name": "R-410A Vapour",    "rho": 35.6,  "mu": 1.26e-5,  "R": 54.2,  "T_ref": 278.15},
}

# Sutherland constants for air
_MU_REF = 1.716e-5      # Pa*s at T_REF
_T_REF  = 273.15        # K
_S      = 110.4         # K
_R_AIR  = 287.05        # J/(kg*K)

def air_properties(temp_c: float, p_pa: float = 101325.0) -> dict:
    T = temp_c + 273.15
    rho = p_pa / (_R_AIR * T)
    mu  = _MU_REF * (T / _T_REF) ** 1.5 * (_T_REF + _S) / (T + _S)
    return {"rho": rho, "mu": mu, "nu": mu / rho}

def fluid_properties(fluid: str, temp_c: float, p_pa: float = 101325.0) -> dict:
    if fluid == "air":
        return air_properties(temp_c, p_pa)
    f = FLUIDS.get(fluid, FLUIDS["air"])
    T = temp_c + 273.15
    if "T_ref" not in f:
        raise ValueError(f"fluid '{fluid}' is missing required 'T_ref'")
    T_ref = f["T_ref"]
    rho = f["rho"] * (T_ref / T)      # ideal-gas density scaling from DB reference
    # Refrigerant vapours use constant DB viscosity (no Sutherland model).
    mu  = f["mu"]
    return {"rho": rho, "mu": mu, "nu": mu / rho}
