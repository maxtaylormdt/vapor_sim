# Vapor Simulator

A browser-based computational fluid dynamics simulator with 3D visualization. Built for studying vapor flow, phase transitions, and centrifugal fan dynamics — combining real physics with SolidWorks-inspired visuals.

---

## Run it on your own PC (standalone)

1. Install **Docker Desktop** once: https://www.docker.com/products/docker-desktop/ — open it and let it finish starting.
2. Download this project (green **Code → Download ZIP** on GitHub, then unzip; or `git clone`).
3. Open the `vapor_sim` folder and:
   - **Windows:** double-click **`run.bat`**
   - **Mac/Linux:** double-click **`run.sh`** (or run `./run.sh` in a terminal)
4. Your browser opens to the app. Upload a fan `.STL`, set RPM and air temperature, click **RUN CFD**.

The first launch downloads OpenFOAM (a few minutes). Later launches are fast.
STL tips: export in **millimeters or meters**, make it **watertight** (no holes),
and orient the fan so its spin axis points **up/down**.

---

## What This Is

A single-page web app that runs a full fluid simulation in the browser and optionally offloads to OpenFOAM on the server. Think of it as an interactive CFD sandbox: you can draw walls, place heat sources, import 3D models, spin a virtual fan, and watch vapor move, condense, and flow in real time.

**The vision:** drop any 3D model (OBJ/STL) into the middle of a large open room, spin a fan, and visualize how airflow and vapor move around it — like SolidWorks Flow Simulation but interactive and live.

---

## Physics Engine

### 2D Lattice Boltzmann (LBM)
- **D2Q9 BGK** — 9-velocity 2D lattice with Bhatnagar-Gross-Krook collision. Grid: 200 × 120 cells.
- **Zou-He boundary conditions** — velocity inlet (west), pressure/density outlet (east).
- **Periodic Y boundaries** — top and bottom wrap around; fluid is in a tall open-ended channel, not a box.
- **Shan-Chen pseudo-potential** — non-ideal equation of state enables phase separation (vapor ↔ liquid). Interaction strength G adjustable via slider.
- **Guo forcing scheme** — body forces (buoyancy, fan centrifugal) applied correctly through the equilibrium.
- **D2Q5 thermal LBM** — separate 5-velocity lattice tracks temperature. Coupled to density via buoyancy. Anti-bounce-back Dirichlet BCs at hot/cold wall nodes.
- **Condensate tracking** — vapor exceeding saturation density condenses; droplets drain downward; latent heat released back into thermal field.

### Fan Model
- Fan axis = Y (vertical); disk in the XZ plane.
- **LBM body force:** tangential blade drag + radial centrifugal component via `applyFanBC()` each step.
- Tip speed: `Utip = min(0.12, RPM/30000)` LBM units → maps to `min(18, RPM×0.005)` m/s physical.
- CW/CCW direction toggle; RPM 0–3600 slider.

### 3D Visualization (Three.js r160)
- Wireframe room cube (4.0 × 3.2 × 3.2 world units) — the "big open room."
- **2000 volumetric particles** with Brownian motion + buoyancy + centrifugal fan force.
- Particles bounce off room walls with damped elastic reflection.
- Slow auto-rotate camera; drag to orbit, scroll to zoom.
- Imported model spins at the set RPM around the Y axis.
- Color encodes speed: dark blue (still) → cyan → yellow → white (fast).

### 2D Canvas
- Renders at 200×120 pixels, CSS bilinear-upscaled — smooth SolidWorks-style field gradients.
- **Colormaps:** density, velocity (blue→cyan→green→yellow→red), temperature, pressure, phase.
- **450 flow tracer particles** follow the LBM velocity field with periodic Y wrap; color-speed encoded.
- Velocity arrows overlaid on field.

---

## 3D Model Import

Drag-and-drop or file-picker for **.OBJ** and **.STL** (binary and ASCII). No CDN parsers — native JavaScript.

When a model is loaded:
1. It's scaled to fit ~1.25 world units on its largest dimension and centered at the origin.
2. **STAMP → SIM:** the XZ bird's-eye silhouette is triangle-rasterized onto the 200×120 LBM wall grid, so fluid actually flows around the object's 2D cross-section.
3. The 3D mesh renders in the Three.js scene with full lighting (5 directional lights).
4. WIRE / SOLID toggle; CLEAR MODEL button.

---

## Presets

| Preset | Description |
|---|---|
| **Open Room** | Default. Warm floor, cool ceiling, minimal inlet. Thermal stratification + buoyancy convection. No enclosing walls — periodic Y. |
| **Natural Convection** | Strong buoyancy (g=4.4×10⁻⁵), heated floor strip, cold ceiling. Near-zero forced inlet. |
| **Steam Condenser** | High-density vapor inlet hitting a cold wall, condensate drains. |
| **Flash Evaporator** | Left chamber: high-pressure liquid. Right chamber: low-pressure vapor. Narrow orifice between them — watch the phase transition. |
| **Pipe Flow** | Forced flow through a pipe with alternating heat/cool segments. |

---

## Drawing Tools

| Tool | What it does |
|---|---|
| Wall | Draw solid no-slip boundaries |
| Heat source | Draw red hot zones (adds energy to thermal field) |
| Cold sink | Draw blue cold zones (removes energy) |
| Vapor inject | Place vapor mass sources |
| Suction | Place mass sinks (negative density source) |
| Erase | Remove walls/sources. **Right-click also erases** anywhere. |

Brush size slider (1–12 cells).

---

## Sliders & Controls

- **Viscosity (τ):** relaxation time 0.52–2.50. Lower = less viscous, higher = more stable.
- **Base Temp (°C):** 10–100°C. Sets the temperature of vapor injection sources.
- **Buoyancy (g):** scales the thermal buoyancy body force.
- **SC Interaction (G):** Shan-Chen coupling strength (0 = ideal gas, 2+ = phase separation).
- **Inlet Velocity:** LBM units. Used by Zou-He west inlet BC.
- **RPM:** 0–3600. Controls fan spin speed and tip speed display.

---

## View Modes

2D canvas display:
- **Density** — fluid density field (blue=vacuum, red=compressed)
- **Velocity** — speed magnitude
- **Temperature** — thermal field
- **Pressure** — same as density field, re-normalized so ambient=midrange
- **Phase** — condensate overlay

Toggle **3D / 2D** to switch between Three.js scene and the LBM canvas. The simulation keeps running in background in either mode.

---

## Steam Calculator (side panel)

Calculates real steam properties at a given temperature and pressure:
- Saturation pressure (Magnus formula)
- Vapor density (ideal gas law with steam molecular weight)
- Dynamic viscosity (Sutherland approximation)
- Latent heat of vaporization
- Reynolds number (U=10 m/s, L=0.1 m reference)
- Phase diagram dot showing current operating point

---

## OpenFOAM Integration

The server can optionally run a full **OpenFOAM** CFD solve and pipe the results back to the browser:
- Exports current wall layout, heat sources, and operating parameters to an OF case.
- Runs `blockMesh` + `rhoPimpleFoam` (or similar) on the server.
- Results (U, p, T fields) streamed back and overlaid on the 2D canvas.
- One job at a time; progress bar shows solve stages.

---

## Architecture

```
vapor_sim.html          — everything: LBM engine, Three.js scene, UI, parsers (single file)
vapor_server.py         — FastAPI: serves the HTML, proxies OpenFOAM jobs, HTTP Basic Auth
of_cases.py             — generates OpenFOAM case directory from LBM parameters
of_runner.py            — runs blockMesh/solver in Docker, parses field output
Dockerfile              — containerizes the server; OpenFOAM installed separately
```

Deployed via Docker Compose as the `vapor-sim` service, exposed on `127.0.0.1:7888`, public via Cloudflare Tunnel.

---

## Key Constants

```javascript
NX = 200, NY = 120        // LBM grid
P_REF = 12.35 kPa         // reference pressure (sat. pressure at ~50°C)
RHO_REF = 0.0831 kg/m³    // reference density (steam at 50°C, 12.35 kPa)
U_REF = 15.0 m/s          // reference velocity (LBM u=0.1 → 15 m/s)
T_LO = 10°C, T_HI = 150°C // temperature normalization range
```

---

## Bug Fixes Applied (June 2026)

All of these were found and fixed during a full audit:

- **Shan-Chen Y boundary** — periodic neighbor wrap instead of ambient density fallback
- **Injection temperature** — `(baseTemp - 10) / 140` instead of `baseTemp / 140`
- **Condensate drain** — periodic Y wrap (`% NY`) instead of clamping to bottom row
- **Fan OFF toggle** — no longer incorrectly zeros vapor injection sources in fan zone
- **Right-click erase** — now works anywhere without switching tools
- **Pressure view** — ambient density now maps to midrange color, not dark blue
- **Tracer stagnation** — stagnant tracers hold position instead of aging out invisibly
- **U_IN reset** — RESET button correctly restores inlet velocity; natconv sets its own low value
- **Mach limiter** — threshold corrected to 0.0484 (exact 0.22²)
- **Variable shadowing** — `fanStr` renamed from `f` in 3D particle loop (was shadowing global LBM array)
- **Resize handler** — removed duplicate imgData creation
