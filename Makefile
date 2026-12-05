# mesh0 developer shortcuts
PY ?= python3
API_PORT ?= 8000
WEB_PORT ?= 5173

.PHONY: setup setup-api setup-web lock api web web-server build build-server test test-api test-web test-e2e typecheck samples docker

setup: setup-api setup-web samples   ## install everything

setup-api:                            ## python deps, pinned with hashes (gmsh needs libGLU + libX* on Linux)
	$(PY) -m pip install --require-hashes -r services/mesher/requirements.lock

lock:                                 ## regenerate services/mesher/requirements.lock after editing requirements.txt (needs uv)
	uv pip compile services/mesher/requirements.txt --universal --python-version 3.11 --generate-hashes -o services/mesher/requirements.lock

setup-web:
	cd apps/web && npm install

samples:                              ## regenerate the bundled sample STEP parts
	cd services/mesher && $(PY) samples/make_samples.py

api:                                  ## run the meshing service with auto-reload
	cd services/mesher && $(PY) -m uvicorn mesh0_mesher.main:app --host 0.0.0.0 --port $(API_PORT) --reload

web:                                  ## run the PWA: meshing in the browser (gmsh/OpenCASCADE as WebAssembly), no service needed
	cd apps/web && npm run dev -- --port $(WEB_PORT)

web-server:                           ## run the web app against the meshing service (proxies /api to it)
	cd apps/web && VITE_BACKEND=server npm run dev -- --port $(WEB_PORT)

build:                                ## production build of the PWA (static files in apps/web/dist, deploy anywhere)
	cd apps/web && npm run build

build-server:                         ## production build of the service client (served by the API, see docker)
	cd apps/web && npm run build:server

typecheck:
	cd apps/web && npx tsc -b

test-api:
	cd services/mesher && $(PY) -m pytest -q

test-web:                             ## engine tests on gmsh-wasm, incl. parity with the Python workers
	cd apps/web && npm test

test-e2e: build                       ## the built PWA in headless Chromium, online and offline
	cd apps/web && npm run test:e2e

test: typecheck test-api test-web

docker: build-server
	docker compose up --build
