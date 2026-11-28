# Native slicer experiments

**Superseded for the environment question.** The artifact binary recorded below does not reproduce the reference. The published image binary does, once the image's placement (no Y mirror) is used with the checkout's PRE-29 scripts. That reproduction and the configuration experiments are in `ARCHITECTURE.md`. The record below stands as the artifact-binary attempt.

**Stopped at the time it was written. Baseline parity was not established. E1–E6 were not run.**

The binary from the reference Actions run does execute here. Two slices of the same STL with it are identical once the wall-clock stamp is removed. The finished G-code it produces is not the reference candidate. The image that actually sliced that candidate was not available when this file was written. Changing a setting on a binary that already misses the reference would not be a controlled experiment, so the runs stopped here.

No profile, source file, or workflow was changed. No bead was added.

## The binary

`docker-server-proof.yml` builds `vertexslice-server:proof` from the checkout, copies `/app/bin/orca-slicer` out of that image, and uploads it as `orca-slicer-<sha>` for 7 days. It prints `sha256sum` in the job log. It does not upload the `.sha256` file.

The reference run is 45938047218, commit `97f117af1c48e94cf9403e0ee113abe0391ceed0`. Its artifact `orca-slicer-97f117af1c48e94cf9403e0ee113abe0391ceed0` is still present. The downloaded file is 129 MB. Its SHA256 is

`5ae27175edefea7cc5d2dfe52434972c4fac3767be0bec33b2a2b8c58e2e2e82`

That is the hash the job log printed at 2026-11-27 06:01:56. Build id `916fc3ddd714a707d5e4d4d2fbe7b063435d0c05`. `--help` reports OrcaBelt 2.3.2-dev.

This is the binary built in that run. It is not the binary that sliced `cand_apex_core_orthocad.gcode`. The seam-fuse job in the same run pulls

`ghcr.io/kdho77/vertexslice-server@sha256:dd5127f59f5acc9674ae0bc5e48705432481db5d61f23cb8c90b4e0c0cbf1fa4`

and slices through that image. The workflow comment says `src/` is unchanged, so the two binaries should behave alike. The slice below says they do not.

## What it took to run

`ldd` was missing four libraries: `libEGL.so.1`, `libgstvideo-1.0.so.0`, `libwebkit2gtk-4.1.so.0`, `libjavascriptcoregtk-4.1.so.0`. Installing `libegl1`, `libgstreamer-plugins-base1.0-0`, and `libwebkit2gtk-4.1-0` cleared the list. `fuse3` and `xdg-desktop-portal` failed to configure; the slicer did not need them. With `QT_QPA_PLATFORM=offscreen` the binary slices.

There is no Docker socket here. A GHCR pull of the live image returned HTTP 403, invalid token. `gh api user` returns the same 403. The published image is not available on this machine.

## Baseline

The OrthoCAD STL was placed with the current `prepare_orthocad_insole_stl` (belt 270°, X center 140, toe first) and sliced with `slice_apexcore_g2b.py core`, then `efix`, `match`, `pullback_v2.py`, and `topfix_apexcore.py`. `scripts/g2b_heelmod` and `src/` match commit `97f117af`. `APEX_MIN_LAYER_TIME` was 4. The locked profile was not edited. Stages kept:

| Stage | File |
| --- | --- |
| Original Orca output, which is also the file immediately before the belt E correction | `raw.gcode` |
| Immediately after the belt E correction | `after_efix.gcode` |
| After seam and the forefoot bond | `matched.gcode` |
| Final | `final.gcode` |

A second slice of the same STL, same binary, same profile, matched the first raw file on every byte except the stamp line.

## Parity

Compared with `cand_apex_core_orthocad.gcode` from that run, after removing only the stamp line:

| | This binary | Reference candidate |
| --- | --- | --- |
| Normalized SHA256 | `d9400e50ff051c697139c254c24ad61e5739253f53538b8be38d7e5780b99275` | `0557d875933ce16a24151b2e4c6e88275528d44ce7b5b1b19cdd6bf6e12d7107` |

The slicer config block matches on every key except the time and filament estimates. The toolpath envelope matches: X 94.18–185.82 mm on both. The paths inside that envelope do not. The first move in this binary's raw file is `G1 X147.954 Y.069 Z1.952`. The reference's first move is `G1 X132.050 Y0.136 Z1.952`. After also ignoring `M73`, the filament comments, the time comments, and the object name and id, 132,752 lines in the overlap still differ.

That is not the authorized stamp. Baseline parity fails, so E1–E6 were not started.

## Experiments not run

| Experiment | Parameter | Baseline | Candidate | Result |
| --- | --- | --- | --- | --- |
| E1 | `gap_fill_target` | nowhere | everywhere | Not run |
| E2 | `filter_out_gap_fill` | 9999 | 0 | Not run |
| E3 | `min_bead_width` | 50% | 25% | Not run |
| E4 | `wall_generator` | arachne | classic | Not run |
| E5 | `infill_wall_overlap` | 15% | 20% | Not run |
| E6 | gap fill and its filter together | nowhere / 9999 | everywhere / 0 | Not run |

## Existing gate failures

G3, G4, and G7 on the reference candidate were already failing, as recorded in the earlier reports. They were not re-graded, because no new candidate was accepted. They are not waived.

## Recommendation

Retain the existing implementation. This run does not show that a native setting closes the tunnels, and it does not show that none does. It shows that the binary this environment can run is not the binary that produced the reference file, and the image that did is not pullable from here. A later run needs that image, or a machine where a fresh slice with it matches `cand_apex_core_orthocad.gcode` aside from the stamp, before E1 is meaningful.

The numbers are in `experiments/continuous_forefoot_repair/evidence/native/baseline_parity.json`.
