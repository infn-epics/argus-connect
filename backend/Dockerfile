# Python from Google's Docker Hub mirror, as the Knowledge Hub's image: Docker Hub limits anonymous pulls by address.
FROM mirror.gcr.io/library/python:3.12-slim-trixie

LABEL org.opencontainers.image.title="ARGUS Connect"
LABEL org.opencontainers.image.description="Conversations, announcements and the operational feed of an EPIK8s facility"

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Not devtools: its sign-in lets anybody be anybody (.dockerignore keeps it out of the build altogether).
COPY app app
COPY alembic alembic
COPY alembic.ini .

RUN groupadd --system --gid 10001 connect \
    && useradd --system --uid 10001 --gid 10001 --home-dir /tmp --no-create-home --shell /usr/sbin/nologin connect
USER 10001:10001

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# Last, so that a new version does not rebuild the layers above. GET /v1/meta says it.
ARG CONNECT_VERSION=dev
ENV CONNECT_VERSION=$CONNECT_VERSION

EXPOSE 8080
# One process: replicas are pods. A frame of a client is at most 16 KB (app/routers/ws.py). When it stops, it tells the
# clients to connect again and gives requests 20 seconds to end.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--ws-max-size", "65536", "--timeout-graceful-shutdown", "20"]
