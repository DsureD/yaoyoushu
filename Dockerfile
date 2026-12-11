FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DATA_DIR=/data APP_BIND=0.0.0.0 APP_PORT=8000
WORKDIR /srv/cabinet

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --system cabinet \
    && useradd --system --gid cabinet --home-dir /srv/cabinet cabinet \
    && install -d -m 0700 -o cabinet -g cabinet /data /data/photos

COPY app ./app
COPY tests ./tests
USER cabinet
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=8s \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/login', timeout=5).close()"]
CMD ["python", "-m", "app.main"]
