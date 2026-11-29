FROM node:20-alpine AS build
WORKDIR /web
COPY platform/web/package.json platform/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY platform/web .
# Same origin behind Caddy: the browser calls /api, which Caddy forwards to the platform API.
ARG NEXT_PUBLIC_API_URL=/api
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM node:20-alpine
WORKDIR /web
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1
COPY --from=build /web/.next .next
COPY --from=build /web/node_modules node_modules
COPY --from=build /web/package.json package.json
USER node
EXPOSE 3000
CMD ["npx", "next", "start", "-p", "3000"]
