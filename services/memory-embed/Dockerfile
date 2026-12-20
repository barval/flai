# Lightweight CPU embedding sidecar for long-term memory (FastEmbed / ONNX).
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libgomp1 && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

ENV FASTEMBED_CACHE_PATH=/app/models \
    MEMORY_EMBED_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 \
    MEMORY_EMBED_PORT=8767

# Pre-download the ONNX model during the build for offline use at runtime.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding(model_name='sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2', cache_dir='/app/models')"

COPY app.py /app/app.py

EXPOSE 8767
HEALTHCHECK --interval=30s --timeout=10s --retries=3 --start-period=30s \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8767/health', timeout=5)"

CMD ["python3", "/app/app.py"]
