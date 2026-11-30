# Hospital-OS web image: gunicorn behind a TLS proxy (see docker-compose.yml and docs/OPERATIONS.md).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    DJANGO_STATIC_ROOT=/app/staticfiles AUDIT_ARCHIVE_DIR=/var/lib/hospitalos/audit-archives

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
# Static files are built into the image; the key below exists only for this build step.
RUN DJANGO_DEBUG=0 DJANGO_SECRET_KEY=build-only-not-a-secret-0123456789abcdefghijklmnop \
    python manage.py collectstatic --noinput \
 && useradd --system --uid 10001 --home /app hospitalos \
 && mkdir -p /var/lib/hospitalos/audit-archives && chown -R hospitalos /var/lib/hospitalos

USER hospitalos
EXPOSE 8000
ARG APP_RELEASE=dev
ENV APP_RELEASE=${APP_RELEASE}
ENTRYPOINT ["/app/deploy/entrypoint.sh"]
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "60", \
     "--access-logfile", "-", "--forwarded-allow-ips", "*"]
