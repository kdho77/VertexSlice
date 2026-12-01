# t3014 heel route

Source of the geometry is t2979 sha256 `94d01a539bd181ebfee15da94178755b1391e00c1d8f93aa0117cf7565a5059f`.
t3014 starts from t3003 and changes only the 25 travels listed in `COMB_TRAVEL_t3003.md` under "Travels with no inside path".
Output is `ApexCore_Single_Insole_ContinuousWalls_t3014.gcode` sha256 `1e5a8f266a83fceab811d4ece54542617239c1842aabaf2cf779f0966bb584d4`.

## Method

The ApexLight heel route, without the lift or the retract. The travel follows the outer edge, 0.5 mm inside the outer-wall centerline, and takes the shorter arc. Where the section is thinner than 1 mm, the walk sits at the center of the section so it stays inside the outer edge instead of cutting straight across the tip. An endpoint that sits outside the outer wall is reached by the straight connector from the nearest point on that path.

- `tools/belt_pp/pp_d.py:293` — `_HEEL_ACCEPT_INSET = 0.5`. A leg stays 0.5 mm inside the outer-wall centerline.
- `tools/belt_pp/pp_d.py:310` — `_HEEL_MIN_WIDTH = 1.0`. A sliver thinner than 1 mm has no 0.5 mm offset.
- `tools/belt_pp/pp_d.py:1593` — the offset stays 0.5 mm off the near wall and stops short of the far wall.
- `tools/belt_pp/pp_d.py:2781` — `_hg_wall_approach` snaps both ends to the inset and walks the shorter way, then drops to the endpoint.

## How a row is counted

One travel is the chain of consecutive `G1 X Y` moves between extrusions. A crossing is a meeting with that wall's centerline in the middle of a segment, or a run along the wall. One meeting at the end of the connector that leaves a wall or arrives at a wall start is the door and is not counted. Outside length is the part of the chain beyond the outer centerline plus the 0.5 mm bead. A ride is a chain whose core, with 2 mm trimmed from each end along the path, spends more than 2 mm within 0.49 mm of a wall centerline where the interior 0.55 mm further in is within 0.6 mm. Seam moves are not in the table.

## Totals

| | Outer crossings | Inner crossings | Outside mm | Rides >2 mm |
| --- | ---: | ---: | ---: | ---: |
| t2979, all layers | 20 | 42 | 12.070 | 509 |
| t3014, all layers | 0 | 0 | 11.658 | 0 |
| t2979, layers 0–172 | 0 | 20 | 0.393 | 67 |
| t3014, layers 0–172 | 0 | 0 | 0.297 | 0 |
| t2979, layers 173–346 | 20 | 22 | 11.677 | 442 |
| t3014, layers 173–346 | 0 | 0 | 11.361 | 0 |

A layer missing from the table is 0 / 0 / 0 / 0 in both files. Layer 288 is in the table because t2979 rides the bead there. t3014 is 0 / 0 / 0 / 0 on layer 288, and those travels are the t3003 travels, unchanged.

The outside millimetres that remain are the straight connectors to gap-fill points that sit outside the outer wall. The walk itself is inside the outer edge.

| Layer | Outer t2979 | Outer t3014 | Inner t2979 | Inner t3014 | Outside t2979 | Outside t3014 | Rides t2979 | Rides t3014 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 0 | 3 | 0 | 0.393 | 0.297 | 0 | 0 |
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
| 338 | 0 | 0 | 0 | 0 | 0.211 | 0.211 | 3 | 0 |
| 340 | 0 | 0 | 1 | 0 | 0.420 | 0.419 | 5 | 0 |
| 341 | 0 | 0 | 3 | 0 | 0.532 | 0.524 | 5 | 0 |
| 342 | 10 | 0 | 0 | 0 | 1.100 | 1.093 | 4 | 0 |
| 343 | 3 | 0 | 0 | 0 | 1.164 | 1.158 | 4 | 0 |
| 344 | 4 | 0 | 0 | 0 | 1.715 | 1.651 | 0 | 0 |
| 345 | 1 | 0 | 0 | 0 | 2.383 | 2.309 | 0 | 0 |
| 346 | 2 | 0 | 0 | 0 | 4.151 | 3.995 | 0 | 0 |

## The 25 heel travels

Each of these was a straight cut in t3003. It now walks the outer edge the shorter way. The connector is only the straight step from an endpoint outside the outer wall to the nearest point on that walk.

1. Layer 0. start (130.601, 0.094) → Gap infill (124.994, 1.943). 16 travel lines.

2. Layer 0. Gap infill (125.175, 1.860) → Gap infill (127.693, 1.408). 8 travel lines.

3. Layer 338. Outer wall (137.950, 11.708) → Gap infill (156.701, 19.400). 60 travel lines.

4. Layer 338. Gap infill (157.021, 19.310) → Gap infill (121.845, 18.540). 111 travel lines.

5. Layer 340. Outer wall (137.867, 13.141) → Gap infill (120.979, 19.855). 53 travel lines.

6. Layer 340. Gap infill (121.299, 19.939) → Gap infill (154.259, 18.893). 98 travel lines.

7. Layer 340. Gap infill (154.579, 18.735) → Gap infill (124.714, 17.860). 88 travel lines.

8. Layer 341. Outer wall (137.896, 13.867) → Gap infill (122.262, 19.568). 48 travel lines.

9. Layer 341. Gap infill (122.582, 19.543) → Gap infill (152.982, 18.688). 89 travel lines.

10. Layer 341. Gap infill (153.302, 18.540) → Gap infill (126.601, 17.441). 77 travel lines.

11. Layer 342. Outer wall (137.914, 14.597) → Gap infill (123.610, 19.259). 43 travel lines.

12. Layer 342. Gap infill (123.930, 19.103) → Gap infill (151.770, 18.312). 79 travel lines.

13. Layer 342. Gap infill (152.090, 18.441) → Gap infill (128.699, 17.152). 70 travel lines.

14. Layer 343. Outer wall (138.065, 15.334) → Gap infill (125.352, 18.910). 37 travel lines.

15. Layer 343. Gap infill (125.992, 18.912) → Gap infill (150.312, 18.219). 70 travel lines.

16. Layer 343. Gap infill (150.632, 18.342) → Gap infill (131.616, 16.810). 54 travel lines.

17. Layer 344. Outer wall (138.256, 16.077) → Gap infill (127.355, 18.571). 30 travel lines.

18. Layer 344. Gap infill (127.995, 18.330) → Gap infill (148.475, 18.124). 58 travel lines.

19. Layer 344. Gap infill (149.115, 18.315) → Gap infill (135.672, 16.728). 37 travel lines.

20. Layer 345. Outer wall (138.546, 16.824) → Gap infill (129.861, 18.240). 22 travel lines.

21. Layer 345. Gap infill (131.141, 18.186) → Gap infill (146.181, 18.060). 42 travel lines.

22. Layer 345. Gap infill (147.141, 18.259) → Outer wall (138.546, 16.824). 22 travel lines.

23. Layer 346. Outer wall (138.947, 17.577) → Gap infill (133.582, 17.935). 10 travel lines.

24. Layer 346. Gap infill (135.502, 17.721) → Gap infill (142.542, 17.929). 19 travel lines.

25. Layer 346. Gap infill (144.456, 18.244) → Outer wall (138.947, 17.577). 11 travel lines.

Previews: `preview_t3014/layer_288.png`, `layer_340.png`, `layer_344.png`, `layer_346.png`. t2979 is on the left and t3014 is on the right. Black is the outer wall, grey is the inner wall, blue is a travel that t3003 already routed, orange is one of these 25.

## Rule compliance

Checked against t2979 sha256 `94d01a539bd181ebfee15da94178755b1391e00c1d8f93aa0117cf7565a5059f` and against t3003.

- Outer surface. With non-extruding XY travels removed, t3014 matches t2979 line for line, so every extrusion, including the outer wall and the gap fill, is unchanged.
- Seams. All 343 `;underside seam adjustment` lines match t3003 and t2979.
- Layer-change placement. Those lines are in the matched skeleton, so their order and placement are unchanged.
- Extrusions, gap fill, speeds on extrusions, temperatures, fan, and retraction. Those lines are in the matched skeleton. The 25 travels keep the feed that t3003 already had on that travel. No `E` and no `Z` was added.
- Retracts and Z hops. None were added. The skeleton match fails if a retract or a `G1 Z` is inserted.
- Other travels. Every t3003 line that is not one of these 25 travel chains is byte-identical in t3014. The travels t3003 already routed are untouched.

