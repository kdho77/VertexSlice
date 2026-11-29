;CONTROL N5_disconnected_gap
;PLANE horizontal
;LEVEL 18.00000000
;WALL_SPACING_MM 0.99
; MUST FAIL. Crosses the gap between two real slice components.
M83
G1 X97.67609 Y-17.66296 F12000
G1 X67.92691 Y28.21207 F12000
