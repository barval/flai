# services/code-interpreter — optional CPU sandbox for the run_python chat tool.
#
# The container is a process boundary, not the whole policy: every run is a
# non-root subprocess with CPU, address-space, file-size and descriptor limits,
# in a fresh temporary workspace. The compose file keeps it on an internal
# network shared only with `web` and drops every capability.
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    MPLBACKEND=Agg

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py ./

RUN useradd --system --uid 10005 --shell /usr/sbin/nologin coder \
 && chown -R coder:coder /app
USER coder

EXPOSE 8031

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import os, urllib.request; req=urllib.request.Request('http://127.0.0.1:8031/health', headers={'Authorization': 'Bearer '+os.getenv('CODE_INTERPRETER_API_TOKEN','')}); urllib.request.urlopen(req, timeout=3)" || exit 1

CMD ["gunicorn", "--workers", "1", "--threads", "4", "--timeout", "700", "--bind", "0.0.0.0:8031", "app:app"]
