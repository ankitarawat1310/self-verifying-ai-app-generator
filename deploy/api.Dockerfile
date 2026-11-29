# Platform API + workers. The workers run the gate with Docker, so this image has the Docker CLI and talks to
# the host's Docker engine through its socket (see deploy/README.md for what that means for isolation).
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gnupg git \
    && install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc \
    && echo "deb [signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian bookworm stable" \
       > /etc/apt/sources.list.d/docker.list \
    && apt-get update && apt-get install -y --no-install-recommends docker-ce-cli docker-compose-plugin \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY contracts contracts
COPY orchestrator orchestrator
COPY ml/repair_api ml/repair_api
COPY platform/api platform/api
RUN pip install --no-cache-dir ./contracts ./orchestrator ./ml/repair_api ./platform/api
ENV SVAGA_RUNS_DIR=/data/runs SVAGA_GATE_RUNNER=docker
EXPOSE 8000
HEALTHCHECK CMD curl -fsS http://localhost:8000/health || exit 1
CMD ["uvicorn", "svaga_platform.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
