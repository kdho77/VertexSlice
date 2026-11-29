# Project manager handoff — independent ApexCore slicing engine

## Authorization and scope
Use Grok 4.7 with fast=false. Build a purpose-built orthotic slicer inside the existing VertexSlice service, initially for ApexCore 95A, Apex V2 1 mm nozzle, solid STL only. The physically approved reference is the V3 synthetic ramp, not the full anatomical insole. Do not change OrthoCAD, Railway production, the current Orca chain, other materials, AFOs or 3MF modifier behavior. Do not merge, deploy, or send any print job. Keep Orca the default. Phase 0 only until the PM has reviewed the reconstruction and safety report; no automatic production authorization.

## Required inputs
See REFERENCES.md for artifact names, provenance, checksums and extraction instructions. All five engineering references are hosted in this branch. Run `python3 experiments/native_slicer_handoff/extract_references.py --output /tmp/vertexslice-native-references` from the repository root. Verify the repository-copy checksums (the public versions redact identifying comments but preserve all executable G-code; the insole STL and its experimental G-code are exact). No external bundle is required. The original generator source is not known to be available: search prior experiment files/workspace, then reconstruct and explicitly label any inferred algorithms. Never claim source equivalence on the basis of G-code alone. Stop and report any actual missing inputs or failed checksum.

## Existing architecture verified on main
- server/app.py: authenticated upload, /v1/slice and /v1/slice/jobs, status and result routes; run_prepared_slice calls slice_stl and builds response headers.
- server/slice_engine.py: slice_stl returns (Path, stats); dispatches ApexCore and ApexLight to server.chains.run_material_chain.
- server/chains/__init__.py dispatches material-specific chains.
- server/chains/apex_core.py: prepares toe-first STL centered at X=140; runs slice_apexcore_g2b.py, postprocess_g2b.py match, pullback_v2.py, topfix_apexcore.py, check_gcode.py.
- scripts/g2b_heelmod/postprocess_g2b.py contains extensive corrections; do not modify or reuse as a repair chain for native output.
- server/profile_registry.py and validation/apex_insole_densities.py: material and hardness contracts.
- Dockerfile.server, railway.json, server/requirements.txt: existing Python runtime, NumPy, Shapely, Trimesh, Manifold3D and FastAPI. Docker currently copies server, validation, tools and specific scripts, not a new top-level package; explicitly include new code if needed.
- PR #58 documents failed Orca settings and postprocess strategies, including machine-frame spacing distortion; read its ARCHITECTURE.md, MACHINE_FRAME_GEOMETRY.md and SOLID_SECTION_POC.md on its branch. It is not an approved implementation.
- validation/belt_gcode_gate.py and scripts/g2b_heelmod/check_gcode.py: preserve machine safety; not all legacy parity rules necessarily apply to a new algorithm. Document equivalences and get approval before changing any gate.
Verify current main and deployed image separately; do not assume they are identical.

## Geometry and algorithm
Use Python first with existing libraries; no new service, C++ or Rust rewrite. Develop a deterministic CLI and reusable engine. Suggested package server/native_slicer/ (already covered by Docker COPY server), or explicitly copy a separate native_slicer/ package. Separate mesh validation/placement, belt coordinates, cross-sections, walls, solid fill, gyroid, seams/travel, extrusion, emission, independent validation and stats.

For placed anatomical coordinates x,y,z at 45 degrees, validate the repository convention X=x, Y=sqrt(2)*z, Z=y+z, plus explicit placement offsets. Section planes y+z=c; physical layer spacing h=0.46 mm corresponds to progression sqrt(2)*h=0.6505382387 mm. At constant c the physical in-plane metric is dX^2+dY^2; generate offsets and spacing in that metric rather than virtual distorted coordinates. Derive and test transforms with actual placed STL, G-code and printer kinematics, including sign, handedness and belt offset. No double application of Orca efix.

Handle binary/ASCII STL, robust closed polygon reconstruction, holes, multiple islands, invalid and degenerate mesh detection, preservation of scale and handedness. Reject unsupported inputs clearly. Use existing placement only after checking actual physical orientation and current handedness fix. Test both feet; do not silently mirror, scale, decimate or reinterpret pair placement. For first candidate process one insole only; explicit rejection of multiple components is acceptable.

Generate geometry before G-code: preserve exterior; use adaptive widths and inward solid bonding paths where opposing skins cannot accommodate sparse infill. Detect all thin regions geometrically, not by layer windows or 40% forefoot cutoff. In thicker areas generate clipped gyroid with correct physical spacing, layer phase, sampling and wall anchoring. V3 is 36 mm wide with 85 mm slope 1.5–10 mm and rear 45-degree bevel adds 10 mm. Thin sections solid, thick sections two perimeter loops and nominal 26% analytic gyroid. Derive transition from actual geometry, not a universal 3 mm cutoff. Conventional implicit gyroid sin(kx)cos(ky)+sin(ky)cos(kz)+sin(kz)cos(kx)=0 is a candidate, not proven original equation. Derive scale/phase from artifacts; avoid guessing. Validate actual deposited density and distinguish designed sparse cells from unintended channels. Use existing hardness 14/20/26/32/38%; medium first, other densities after validation.

## Initial profile and extrusion
ApexCore 95A; 1.0 mm nozzle, 1.75 mm filament, physical h=0.46 mm, 225 C, nominal 26% gyroid, pressure advance 0.05. Commanded speeds in mm/s: outer 35; belt-facing 20; inner 35 (chosen proxy); gyroid/gap 60; XY travel 200; belt advance 10; conservative toe/splice 10. Maximum commanded flow 35 mm3/s is a candidate ceiling, not a measured universal safe flow; enforce stricter applicable limits. Extract actual reference start/end macros, fan, acceleration, retraction, extrusion state and feed modalities. Do not treat declared profile metadata as proof of actual commanded speeds. Compare against known Cura reference if supplied.

For width w>=h, rounded rectangle area A=h*(w-h)+pi*h*h/4, filament area pi*1.75^2/4, E=physical path length*A/filament area, Q=A*physical speed. Test against reference E/length and derive narrow-bead behavior independently; do not extrapolate this formula blindly for w<h. Account for mixed XYZ physical motion and firmware limits. Cap flow locally. Validate bead envelope and overlap, not only centerline containment. The V3 reported peak flow was 27.46 mm3/s; full insole candidate reported 29.64; remeasure independently.

## Seams, travel and safety
Prefer centered plantar belt-contact seam, no upper surface seam or travel crossing. Route in safe interior with appropriate nozzle clearance and consistent retraction; report all curved heel exceptions and do not accept without explicit approval. Existing experimental outputs contain standalone belt-axis moves (G1 Z...) that may violate R-rule safety. Physically successful coupon does not override R7/R11 or any machine safety requirement. Inspect all generated moves including combined-axis motion, first-layer contact, layer advancement, start/end macros and collision envelope against deposited prior layers. Never emit G-code as production-ready if any safety check fails. Protect top surface; no scraping, perimeter crossing or extrusion outside intended envelope beyond approved tolerance. No silent fallback after validation failure.

## Integration
Only after PM approves Phase 0, implement native engine and run offline fixtures. Introduce server-side opt-in VERTEXSLICE_APEXCORE_ENGINE=orca|native, default orca. Reuse API contracts, authentication, existing job storage/queue and response headers, return (gcode_path, stats). Add engine version/identity, elapsed time, peak RSS and validation reports. Keep existing material chains byte-identical in behavior. Unsupported STL variants or 3MF requests explicitly reject or route by declared supported scope, never by concealed failure. No client changes. Keep existing Docker image during proof; build/test container off production. Do not run Orca corrections on native output.

## Acceptance and evidence
The frozen checks, thresholds, methods, references, and negative controls are in `NATIVE_SLICER_REFERENCE_ANALYSIS.md`. Ramp reproduction and full-insole validation are separate tables. A ramp pass does not pass the insole. Overlap uses both bead widths, `(w_a+w_b)/2 − distance`, and the measured wall value is 0.230 mm. Do not replace that with a 0.20 mm centerline test. Flow uses `A = h(w−h)+π h²/4`. A 1.40 mm bead at 60 mm/s and h = 0.46 is about 35.9 mm³/s and is over the 35 mm³/s ceiling.

Where the coupon and a gate disagree, the gate wins. Do not edit a gate to make a file pass. An unrecognized slicer or a skipped validation is a failure for native output. R7/R11 must pass. Validate against the source STL independently. Physical bonding is demonstrated in Phases 2 and 3, not by a Phase 0 script.

## Phases and deliverables
This milestone plan replaces the earlier four-step list. This branch completes Phase 0 only. Later phases are not authorized by the Phase 0 report.

0. Validated mathematics, the belt-face advance, and independently graded checks. Report `NATIVE_SLICER_REFERENCE_ANALYSIS.md`. Stop. No slicer, no gate edit, no print.
1. Standalone native slicer: STL in, G-code out, deterministic, opt-in. Orca remains the default.
2. Reproduce the approved ramp and physically validate it. Bonding, surface, and seam are judged on that print.
3. Slice and test one complete anatomical insole. Separate checks. A ramp pass does not count.
4. All five ApexCore hardness levels, 14, 20, 26, 32, 38. Medium 26 first.
5. Integrate the native engine into VertexSlice beside Orca. Orca remains the default.
6. Production qualification. Only then may Orca be replaced for ApexCore.

Orca stays operational and unchanged until Phase 6. Never merge or deploy under the Phase 0 task. The original gyroid equation is not a blocker past Phase 0: if it is not recovered, Phase 1 uses the stated substitute and grades manufacturing characteristics.

Required outputs: source, tests, validator, immutable reference manifests, analysis report, benchmark and failure reports, CLI docs, candidate G-code, draft PR. Do not manufacture evidence. If source cannot be recovered or reference cannot be reconstructed to the agreed tolerances, say so and report the smallest unresolved experiment.
