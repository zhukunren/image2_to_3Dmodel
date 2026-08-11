# Build the browser allowlist separately so the Python runtime does not need
# Node.js or the Vite toolchain at runtime.
FROM node:22.14.0-alpine3.21 AS frontend

WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci
COPY index.html accounts.html styles.css vite.config.js ./
COPY src ./src
COPY tools ./tools
RUN npm run build

FROM python:3.12.9-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

# Keep only the browser files and the Three.js modules required by the
# allowlisted FastAPI mounts. Build tooling and package caches stay in the
# discarded Node stage.
COPY --from=frontend /build/index.html ./index.html
COPY --from=frontend /build/accounts.html ./accounts.html
COPY --from=frontend /build/styles.css ./styles.css
COPY --from=frontend /build/src ./src
COPY --from=frontend /build/node_modules/three ./node_modules/three

COPY backend ./backend
COPY alembic ./alembic
COPY alembic.ini ./alembic.ini

RUN useradd --create-home --uid 10001 image2 \
    && mkdir -p /var/lib/image2 \
    && chown -R image2:image2 /app /var/lib/image2
USER image2

EXPOSE 8000
CMD ["python", "-m", "backend.serve"]
