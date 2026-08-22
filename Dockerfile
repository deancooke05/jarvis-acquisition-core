FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --system jarvis-acq && useradd --system --gid jarvis-acq --home /app jarvis-acq
WORKDIR /app
COPY pyproject.toml uv.lock README.md alembic.ini ./
COPY alembic ./alembic
COPY profiles ./defaults/profiles
COPY knowledge ./defaults/knowledge
COPY src ./src
COPY deploy/docker-entrypoint.sh /usr/local/bin/jarvis-acq-entrypoint
RUN python -m pip install uv==0.11.2 \
    && uv export --frozen --no-dev --no-emit-project --output-file /tmp/requirements.txt \
    && python -m pip install -r /tmp/requirements.txt \
    && python -m pip install --no-deps . \
    && python -m pip uninstall --yes uv \
    && rm /tmp/requirements.txt
RUN chmod 755 /usr/local/bin/jarvis-acq-entrypoint \
    && mkdir -p /app/data /app/logs /app/backups /app/downloads /app/config/profiles /app/config/knowledge \
    && chown -R jarvis-acq:jarvis-acq /app
USER jarvis-acq
EXPOSE 8788
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8788/api/v1/health', timeout=3).read()"]
ENTRYPOINT ["jarvis-acq-entrypoint"]
CMD ["jarvis-acq", "serve", "--host", "0.0.0.0", "--port", "8788"]
