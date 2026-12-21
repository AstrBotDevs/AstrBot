FROM --platform=$BUILDPLATFORM python:3.12-slim-bookworm AS version
WORKDIR /src
COPY pyproject.toml ./
COPY astrbot/__init__.py ./astrbot_init.py
COPY astrbot/core/dashboard_dist_validation.py ./
RUN python -c "import pathlib, tomllib; from dashboard_dist_validation import verify_package_version; version = tomllib.loads(pathlib.Path('pyproject.toml').read_text(encoding='utf-8'))['project']['version']; verify_package_version(version, 'astrbot_init.py'); print('v' + version)" > /version

FROM --platform=$BUILDPLATFORM node:24.13.0-bookworm-slim AS dashboard-builder
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /AstrBot
RUN corepack enable
COPY dashboard/package.json dashboard/pnpm-lock.yaml dashboard/pnpm-workspace.yaml ./dashboard/
RUN cd dashboard && pnpm install --frozen-lockfile
COPY dashboard ./dashboard
COPY astrbot/core/utils/t2i/template/shiki_runtime.iife.js ./astrbot/core/utils/t2i/template/shiki_runtime.iife.js
COPY --from=version /version /tmp/project-version
RUN cd dashboard \
    && pnpm run build \
    && mkdir -p dist/assets \
    && cp /tmp/project-version dist/assets/version

FROM python:3.12-slim-bookworm AS python-base
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    build-essential \
    python3-dev \
    libffi-dev \
    libssl-dev \
    ca-certificates \
    bash \
    ffmpeg \
    libavcodec-extra \
    fonts-noto-cjk \
    curl \
    gnupg \
    git \
    ripgrep \
    tini \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

FROM python-base AS python-builder
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build

# Bootstrap pip from the hash-verified wheel before downloading other packages.
RUN python -m pip install --no-cache-dir \
    "pip @ https://files.pythonhosted.org/packages/3f/06/3e4420302363fbb71be3c7f35ce042f54bfca330e3e66b3a2e3c4cca579f/pip-26.2.2-py3-none-any.whl#sha256=fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70" \
    && python -m pip install --no-cache-dir "uv==0.13.15"

COPY pyproject.toml uv.lock README.md ./
RUN uv export --format requirements.txt --output-file /tmp/requirements.txt --frozen --no-dev --no-emit-project

RUN python -m venv /opt/venv \
    && uv pip install --python /opt/venv/bin/python --no-cache-dir -r /tmp/requirements.txt \
    && uv pip install --python /opt/venv/bin/python --no-cache-dir "uv==0.13.15" \
    && uv pip install --python /opt/venv/bin/python --no-cache-dir --upgrade "certifi>=2026.10.19" "pip>=26.2.2"

COPY . /AstrBot
RUN uv pip install --python /opt/venv/bin/python --no-cache-dir -e /AstrBot --no-deps \
    && rm -rf /AstrBot/dashboard /AstrBot/astrbot/dashboard/dist /AstrBot/uv.lock

FROM python-base AS runtime
WORKDIR /AstrBot

RUN curl -fsSL https://deb.nodesource.com/setup_24.x | bash - \
    && apt-get install -y --no-install-recommends nodejs=24.13.0-1nodesource1 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*
COPY --from=python-builder /opt/venv /opt/venv
COPY --from=python-builder /AstrBot /AstrBot
COPY --from=dashboard-builder /AstrBot/dashboard/dist /AstrBot/astrbot/dashboard/dist

ENV VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

RUN touch /AstrBot/.astrbot

EXPOSE 6185

ENTRYPOINT ["/usr/bin/tini", "-s", "--"]
CMD ["python", "main.py"]
