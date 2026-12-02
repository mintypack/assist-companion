FROM node:24-slim AS avatar
WORKDIR /avatar
COPY avatar/package.json avatar/package-lock.json ./
RUN npm ci
COPY avatar/ ./
RUN npm run build

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.13 /uv /uvx /bin/

# Node and npm from the avatar build stage let stdio MCP servers run through npx
COPY --from=avatar /usr/local/bin/node /usr/local/bin/node
COPY --from=avatar /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# tzdata provides the system time zone database used by zoneinfo; git lets uvx and npx
# install stdio MCP servers straight from a git repository
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git tzdata \
    && rm -rf /var/lib/apt/lists/*

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app
COPY backend/ /app/
RUN uv sync --frozen --no-dev
COPY --from=avatar /avatar/dist /app/stage

# Fixed UID so host directories mounted at /config and /data can be made writable for it
RUN useradd --create-home --uid 1000 companion \
    && mkdir /data \
    && chown companion:companion /data
USER companion

ENV COMPANION_CONFIG=/config/config.yaml \
    COMPANION_DATA=/data \
    COMPANION_CHARACTERS=/characters \
    COMPANION_STAGE=/app/stage

EXPOSE 8765
CMD ["uv", "run", "--no-sync", "companion"]
