# syntax=docker/dockerfile:1
# Refresh this digest deliberately when updating the Python/Debian base image.
FROM python:3.12-slim-bookworm@sha256:62ed8e07e544e8555c5d93748d5275015136b7f5c52b5e8679b4de339c3779d3 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH="/opt/venv/bin:${PATH}"

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

FROM base AS builder
WORKDIR /build
COPY requirements.txt requirements-security.txt requirements.snapshot.txt ./

# Install the CPU wheel separately, so ordinary application installation does
# not pull NVIDIA/CUDA libraries into a CPU-only deployment. Dependencies are
# resolved in the following install, using the same reviewed constraints as CI.
RUN python -m venv /opt/venv \
    && python -m pip install --upgrade pip setuptools -c requirements-security.txt -c requirements.snapshot.txt \
    && python -m pip install --no-deps --index-url https://download.pytorch.org/whl/cpu "torch==2.14.1" \
    && python -m pip install -r requirements.txt -c requirements.snapshot.txt \
    && python -m pip check

FROM base AS runtime
ENV APP_ENV=production \
    HF_HOME=/home/gramsevak/.cache/huggingface \
    OMP_NUM_THREADS=2 \
    MKL_NUM_THREADS=2

RUN groupadd --gid 10001 gramsevak \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin gramsevak \
    && mkdir -p /state /uploads /knowledge /home/gramsevak/.cache/huggingface \
    && chown -R 10001:10001 /state /uploads /home/gramsevak/.cache

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY app/ ./app/

USER 10001:10001
EXPOSE 9000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "9000", "--no-proxy-headers", "--no-access-log", "--no-server-header"]
