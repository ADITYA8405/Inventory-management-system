# syntax=docker/dockerfile:1
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Run the app as an unprivileged user, not root.
RUN useradd --create-home --uid 1000 app

WORKDIR /app

# development | production. compose.yaml builds with "development".
ARG REQUIREMENTS=production
COPY requirements/ requirements/
RUN pip install -r requirements/${REQUIREMENTS}.txt

# Code stays owned by root: the "app" user can read it but not change it
# (nothing in the app writes to /app: no uploads, no bytecode files).
COPY . .

# Production images ship pre-collected static files for WhiteNoise. The
# placeholder values exist only for this build step: they are not written to
# the image environment, and at runtime the real variables are still required.
RUN if [ "$REQUIREMENTS" = "production" ]; then \
      DJANGO_SETTINGS_MODULE=config.settings.production \
      DJANGO_SECRET_KEY=build-only DJANGO_ALLOWED_HOSTS=build \
      DB_NAME=build DB_USER=build DB_PASSWORD=build \
      python manage.py collectstatic --noinput; \
    fi

USER app

EXPOSE 8000

# Production default. Run `python manage.py migrate` as a separate release
# step so multiple web processes don't race on schema changes.
ENV DJANGO_SETTINGS_MODULE=config.settings.production

# Liveness only: Gunicorn answers and Django handles a request (no database
# query). See docker/healthcheck.py.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "/app/docker/healthcheck.py"]

# Access and error logs go to stdout/stderr for the container runtime to collect.
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", \
     "--access-logfile", "-", "--error-logfile", "-"]
