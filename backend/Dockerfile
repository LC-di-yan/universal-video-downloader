# syntax=docker/dockerfile:1
FROM node:24.14.1-bookworm-slim AS node_runtime
FROM python:3.12.12-slim-trixie
ARG FFMPEG_MAJOR=7
ARG FFMPEG_DEB_VERSION
ARG DEBIAN_PACKAGES_URL=https://deb.debian.org/debian
ARG DEBIAN_SECURITY_URL=https://deb.debian.org/debian-security
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=node_runtime /usr/local/bin/node /usr/local/bin/node
RUN case "$DEBIAN_PACKAGES_URL $DEBIAN_SECURITY_URL" in https://*\ https://*) ;; *) exit 1 ;; esac \
    && printf 'Types: deb\nURIs: %s\nSuites: trixie trixie-updates\nComponents: main\nSigned-By: /usr/share/keyrings/debian-archive-keyring.gpg\n\nTypes: deb\nURIs: %s\nSuites: trixie-security\nComponents: main\nSigned-By: /usr/share/keyrings/debian-archive-keyring.gpg\n' "$DEBIAN_PACKAGES_URL" "$DEBIAN_SECURITY_URL" > /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends ca-certificates ffmpeg${FFMPEG_DEB_VERSION:+=$FFMPEG_DEB_VERSION} \
    && ffmpeg -version | head -1 | grep -E "^ffmpeg version (${FFMPEG_MAJOR}\.|[0-9]+:${FFMPEG_MAJOR}\.)" \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 app && useradd -u 10001 -g app -M -s /usr/sbin/nologin app \
    && install -d -m 0750 -o app -g app /var/lib/viddown/data /var/lib/viddown/media
COPY backend/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --require-hashes -r requirements.txt
COPY backend/*.py /app/
COPY backend/media /app/media
USER 10001:10001
EXPOSE 8000
CMD ["python", "main.py"]
