;CONTROL N7_endpoint_near_crossing
;PLANE belt-k
;LEVEL 144.98811590
;WALL_SPACING_MM 0.99
; MUST FAIL. Crossing is in the last fraction of a millimetre.
M83
G1 X-32.68811 Y7.12453 F12000
G1 X-32.83556 Y8.35574 F12000
