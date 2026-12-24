FROM node:22-trixie-slim

# Install OS libraries only. The packaged CLI must provision its own runtime and browser.
ARG PLAYWRIGHT_VERSION
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates libatomic1 \
    && npx --yes "playwright@${PLAYWRIGHT_VERSION}" install-deps chromium \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /consumer
COPY package.json packed.mjs ./
COPY *.tgz ./cli.tgz
USER node
