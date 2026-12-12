# AMPI as a container, e.g. on a Synology NAS (Container Manager) or any Docker host
FROM python:3.12-slim

# openssh-client: optional voice chain over SSH; ffmpeg: camera images of Bambu X1/H2/P2 via RTSPS
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY ampi ./ampi
RUN pip install --no-cache-dir .

ENV AMPI_DATA=/data \
    AMPI_HOST=0.0.0.0 \
    AMPI_PORT=8770
VOLUME ["/data"]
EXPOSE 8770
CMD ["ampi", "serve"]
