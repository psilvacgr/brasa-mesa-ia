FROM node:22-bookworm-slim AS web-build
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci --include=dev --no-audit --no-fund
COPY LICENSE ./
COPY scripts/release-files.txt ./scripts/
COPY app ./app
COPY lib ./lib
COPY public ./public
COPY web ./web
COPY vite.config.ts tsconfig.json postcss.config.mjs ./
RUN npm run build

FROM python:3.12-slim AS runtime
ARG BRASA_REVISION=""
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MESA_DB_PATH=/data/mesa.sqlite3 \
    FORWARDED_ALLOW_IPS=127.0.0.1,::1 \
    BRASA_REVISION=${BRASA_REVISION}
WORKDIR /app
RUN groupadd --gid 10001 brasa \
    && useradd --uid 10001 --gid brasa --no-create-home --shell /usr/sbin/nologin brasa \
    && install -d -m 0700 -o brasa -g brasa /data /data/backups
COPY server/requirements.txt ./server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt
COPY server/__init__.py server/app.py server/auth.py server/client_updates.py server/core.py server/deployment.py server/manage.py server/restaurant.py server/menu_images.py ./server/
COPY lib/mesa/personality.json ./server/personality.json
COPY lib/mesa/catalog.json ./server/catalog.json
COPY lib/mesa/drink-options.json ./server/drink_options.json
COPY --from=web-build /build/dist ./dist
COPY LICENSE ./
COPY scripts/release-files.txt ./scripts/
COPY deploy/healthcheck.py deploy/init_data.py deploy/restore_db.py deploy/package_client.py ./deploy/
COPY raspberry/README.md raspberry/brasa-mesa-cliente.service.example raspberry/client.py raspberry/config.example.json raspberry/install.sh raspberry/kiosk.sh raspberry/requirements.txt raspberry/start.sh raspberry/updater.py raspberry/install-managed.sh ./raspberry/
RUN mkdir -p /opt/brasa-updates \
    && python deploy/package_client.py --client-source /app/raspberry --web-dist /app/dist --output /opt/brasa-updates/client.zip \
    && chmod 0444 /opt/brasa-updates/client.zip \
    && rm -rf /app/raspberry
# Git checkouts may inherit umask 077 from the managed installer.
# Application sources must remain readable by the unprivileged runtime user.
RUN chmod -R a+rX /app
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "deploy/healthcheck.py"]
CMD ["uvicorn", "server.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log", "--proxy-headers"]
