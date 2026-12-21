# services/docling — optional CPU sidecar for structured PDF/DOCX extraction.
#
# Docling carries its own layout/table/OCR models. They are cached in the
# mounted /models volume on first use; the web application keeps its existing
# extraction path as the fallback when this container is not running.
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models \
    XDG_CACHE_HOME=/tmp/.cache \
    HOME=/tmp

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        curl \
        libgl1 \
        libglib2.0-0 \
        libgomp1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py ./
COPY entrypoint.sh ./

RUN useradd --system --uid 10004 --shell /usr/sbin/nologin docling \
 && chmod +x /app/entrypoint.sh \
 && mkdir -p /models \
 && chown -R docling:docling /app /models

EXPOSE 8030

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS -H "Authorization: Bearer ${DOCLING_API_TOKEN}" http://127.0.0.1:8030/health || exit 1

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["gunicorn", "--workers", "1", "--threads", "2", "--timeout", "900", "--bind", "0.0.0.0:8030", "app:app"]
