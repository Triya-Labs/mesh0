# mesh0 developer shortcuts
PY ?= python3
API_PORT ?= 8000
WEB_PORT ?= 5173

.PHONY: setup setup-api setup-web api web build test test-api typecheck samples docker

setup: setup-api setup-web samples   ## install everything

setup-api:                            ## python deps (gmsh needs libGLU + libX* on Linux)
	$(PY) -m pip install -r services/mesher/requirements.txt

setup-web:
	cd apps/web && npm install

samples:                              ## regenerate the bundled sample STEP parts
	cd services/mesher && $(PY) samples/make_samples.py

api:                                  ## run the meshing service with auto-reload
	cd services/mesher && $(PY) -m uvicorn mesh0_mesher.main:app --host 0.0.0.0 --port $(API_PORT) --reload

web:                                  ## run the web app (proxies /api to the service)
	cd apps/web && npm run dev -- --port $(WEB_PORT)

build:                                ## production build of the web app (served by the API when present)
	cd apps/web && npm run build

typecheck:
	cd apps/web && npx tsc -b

test-api:
	cd services/mesher && $(PY) -m pytest -q

test: typecheck test-api

docker:
	docker compose up --build
