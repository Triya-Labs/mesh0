#!/usr/bin/env bash
# Prepare a machine for the mesh0 QA audit: system libraries for native gmsh (the OCP geometry kernel and the MMG repair engine need no others),
# CalculiX, the mesher's Python requirements and the web app's node modules. Idempotent. Never runs `playwright install`: the cloud container ships
# Chromium; elsewhere set MESH0_QA_CHROMIUM to a Chromium/Chrome binary or install browsers yourself.
#   tests/agentic/setup_env.sh            # everything
#   SKIP_APT=1 tests/agentic/setup_env.sh # no root / not Debian
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

if [[ "${SKIP_APT:-0}" != 1 ]] && command -v apt-get >/dev/null; then
  SUDO=""; [[ "$(id -u)" != 0 ]] && SUDO="sudo"
  PKGS=(libglu1-mesa libgl1 libxrender1 libxcursor1 libxft2 libxinerama1 calculix-ccx)
  missing=()
  for p in "${PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p"); done
  if ((${#missing[@]})); then
    echo "apt: installing ${missing[*]}"
    $SUDO apt-get update -qq
    DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y -qq "${missing[@]}"
  fi
fi

echo "pip: services/mesher/requirements.lock"
python3 -m pip install -q --require-hashes -r services/mesher/requirements.lock 2>&1 | grep -v "Running pip as the 'root' user" || true

if [[ ! -d apps/web/node_modules/playwright || apps/web/package-lock.json -nt apps/web/node_modules/.package-lock.json ]]; then
  echo "npm: apps/web"
  (cd apps/web && npm ci --no-audit --no-fund)
fi

echo "--- environment"
python3 -c "import gmsh; print('gmsh (python)', gmsh.__version__)"
python3 -c "import OCP; print('OCP geometry kernel (cadquery-ocp-novtk)', OCP.__version__)"
python3 -c "import mmgpy; print('MMG repair engine (mmgpy)', mmgpy.__version__, 'MMG', mmgpy.MMG_VERSION)"
command -v ccx >/dev/null && echo "ccx $(ccx -v 2>&1 | grep -oiE 'version [0-9.]+' | head -1)" || echo "ccx: missing (solver checks will be skipped)"
node --version | sed 's/^/node /'
node -e "const p=require('./apps/web/node_modules/playwright');console.log('chromium', p.chromium.executablePath())"
