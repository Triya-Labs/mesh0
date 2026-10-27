"""Worker processes. Every gmsh job runs in its own process: gmsh is not thread-safe and an
exception during meshing leaves its global mesher lock set, so a fresh process per job is the
only robust isolation."""
