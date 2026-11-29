; synthetic negative control — not a print, not patient geometry
; Outer loop starts on the top edge.
G90
M83
;LAYER_CHANGE
;Z:5.000
;TYPE:Outer wall
;WIDTH:1.00000
G1 X140.000 Y13.229 Z5.000 F1200
G1 X157.500 Y13.229 E0.400
G1 X157.500 Y0.090 E0.800
G1 X122.500 Y0.090 E0.800
G1 X122.500 Y13.229 E0.800
G1 X140.000 Y13.229 E0.400
