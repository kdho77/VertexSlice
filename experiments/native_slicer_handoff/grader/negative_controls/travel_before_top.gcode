; synthetic negative control — not a print, not patient geometry
; Travel to Y = top + 2 BEFORE the outer wall is drawn.
; The intended top edge is still Y = 13.229. Draw order must not clear this travel.
G90
M83
;LAYER_CHANGE
;Z:5.000
G1 X140.000 Y0.090 Z5.000 F6000
G1 X140.000 Y15.229 F6000
G1 X122.500 Y0.090 F6000
;TYPE:Outer wall
;WIDTH:1.00000
G1 X157.500 Y0.090 E0.800
G1 X157.500 Y13.229 E0.800
G1 X122.500 Y13.229 E0.800
G1 X122.500 Y0.090 E0.800
