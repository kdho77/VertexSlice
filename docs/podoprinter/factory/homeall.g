; homeall.g x 30/06/2022
; called to home all axes
M107                  ; fan off
M106 P3 T5 S255       ; turn the lights on

G92 X0 Y0 Z0          ; set all axis to 0
G90                   ; absolute positioning

G1 X2                 ; move X aside

M201 X200 Y200        ; set acceleration low
M913 X65 Y60          ; reduce Y motor currents.
M566 X3 Y1            ; set maximum instantaneous speed changes (mm/min)

; pre-home Y
G1 H1 Y-130 F7000     ; home Y
G1 Y80 F6000          ; lift Y 80mm

; 1st home X (1x)
G1 H1 X-200 F6000     ; home X
G1 X10 F6000          ; Y hoing pos. X=10

; 1st home Y
G1 Y10 F7000          ; Y hoing pos. Y=30
G1 H1 Y-130 F7000     ; home Y
;G92 Y1
G1 Y5                 ; Lift Y

; 1. if Y < 75, then repeat only Y homing with increasing Y motor current
; test Y axis
M913 X100 Y100        ; reset motor currents
G1 F5000              ; set homing speed
G1 Y80 H4             ; check Y axis
G4 S0.1
 if move.axes[1].machinePosition < 75           ; check Y axis
  G1 Z100               ; move belt
  G92 Z0                ; set Z=0
  ; home Y
  G1 Y10 F7000          ; Y hoing pos. Y=10
  M913 Y60              ; reduce Y motor current
  G1 H1 Y-130 F7000     ; home Y
  ;G92 Y1
  M913 Y100              ; reduce Y motor currents.
  G1 Y5                 ; Lift Y
  ; test Y axis
  G1 H4 Y80 F5000       ; check Y axis
  G4 S0.1               ; wait 0.1s
 if move.axes[1].machinePosition < 75           ; check Y axis
  G1 Z100               ; move belt
  G92 Z0                ; set Z=0
  ; home Y
  G1 Y10 F7000          ; Y hoing pos. Y=10
  M913 Y60              ; reduce Y motor current
  G1 H1 Y-130 F7000     ; home Y
  ;G92 Y1
  M913 Y100              ; reduce Y motor currents.
  G1 Y5                 ; Lift Y
  ; test Y axis
  G1 H4 Y80 F5000       ; check Y axis
  G4 S0.1               ; wait 0.1s
 if move.axes[1].machinePosition < 75           ; check Y axis
  G1 Z100               ; move belt
  G92 Z0                ; set Z=0
  ; home Y
  G1 Y10 F7000          ; Y hoing pos. Y=10
  M913 Y65              ; reduce Y motor current
  G1 H1 Y-130 F7000     ; home Y
  ;G92 Y1
  M913 Y100              ; reduce Y motor currents.
  G1 Y5                 ; Lift Y
  ; test Y axis
  G1 H4 Y80 F5000       ; check Y axis
  G4 S0.1               ; wait 0.1s
 if move.axes[1].machinePosition < 75           ; check Y axis
  G1 Z100               ; move belt
  G92 Z0                ; set Z=0
  ; home Y
  G1 Y10 F7000          ; Y hoing pos. Y=10
  M913 Y65              ; reduce Y motor current
  G1 H1 Y-130 F7000     ; home Y
  ;G92 Y1
  M913 Y100              ; reduce Y motor currents.
  G1 Y5                 ; Lift Y
  ; test Y axis
  G1 H4 Y80 F5000       ; check Y axis
  G4 S0.1               ; wait 0.1s
 if move.axes[1].machinePosition < 75           ; check Y axis
  G1 Z100               ; move belt
  G92 Z0                ; set Z=0
  ; home Y
  G1 Y10 F7000          ; Y hoing pos. Y=10
  M913 Y65              ; reduce Y motor current
  G1 H1 Y-130 F7000     ; home Y
  ;G92 Y1
  M913 Y100              ; reduce Y motor currents.
  G1 Y5                 ; Lift Y
  ; test Y axis
  G1 H4 Y80 F5000       ; check Y axis
  G4 S0.1               ; wait 0.1s
 if move.axes[1].machinePosition < 75           ; check Y axis
  M25
  M291 P"Y Axis not running smoothly. Please contact support" R"Printer Error" S1 T0
 else



; 2. if x < 145, then repeat X homing with increased X motor current, then home Y again, if succesful
; test X axis
M913 X100 Y100        ; reset motor currents
G1 F5000              ; set speed
G1 X150 H4            ; check X axis
G4 S0.1
if move.axes[0].machinePosition < 147          ; check X axis
  G1 Z100               ; move belt
  G92 Z0                ; set Z=0
  ; home X
  G1 X50 Y80 F6000
  M913 X70              ; reduce X motor current
  G1 H1 X-200 F7000     ; home X
  M913 X100 Y100        ; reset motor currents
  G1 X10 F6000           ; Y hoing pos. X=10
  ; test X axis
  G1 Y80 F5000          ; Move print head up
  G1 H4 X150 F5000      ; check X axis
  G4 S0.1               ; wait 0.1s
 if move.axes[0].machinePosition < 147          ; check X axis
  G1 Z100               ; move belt
  G92 Z0                ; set Z=0
  ; home X
  G1 X50 Y80 F6000
  M913 X80              ; reduce X motor current
  G1 H1 X-200 F7000     ; home X
  M913 X100 Y100        ; reset motor currents
  G1 X10 F6000           ; Y hoing pos. X=10
  ; test X axis
  G1 Y80 F5000          ; Move print head up
  G1 H4 X150 F5000      ; check X axis
  G4 S0.1               ; wait 0.1s
 if move.axes[0].machinePosition < 147          ; check X axis
  G1 Z100               ; move belt
  G92 Z0                ; set Z=0
  ; home X
  G1 X50 Y80 F6000
  M913 X90              ; reduce X motor current
  G1 H1 X-200 F7000     ; home X
  M913 X100 Y100        ; reset motor currents
  G1 X10 F6000           ; Y hoing pos. X=10
  ; test X axis
  G1 Y80 F5000          ; Move print head up
  G1 H4 X150 F5000      ; check X axis
  G4 S0.1               ; wait 0.1s
 if move.axes[0].machinePosition < 147          ; check X axis
  G1 Z100               ; move belt
  G92 Z0                ; set Z=0
  ; home X
  G1 X50 Y80 F6000
  M913 X100              ; reduce X motor current
  G1 H1 X-200 F7000     ; home X
  M913 X100 Y100        ; reset motor currents
  G1 X10 F6000           ; Y hoing pos. X=10
  ; test X axis
  G1 Y80 F5000          ; Move print head up
  G1 H4 X150 F5000      ; check X axis
  G4 S0.1               ; wait 0.1s
 if move.axes[0].machinePosition < 147          ; check X axis again
  M25
  M291 P"X Axis not running smoothly.<br>Please clean the X rails (left - right movement)." R"Action needed" S1 T0
 else
  ; home Y
  G1 X10 Y10 F7000      ; Y hoing pos. X10 Y10
  M913 Y45              ; reduce Y motor current
  G1 H1 Y-130 F7000     ; home Y
  ;G92 Y1
  M913 Y100             ; reset Y motor current
  G1 Y5                 ; Lift Y
  G4 S0.1


M201 X1500 Y1500      ; set acceleration back
M913 X100 Y100             ; reset Y motor currents
M906 X1300
M566 X300 Y300        ; reset maximum instantaneous speed changes (mm/min)

G1 X75 Y5 F9000

M106 P3 T50 H1                                           ; set fan 3 value. Thermostatic control is turned on
