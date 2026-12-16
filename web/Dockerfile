FROM node:lts-alpine AS build
WORKDIR /code

COPY package*.json /code/
RUN npm ci --no-fund --no-audit

COPY index.html /code/
COPY public /code/public
COPY src /code/src
COPY sws.toml vite.config.mjs vitest.setup.js /code/

RUN npm run build && chmod -R a+rX /code/dist && chmod 0644 /code/sws.toml

FROM ghcr.io/static-web-server/static-web-server:2

COPY --from=build /code/dist /srv/www
COPY --from=build /code/sws.toml /etc/sws.toml

USER 1000:3000
EXPOSE 3000
CMD ["-w", "/etc/sws.toml"]
