# Proposal: material-aware filament macros on PodoPrinter SOLE

Docs only. This does not change any file on the printer. The slicer keeps emitting plain single-E moves on T0 and does not emit `M567`, a tool remap, or a mixing ratio.

`docs/podoprinter/factory/bed.g` and `homeall.g` are the verbatim macros from Kendon (2026-12-03). Neither file sets a nozzle or belt temperature, and neither contains `270`. `homeall.g` does command Fan 3 (`M106 P3 T5 S255` and `M106 P3 T50 H1`). The slicer does not emit those lines. Automatic filament switching stays unapproved until `config.g`, `trigger2.g`–`trigger7.g`, `pause.g`, `resume.g`, `filament-error.g`, and the Left/Right filament macros are in hand and the 270 °C / 50–60 °C setpoints in them save and restore the active material temperatures.

## What the factory system does today

The Duet 3 MB6HC has a dual-spool path:

| Drive | Role |
| --- | --- |
| E0, drv 0.3 | printhead |
| E1, drv 0.5 | left feeder |
| E2, drv 0.4 | right feeder |

Mixing, owned by the factory macros: 1:1:0 left, 1:0:1 right, 0:1:0 and 0:0:1 feed-only. Runout detection, pause, park, purge, load of the alternate spool, StallGuard load, prime, and `M24` resume live in:

- `config.g`
- `trigger2.g` through `trigger7.g`
- `pause.g`
- `resume.g`
- `filament-error.g`
- `filaments/Left/load.g`, `unload.g`, `config.g`
- `filaments/Right/load.g`, `unload.g`, `config.g`

Those macros hardcode a 270 °C nozzle and a 50–60 °C belt. ApexCore on this profile heats to 225 °C and 0 °C. ApexLight heats to 260 °C and 0 °C. A switch or a resume that writes 270 °C / 50–60 °C replaces the material setpoints for the rest of the job.

## Change to make, on the printer, after review

Capture the active setpoints before any heat command in a switch, pause, or error macro, and write those same setpoints back before `M24` or the return to the print.

```
; at the top of pause.g, filament-error.g, and each load/unload that heats
; heater indexes are placeholders — read M950 / M563 in config.g first
if !exists(global.savedNozzle)
  global savedNozzle = heat.heaters[1].active
  global savedBelt = heat.heaters[0].active
else
  set global.savedNozzle = heat.heaters[1].active
  set global.savedBelt = heat.heaters[0].active
; ... existing park, purge, StallGuard load, prime ...
; restore before resume
M104 S{global.savedNozzle}
M140 S{global.savedBelt}
M109 S{global.savedNozzle}
M190 S{global.savedBelt}
```

`M409` only returns the object model to the host, so the macros should read `heat.heaters[n].active` into `global` variables. Heater indexes above are placeholders. Read `config.g` and substitute the real nozzle and belt heater numbers.

Rules for the edited macros:

1. Delete the literal `S270`, `S255`, `S60`, and `S50` heat commands from the switch, pause, and resume path. Heat to the saved setpoint.
2. Leave the mix ratios and the drive map where they are. The slicer will not send `M567`.
3. On resume, restore both heaters before any extruding move, then `M24`.
4. A failed load should leave the saved setpoints in place and should not fall back to 270 °C.
5. `bed.g` and `homeall.g` are a separate inspection. If they heat, they need the same save/restore, because the slicer already re-sends material temperatures after `G32` and a later macro can still overwrite them.
6. Keep a copy of each macro before editing. Do this on a bench Duet, with the heaters' active temperatures read back (`M409` or the object model) for ApexCore 225/0 and ApexLight 260/0, including a runout during a print.

## What the slicer will keep doing

One insole per file. `T0` once in the start sequence. Relative `M83` extrusion. No `M567`, no `M563`, no `M584`. The G-code file does not know which spool is loaded. Filament presence, pause, and the alternate-spool load stay in the factory triggers.

## Acceptance for the macro edit (not done here)

- During an ApexCore job, a triggered switch and a `resume.g` return the nozzle to 225 °C and the belt to 0 °C before motion resumes.
- During an ApexLight job, the same path returns 260 °C and 0 °C.
- The mix ratios after the switch match the factory file that was loaded (1:1:0 or 1:0:1), and the G-code file still contains no `M567`.
- A heater fault is not cleared by `M562` anywhere in this path.
