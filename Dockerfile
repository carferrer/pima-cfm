FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS dependencies
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir setuptools==80.9.0 wheel==0.45.1 \
    && python -m pip install --no-cache-dir --no-build-isolation --require-hashes \
       --target=/dependencies -r requirements.txt

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ARG BUILD_VERSION=2026.12.20.03
LABEL io.hass.version="$BUILD_VERSION" io.hass.type="addon" io.hass.arch="aarch64|amd64"
RUN groupadd --system pima && useradd --system --gid pima --no-create-home pima
COPY --from=dependencies /dependencies /opt/python
ENV PYTHONPATH=/opt/python PYTHONDONTWRITEBYTECODE=1 OPTIONS_FILE=/data/options.json
WORKDIR /app
COPY pima.py pima_config.py pima_server.py ./
COPY --chmod=755 run.sh /run.sh
# Bootstrap reads Supervisor's root-owned options and TLS keys; main() drops
# UID/GID and keeps only the configured serial device group before opening I/O.
CMD ["/run.sh"]
