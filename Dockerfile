FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SHELF_DB=/data/shelf.db

COPY --from=ghcr.io/astral-sh/uv:0.9.26 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml .
RUN uv pip install --system --no-cache -r pyproject.toml

COPY main.py books_seed.py goodreads.py ./
COPY static ./static

RUN useradd --create-home shelf && mkdir -p /data && chown shelf /data
USER shelf
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/session')"
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
