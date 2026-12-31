FROM python:3.13-alpine
RUN apk add --no-cache ffmpeg su-exec tini tzdata
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY VERSION LICENSE ./
COPY app app
COPY unraid/entrypoint.sh /entrypoint.sh
RUN chmod 755 /entrypoint.sh && python -m compileall -q app
ENV PYTHONUNBUFFERED=1 PUID=99 PGID=100 PORT=8385 CONFIG_DIR=/config
EXPOSE 8385
VOLUME /config
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD wget -qO- http://127.0.0.1:$PORT/api/health >/dev/null || exit 1
ENTRYPOINT ["/sbin/tini", "--", "/entrypoint.sh"]
