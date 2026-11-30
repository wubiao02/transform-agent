FROM node:22-bookworm-slim AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY package.json package-lock.json ./
COPY apps/web/package.json ./apps/web/package.json
ARG NPM_REGISTRY=https://registry.npmjs.org
RUN npm ci --registry=${NPM_REGISTRY} --no-audit --no-fund
COPY apps/web ./apps/web
# Next.js rewrites 在构建时生成，必须使用容器内的 API 地址。
ARG API_INTERNAL_URL=http://transformer_load:8000
ENV API_INTERNAL_URL=${API_INTERNAL_URL}
RUN npm run build && npm prune --omit=dev

FROM node:22-bookworm-slim AS runtime
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1
COPY --from=build --chown=node:node /app ./
USER node
EXPOSE 3000
CMD ["npm", "run", "start", "--workspace", "apps/web"]
