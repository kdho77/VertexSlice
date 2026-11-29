; synthetic negative control — not a print, not patient geometry
; Gyroid chain stands 1 mm off the inner wall. Overlap is not 0.230 mm.
G90
M83
;LAYER_CHANGE
;Z:5.000
; PHYSICAL_RAMP_STATION=20.000 THICKNESS=5.000 SPARSE
;TYPE:Inner wall
;WIDTH:1.00000
G1 X120.000 Y2.000 Z5.000 F1200
G1 X120.000 Y8.000 E0.400
G1 X121.000 Y4.000 F6000
;TYPE:Sparse infill
;WIDTH:1.00000
G1 X125.000 Y4.000 E0.200
