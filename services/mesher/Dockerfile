FROM python:3.12-slim

# gmsh wheels link against OpenGL / X11 even in headless use, and against the OpenMP runtime (libgomp1, which the
# slim base image does not have: without it `import gmsh` fails); the OCP geometry kernel (cadquery-ocp-novtk) and the
# repair engine (mmgpy, which carries MMG's shared libraries in its wheel) need nothing beyond these
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglu1-mesa libgl1 libxrender1 libxcursor1 libxft2 libxinerama1 libxext6 libsm6 libice6 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# the pinned, hashed lock (make lock), as in CI and tests/agentic/setup_env.sh: the image runs the versions the tests ran
COPY services/mesher/requirements.lock ./requirements.lock
RUN pip install --no-cache-dir --require-hashes -r requirements.lock
# the three engines load in this image (gmsh, OpenCASCADE kernel, MMG): fail the build here, not in the first job
RUN python -c "import gmsh; print('gmsh', gmsh.__version__)" \
    && python -c "import OCP; print('OCP', OCP.__version__)" \
    && python -c "import mmgpy; print('mmgpy', mmgpy.__version__, 'MMG', mmgpy.MMG_VERSION)"

COPY services/mesher/ ./
# optional: the service client of the web app (make build-server) at /app/web-dist is served by the API
COPY apps/web/dist/ /app/web-dist/
ENV MESH0_WEB_DIST=/app/web-dist MESH0_DATA_DIR=/data
VOLUME ["/data"]
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "mesh0_mesher.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
