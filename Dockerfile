# Ubuntu 22.04 + ESI OpenFOAM 2406 (from official apt repo) + Python FastAPI
FROM ubuntu:22.04

ARG DEBIAN_FRONTEND=noninteractive

# System dependencies + OpenFOAM apt repo
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates gnupg software-properties-common \
    python3 python3-pip python3-dev \
    && rm -rf /var/lib/apt/lists/*

# Add OpenFOAM 2406 repo and install
RUN curl -s https://dl.openfoam.com/add-debian-repo.sh | bash \
    && apt-get update \
    && apt-get install -y --no-install-recommends openfoam2406 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip3 install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 7888

# Source OF environment then run FastAPI
CMD ["/bin/bash", "-c", \
     "source /usr/lib/openfoam/openfoam2406/etc/bashrc 2>/dev/null || true; python3 vapor_server.py"]
