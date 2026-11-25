FROM python:3.12-slim

# ffmpeg decodes every container the chat accepts (webm/opus, mp3, m4a, mp4, mkv)
# and normalises it to the 48 kHz mono the model expects.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models \
    VOICE_ISOLATOR_MODELS=/models

RUN pip install --no-cache-dir inworld-voice-isolation

WORKDIR /app
COPY app.py ./

RUN useradd --system --uid 10001 isolator \
 && mkdir -p /models \
 && chown -R isolator:isolator /app /models
USER isolator

EXPOSE 8002
CMD ["python", "app.py"]
