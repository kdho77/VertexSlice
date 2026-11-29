; synthetic negative control — not a print, not patient geometry
; Two walls 0.60 mm apart, both 1.00 mm wide. Envelope overlap is 0.40 mm.
G90
M83
;LAYER_CHANGE
;Z:0.651
;TYPE:Outer wall
;WIDTH:1.00000
G1 X120.000 Y0.090 Z0.651 F1200
G1 X160.000 Y0.090 E1.000
;TYPE:Inner wall
;WIDTH:1.00000
G1 X160.000 Y0.690 E0.050
G1 X120.000 Y0.690 E1.000
