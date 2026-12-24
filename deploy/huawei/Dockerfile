# Build from the repository root. Only the mobile page and its JS/CSS go into the image.
FROM --platform=$BUILDPLATFORM node:22-alpine AS h5
WORKDIR /web
ARG NPM_REGISTRY=https://registry.npmjs.org
ENV npm_config_registry=$NPM_REGISTRY
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN --mount=type=cache,target=/pnpm npm install --global pnpm@9.10.0 --no-audit --no-fund && \
    pnpm install --store-dir=/pnpm --frozen-lockfile
COPY frontend/ ./
RUN node --input-type=module -e "import {build} from 'vite'; await build({publicDir:false,build:{rollupOptions:{input:'risk.html'}}})" \
    && test -s dist/risk.html && test ! -e dist/index.html

FROM python:3.12-slim-bookworm
WORKDIR /app
ARG PYPI_INDEX=https://pypi.org/simple
# Reuse the desktop lock, with only the web, auth, provider and lot storage dependencies.
# Shared lot validation imports the price-limit and strategy libraries even in cloud mode.
RUN --mount=type=cache,target=/root/.cache/pip \
    --mount=type=bind,source=backend/uv.lock,target=/tmp/uv.lock \
    --mount=type=bind,source=deploy/huawei/requirements.py,target=/tmp/requirements.py \
    python /tmp/requirements.py > /tmp/requirements.txt && \
    pip install --disable-pip-version-check --timeout 90 --only-binary=:all: \
        --index-url "$PYPI_INDEX" --require-hashes --no-deps -r /tmp/requirements.txt

ENV TZ=Asia/Shanghai PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    STATIC_DIR=/app/static DATA_DIR=/app/data TSP_DOCKER=1 TIERS_YAML=/app/tiers.yaml \
    TICKFLOW_ENV_FILE=/app/.env POLARS_MAX_THREADS=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
    PYTHONPATH=/app:/packages/tivelo-contracts/src:/packages/tivelo-data/src:/packages/tivelo-market-cn/src:/packages/tivelo-extensions/src
COPY packages/ /packages/
COPY LICENSE tiers.yaml ./
COPY frontend/package.json /frontend/package.json
COPY frontend/src/lib/stocks.json /frontend/src/lib/stocks.json
COPY backend/app/ ./app/
COPY --from=h5 /web/dist/ ./static/
RUN --mount=type=bind,source=scripts/check_distribution.py,target=/tmp/check_distribution.py \
    python /tmp/check_distribution.py ./app ./static /packages && \
    install -d -m 0700 -o 10001 -g 10001 /app/data
USER 10001:10001
# Include the normally lazy indicator path so a missing cloud dependency fails the build.
RUN python -c "from app.custom.portfolio_risk.cloud import app; from app.indicators.pipeline import compute_indicators; from app.plugins.fuyao.client import FuyaoClient; from app.services import webhook_adapter, workload"
EXPOSE 3018
CMD ["python", "-m", "uvicorn", "app.custom.portfolio_risk.cloud:app", "--host", "0.0.0.0", "--port", "3018", "--workers", "1", "--no-proxy-headers", "--no-access-log"]
