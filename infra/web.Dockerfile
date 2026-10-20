# Frontend: install -> (test) -> build -> nginx. `docker build --target test` runs typecheck + unit tests.
FROM node:24.22.0-bookworm-slim AS deps
WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci --no-audit --no-fund

FROM deps AS source
COPY apps/web/ ./

FROM source AS test
RUN npm run typecheck && npm test

FROM source AS build
RUN npm run build

FROM nginx:1.30.6-alpine AS runtime
COPY infra/nginx/default.conf /etc/nginx/conf.d/default.conf
COPY --from=build /web/dist /usr/share/nginx/html
EXPOSE 8080
