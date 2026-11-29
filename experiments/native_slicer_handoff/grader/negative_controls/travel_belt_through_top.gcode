; synthetic negative control — not a print, not patient geometry
; Starts on the belt edge and crosses the top. The closest wall is the belt. The top hit still counts.
G90
M83
;LAYER_CHANGE
;Z:5.000
;TYPE:Outer wall
;WIDTH:1.00000
G1 X122.500 Y0.090 Z5.000 F1200
G1 X157.500 Y0.090 E0.800
G1 X157.500 Y13.229 E0.800
G1 X122.500 Y13.229 E0.800
G1 X122.500 Y0.090 E0.800
G1 X140.000 Y0.090 E0.400
G1 X140.000 Y15.229 F6000
