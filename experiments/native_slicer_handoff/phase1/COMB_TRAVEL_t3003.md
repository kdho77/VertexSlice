# t3003 travel pass

Source is t2979 sha256 `94d01a539bd181ebfee15da94178755b1391e00c1d8f93aa0117cf7565a5059f`.
Output is `ApexCore_Single_Insole_ContinuousWalls_t3003.gcode` sha256 `42653b501d5ab069b68f487a5119d0b9aac446fdd8714c9c9f51accfe4c91cad`.

Only non-extruding XY travel lines changed. With those lines removed, the file matches t2979 line for line. No retract and no Z hop was added. Every `;underside seam adjustment` is unchanged.

## Method

The comb region is the inside of the innermost perimeter (the inner wall when that loop exists). The walk goes the shorter way. There is no detour cap.

- `server/chains/apex_light.py:25-26` sets `reduce_crossing_wall` to `1` and `avoid_crossing_wall_fallback` to `1`.
- `validation/apex_light.py:118-119` sets that flag and `max_travel_detour_distance` to `0`.
- `src/libslic3r/PrintConfig.cpp:891-896`: a detour of 0 disables the cap.
- `src/libslic3r/GCode/AvoidCrossingPerimeters.cpp:1220` builds the innermost wall. `:1274` `get_comb_boundary` uses it, and `:1299` shrinks it by half the inner-wall width. `:398` and `:665` walk the shorter way. `:2167` skips the cap when the value is 0.

The bead is 1.0 mm (`;WIDTH:1`). The walk sits 0.55 mm inside the centerline. A thinner neck uses the deepest inset that still connects (0.40, 0.25, 0.12, then 0.05 mm) and is pushed off the bead where the section allows, up to 0.75 mm. A point that is already outside the loop is entered at the nearest point on the loop. The last move onto a wall start, and the first move off a wall end, stay a single straight connector and come from the inside.

An endpoint more than 0.30 mm outside the outer-wall centerline has no path that stays inside the part. That travel is left as it is in t2979 and listed below. `server/` and the profiles were not edited.

## How a row is counted

One travel is the chain of consecutive `G1 X Y` moves between extrusions. A crossing is a meeting with that wall's centerline in the middle of a segment, or a run along the wall. One meeting at the end of the connector that leaves a wall or arrives at a wall start is the door and is not counted. Outside length is the part of the chain beyond the outer centerline plus the 0.5 mm bead. A ride is a chain whose core, with 2 mm trimmed from each end along the path, spends more than 2 mm within 0.49 mm of a wall centerline where the interior 0.55 mm further in is within 0.6 mm. Seam moves are not in the table.

Every travel that is not in the list below stays inside the innermost loop except for that one door segment.

## Totals

| | Outer crossings | Inner crossings | Outside mm | Rides >2 mm |
| --- | ---: | ---: | ---: | ---: |
| t2979, all layers | 20 | 42 | 12.069 | 509 |
| t3003, all layers | 20 | 4 | 12.069 | 13 |
| t2979, layers 0–172 | 0 | 20 | 0.393 | 67 |
| t3003, layers 0–172 | 0 | 2 | 0.393 | 0 |
| t2979, layers 173–346 | 20 | 22 | 11.676 | 442 |
| t3003, layers 173–346 | 20 | 2 | 11.676 | 13 |

A layer missing from the table is 0 / 0 / 0 / 0 in both files. Layers 269 and 288 are listed because t2979 rides the bead there. t3003 is 0 / 0 / 0 / 0 on both.

| Layer | Outer t2979 | Outer t3003 | Inner t2979 | Inner t3003 | Outside t2979 | Outside t3003 | Rides t2979 | Rides t3003 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 0 | 3 | 2 | 0.393 | 0.393 | 0 | 0 |
| 2 | 0 | 0 | 1 | 0 | 0.000 | 0.000 | 0 | 0 |
| 3 | 0 | 0 | 3 | 0 | 0.000 | 0.000 | 1 | 0 |
| 4 | 0 | 0 | 3 | 0 | 0.000 | 0.000 | 1 | 0 |
| 5 | 0 | 0 | 3 | 0 | 0.000 | 0.000 | 1 | 0 |
| 6 | 0 | 0 | 3 | 0 | 0.000 | 0.000 | 1 | 0 |
| 7 | 0 | 0 | 3 | 0 | 0.000 | 0.000 | 1 | 0 |
| 8 | 0 | 0 | 1 | 0 | 0.000 | 0.000 | 0 | 0 |
| 83 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 84 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 85 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 86 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 87 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 88 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 89 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 90 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 91 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 92 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 93 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 94 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 95 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 96 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 97 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 98 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 99 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 102 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 103 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 104 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 105 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 106 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 107 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 108 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 109 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 111 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 113 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 130 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 131 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 132 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 133 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 134 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 135 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 136 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 137 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 138 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 139 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 140 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 141 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 142 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 143 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 144 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 145 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 146 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 147 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 150 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 152 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 154 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 155 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 157 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 159 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 161 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 163 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 192 | 0 | 0 | 2 | 0 | 0.000 | 0.000 | 0 | 0 |
| 193 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 195 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 199 | 0 | 0 | 1 | 0 | 0.000 | 0.000 | 0 | 0 |
| 206 | 0 | 0 | 2 | 0 | 0.000 | 0.000 | 0 | 0 |
| 208 | 0 | 0 | 1 | 0 | 0.000 | 0.000 | 0 | 0 |
| 211 | 0 | 0 | 2 | 0 | 0.000 | 0.000 | 0 | 0 |
| 212 | 0 | 0 | 2 | 0 | 0.000 | 0.000 | 0 | 0 |
| 213 | 0 | 0 | 2 | 0 | 0.000 | 0.000 | 0 | 0 |
| 214 | 0 | 0 | 2 | 0 | 0.000 | 0.000 | 1 | 0 |
| 215 | 0 | 0 | 2 | 0 | 0.000 | 0.000 | 1 | 0 |
| 216 | 0 | 0 | 2 | 0 | 0.000 | 0.000 | 1 | 0 |
| 220 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 221 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 223 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 224 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 225 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 226 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 227 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 228 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 229 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 230 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 231 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 232 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 233 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 234 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 235 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 236 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 237 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 238 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 239 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 240 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 241 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 242 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 243 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 244 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 245 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 246 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 247 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 248 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 249 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 250 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 251 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 256 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 257 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 258 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 259 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 260 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 261 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 4 | 0 |
| 262 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 263 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 264 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 4 | 0 |
| 265 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 7 | 0 |
| 266 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 267 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 268 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 9 | 0 |
| 269 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 10 | 0 |
| 270 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 271 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 272 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 273 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 274 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 7 | 0 |
| 275 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 8 | 0 |
| 276 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 8 | 0 |
| 277 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 8 | 0 |
| 278 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 8 | 0 |
| 279 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 280 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 281 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 282 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 283 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 284 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 7 | 0 |
| 285 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 4 | 0 |
| 286 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 287 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 8 | 0 |
| 288 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 8 | 0 |
| 289 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 4 | 0 |
| 290 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 291 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 292 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 4 | 0 |
| 293 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 4 | 0 |
| 294 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 8 | 0 |
| 295 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 7 | 0 |
| 296 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 297 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 7 | 0 |
| 298 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 7 | 0 |
| 299 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 4 | 0 |
| 300 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 301 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 302 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 303 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 7 | 0 |
| 304 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 8 | 0 |
| 305 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 8 | 0 |
| 306 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 307 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 308 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 309 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 310 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 4 | 0 |
| 311 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 312 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 313 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 314 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 315 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 316 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 317 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 318 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 319 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 320 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 321 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 322 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 323 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 324 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 1 | 0 |
| 325 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 326 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 2 | 0 |
| 327 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 328 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 329 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 330 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 5 | 0 |
| 331 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 332 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 333 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 7 | 0 |
| 334 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 335 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 6 | 0 |
| 336 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 337 | 0 | 0 | 0 | 0 | 0.000 | 0.000 | 3 | 0 |
| 338 | 0 | 0 | 0 | 0 | 0.211 | 0.211 | 3 | 1 |
| 340 | 0 | 0 | 1 | 0 | 0.420 | 0.420 | 5 | 3 |
| 341 | 0 | 0 | 3 | 2 | 0.532 | 0.532 | 5 | 3 |
| 342 | 10 | 10 | 0 | 0 | 1.100 | 1.100 | 4 | 3 |
| 343 | 3 | 3 | 0 | 0 | 1.164 | 1.164 | 4 | 3 |
| 344 | 4 | 4 | 0 | 0 | 1.715 | 1.715 | 0 | 0 |
| 345 | 1 | 1 | 0 | 0 | 2.383 | 2.383 | 0 | 0 |
| 346 | 2 | 2 | 0 | 0 | 4.151 | 4.151 | 0 | 0 |

## Travels with no inside path

These were not changed. The endpoint is outside the outer wall, so every move into the loop crosses that wall. No retract and no Z hop was added.

1. Layer 0. start (130.601, 0.094) → Gap infill (124.994, 1.943). Wall: outer. no inside path: end (124.994, 1.943) is 0.71 mm outside the outer wall. The inner loop does not reach that point, and every move into the loop crosses the outer wall This travel has 0 outer and 2 inner crossings, 0.336 mm outside, ride 1.51 mm.

2. Layer 0. Gap infill (125.175, 1.860) → Gap infill (127.693, 1.408). Wall: outer. no inside path: start (125.175, 1.860) is 0.51 mm outside the outer wall. The inner loop does not reach that point, and every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.058 mm outside, ride 0.00 mm.

3. Layer 338. Outer wall (137.950, 11.708) → Gap infill (156.701, 19.400). Wall: outer. no inside path: end (156.701, 19.400) is 0.48 mm outside the outer wall. The inner loop does not reach that point, and every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.000 mm outside, ride 1.97 mm.

4. Layer 338. Gap infill (157.021, 19.310) → Gap infill (121.845, 18.540). Wall: outer. no inside path: start (157.021, 19.310) is 0.67 mm outside the outer wall. The inner loop does not reach that point, and every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.211 mm outside, ride 2.93 mm.

5. Layer 340. Outer wall (137.867, 13.141) → Gap infill (120.979, 19.855). Wall: outer. no inside path: end (120.979, 19.855) is 0.70 mm outside the outer wall. The inner loop does not reach that point, and every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.242 mm outside, ride 3.33 mm.

6. Layer 340. Gap infill (121.299, 19.939) → Gap infill (154.259, 18.893). Wall: outer. no inside path: start (121.299, 19.939) is 0.48 mm outside the outer wall; end (154.259, 18.893) is 0.47 mm outside the outer wall. The inner loop does not reach that point, and every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.000 mm outside, ride 25.62 mm.

7. Layer 340. Gap infill (154.579, 18.735) → Gap infill (124.714, 17.860). Wall: outer. no inside path: start (154.579, 18.735) is 0.63 mm outside the outer wall. The inner loop does not reach that point, and every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.178 mm outside, ride 24.06 mm.

8. Layer 341. Outer wall (137.896, 13.867) → Gap infill (122.262, 19.568). Wall: outer. no inside path: end (122.262, 19.568) is 0.77 mm outside the outer wall. The inner loop does not reach that point, and every move into the loop crosses the outer wall This travel has 0 outer and 2 inner crossings, 0.305 mm outside, ride 6.33 mm.

9. Layer 341. Gap infill (122.582, 19.543) → Gap infill (152.982, 18.688). Wall: outer. no inside path: start (122.582, 19.543) is 0.49 mm outside the outer wall; end (152.982, 18.688) is 0.47 mm outside the outer wall. The inner loop does not reach that point, and every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.022 mm outside, ride 21.98 mm.

10. Layer 341. Gap infill (153.302, 18.540) → Gap infill (126.601, 17.441). Wall: outer. no inside path: start (153.302, 18.540) is 0.66 mm outside the outer wall. The inner loop does not reach that point, and every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.205 mm outside, ride 20.14 mm.

11. Layer 342. Outer wall (137.914, 14.597) → Gap infill (123.610, 19.259). Wall: outer. no inside path: end (123.610, 19.259) is 0.96 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 3 outer and 0 inner crossings, 0.510 mm outside, ride 5.00 mm.

12. Layer 342. Gap infill (123.930, 19.103) → Gap infill (151.770, 18.312). Wall: outer. no inside path: start (123.930, 19.103) is 0.60 mm outside the outer wall; end (151.770, 18.312) is 0.50 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 4 outer and 0 inner crossings, 0.199 mm outside, ride 3.83 mm.

13. Layer 342. Gap infill (152.090, 18.441) → Gap infill (128.699, 17.152). Wall: outer. no inside path: start (152.090, 18.441) is 0.84 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 3 outer and 0 inner crossings, 0.392 mm outside, ride 3.46 mm.

14. Layer 343. Outer wall (138.065, 15.334) → Gap infill (125.352, 18.910). Wall: outer. no inside path: end (125.352, 18.910) is 1.00 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.553 mm outside, ride 2.41 mm.

15. Layer 343. Gap infill (125.992, 18.912) → Gap infill (150.312, 18.219). Wall: outer. no inside path: start (125.992, 18.912) is 0.48 mm outside the outer wall; end (150.312, 18.219) is 0.58 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 3 outer and 0 inner crossings, 0.136 mm outside, ride 9.16 mm.

16. Layer 343. Gap infill (150.632, 18.342) → Gap infill (131.616, 16.810). Wall: outer. no inside path: start (150.632, 18.342) is 0.92 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.476 mm outside, ride 8.64 mm.

17. Layer 344. Outer wall (138.256, 16.077) → Gap infill (127.355, 18.571). Wall: outer. no inside path: end (127.355, 18.571) is 1.27 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 1 outer and 0 inner crossings, 0.806 mm outside, ride 0.00 mm.

18. Layer 344. Gap infill (127.995, 18.330) → Gap infill (148.475, 18.124). Wall: outer. no inside path: start (127.995, 18.330) is 0.59 mm outside the outer wall; end (148.475, 18.124) is 0.55 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.147 mm outside, ride 0.00 mm.

19. Layer 344. Gap infill (149.115, 18.315) → Gap infill (135.672, 16.728). Wall: outer. no inside path: start (149.115, 18.315) is 1.22 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 3 outer and 0 inner crossings, 0.763 mm outside, ride 0.00 mm.

20. Layer 345. Outer wall (138.546, 16.824) → Gap infill (129.861, 18.240). Wall: outer. no inside path: end (129.861, 18.240) is 1.65 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 1 outer and 0 inner crossings, 1.193 mm outside, ride 0.00 mm.

21. Layer 345. Gap infill (131.141, 18.186) → Gap infill (146.181, 18.060). Wall: outer. no inside path: start (131.141, 18.186) is 0.47 mm outside the outer wall; end (146.181, 18.060) is 0.59 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.088 mm outside, ride 0.00 mm.

22. Layer 345. Gap infill (147.141, 18.259) → Outer wall (138.546, 16.824). Wall: outer. no inside path: start (147.141, 18.259) is 1.57 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 1.101 mm outside, ride 0.00 mm.

23. Layer 346. Outer wall (138.947, 17.577) → Gap infill (133.582, 17.935). Wall: outer. no inside path: end (133.582, 17.935) is 2.44 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 1 outer and 0 inner crossings, 2.088 mm outside, ride 0.00 mm.

24. Layer 346. Gap infill (135.502, 17.721) → Gap infill (142.542, 17.929). Wall: outer. no inside path: start (135.502, 17.721) is 0.51 mm outside the outer wall; end (142.542, 17.929) is 0.54 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 0 outer and 0 inner crossings, 0.053 mm outside, ride 0.00 mm.

25. Layer 346. Gap infill (144.456, 18.244) → Outer wall (138.947, 17.577). Wall: outer. no inside path: start (144.456, 18.244) is 2.48 mm outside the outer wall. Every move into the loop crosses the outer wall This travel has 1 outer and 0 inner crossings, 2.010 mm outside, ride 0.00 mm.

Previews: `preview_t3003/layer_269.png`, `layer_288.png`, `layer_340.png`, `layer_344.png`. t2979 is on the left and t3003 is on the right. Black is the outer wall, grey is the inner wall, blue is a travel, orange is a travel from the list above. Layers 269 and 288 also show the bottom curve enlarged.
