# Findings log (running, pre-synthesis)

Raw findings as lanes report them. Wave 4 turns these into PR blueprints in GAP_AND_PR_ROADMAP.md.

| # | Source | Finding | Evidence | Provisional severity |
| --- | --- | --- | --- | --- |
| F-1 | 1B oracles | Any tied assembly gets gate verdict FAIL: the `duplicate_nodes` rule counts the deliberately separate tie-surface nodes (housing with a lid group: 1282). | PR #22 oracle tests | P1 (wrong verdict) |
| F-2 | 1B oracles | Subdivided hex meshes do not follow curved faces: C3D20R volume +0.42 % on bracket; nodes on an r 5.5 hole lie between r 5.22 and 5.75. | PR #22 | P1 |
| F-3 | 1B oracles | Consequence of F-2: mesh0 C3D8I cantilever 9 % too flexible vs analytical, while a structured C3D8I bar is within 1.3 %. | PR #22 ccx_check | P1 |
