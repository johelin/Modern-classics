FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SHELF_DB=/data/shelf.db

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py books_seed.py ./
COPY static ./static

RUN useradd --create-home shelf && mkdir -p /data && chown shelf /data
USER shelf
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/books')"
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
