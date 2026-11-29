; synthetic negative control — not a print, not patient geometry
; 10 mm extrusion at Y = 5 mm. Its envelope does not meet the belt bead or any earlier bead.
G90
M83
;LAYER_CHANGE
;Z:0.651
;TYPE:Outer wall
;WIDTH:1.00000
G1 X120.000 Y0.090 Z0.651 F1200
G1 X160.000 Y0.090 E1.000
;LAYER_CHANGE
;Z:1.301
;TYPE:Sparse infill
;WIDTH:1.00000
G1 X120.000 Y5.000 Z1.301 F1200
G1 X130.000 Y5.000 E0.500
