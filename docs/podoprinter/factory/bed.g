; bed.g 30/06/2022
; called to perform automatic bed compensation via G32
M556 X0 S300
G28

M201 X200 Y200        ; set acceleration low
M566 X3 Y1            ; set maximum instantaneous speed changes (mm/min)

G1 X10 Y3 F7000                   ;probe at X10

M913 Y60              ; reduce Y motor currents.
G1 H1 Y-20 F7000
M913 Y100

G1 Y10
G1 Y90 F8000                     ; move
G1 X150 F8000                    ; move
;G1 Y10 F8000                     ; move
G1 X150 Y3 F8000                     ;probe at Xmax

M913 Y60
G1 H4 Y-20 F7000
M913 Y100

M556 X{move.axes[1].userPosition - move.axes[1].min} S300 P1
G92 Y{move.axes[1].min}
G1 Y10
G1 Z10


M201 X1500 Y1500      ; reset accelerations
M913 X100 Y100        ; reset motor currents
M566 X300 Y300        ; reset maximum instantaneous speed changes (mm/min)
