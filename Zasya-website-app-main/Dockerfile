# Zasya server (API + website) as a container image, for Railway (docs/DEPLOY-RAILWAY.md) or any
# host that runs Docker images. Build from the repository root:   docker build -t zasya .
# Run it with a volume for the data:   docker run -p 8000:8000 -v zasya-data:/data zasya
#
# The image holds only the server's code, its face-detection model, the area boundaries
# (areas.json), the website (web/) and company.txt (public company details for the legal pages): no tests, no data, no config.env (.dockerignore keeps those out of the build too). Settings and
# secrets come from the host's environment variables when the container starts, never from here.
FROM python:3.13-slim-trixie

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# The unprivileged user the server runs as (see ZASYA_RUN_AS below), and its data folder.
RUN useradd --uid 10001 --user-group --no-create-home --home-dir /nonexistent --shell /bin/false zasya \
 && mkdir /data \
 && chown zasya:zasya /data

# The photo-moderation packages, at the versions the tests last passed with (constraints.txt).
# opencv-python-headless brings its own libraries: no apt packages needed on this base image.
COPY server/requirements.txt server/constraints.txt server/
RUN pip install --no-cache-dir -r server/requirements.txt -c server/constraints.txt

COPY server/*.py server/
COPY server/models/ server/models/
# The official aimag and district boundaries every report is placed in (areas.py).
COPY server/areas.json server/
COPY web/ web/
# The company that runs the service (public: the privacy, terms and support pages show it).
COPY company.txt ./

# Stop the build, rather than run with the photo checks quietly off, if OpenCV or the face model
# can't load (imaging.py also checks the model's SHA-256), or the boundaries can't be read.
RUN python -m compileall -q server \
 && python -c "import sys; sys.path.insert(0, 'server'); import server, imaging, areas; areas.shapes(); on, faces, why = imaging.status(); print('Photo checks:', why); sys.exit(0 if on and faces else 1)"

# ZASYA_DATA: database, photos and backups. On Railway a volume is mounted there (this file has
# no volume instruction: Railway refuses Dockerfiles that declare one). ZASYA_RUN_AS: the server
# starts as root only to give that volume, which the platform mounts owned by root, to the zasya
# user; it then runs as zasya before it reads any data or request (run_as in server.py).
# ZASYA_REQUIRE_VOLUME: the server refuses to start when /data is not a mounted volume, rather
# than keep the database and photos inside the container, where the next deploy would delete
# them (ZASYA_REQUIRE_VOLUME=0 allows that, for a throwaway test). The port comes from the PORT
# variable, which Railway sets (8000 without it).
ENV ZASYA_DATA=/data \
    ZASYA_RUN_AS=zasya \
    ZASYA_REQUIRE_VOLUME=1

# Memory (paid per GB on Railway). Every request runs in a thread of its own, and glibc gives
# threads separate memory pools (up to 8 per CPU of the host), each keeping what it once held;
# two pools are plenty for this server. NumPy's maths library would also start a thread per CPU.
ENV MALLOC_ARENA_MAX=2 \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1

EXPOSE 8000
CMD ["python", "server/server.py"]
