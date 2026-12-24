# Photo Locations API: ExifTool behind the OpenCloud proxy (see ../README.md).
FROM alpine:3.25
# apk upgrade: security fixes for the base image's own packages (busybox, OpenSSL, zlib, ...),
# also when the cached alpine image is older than the package repository
RUN apk upgrade --no-cache \
 && apk add --no-cache python3 py3-pillow exiftool tzdata \
 && adduser -D -H -u 10001 -s /sbin/nologin photoloc \
 && mkdir -p /data && chown photoloc:photoloc /data
COPY fast_meta.py photo_meta.py server.py /app/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data TMP_DIR=/tmp/photo-locations
USER photoloc
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
CMD ["python3", "-B", "/app/server.py"]
