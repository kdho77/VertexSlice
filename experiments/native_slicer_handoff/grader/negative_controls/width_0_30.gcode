; synthetic negative control — not a print, not patient geometry
; Width 0.30 mm is below the 0.46 mm layer height. The wide-bead formula does not cover it.
G90
M83
;LAYER_CHANGE
;Z:0.651
;TYPE:Gap infill
;WIDTH:0.30000
G1 X120.000 Y1.000 Z0.651 F1200
G1 X160.000 Y1.000 E0.200
