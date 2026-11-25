FROM python:3.12-slim

# ffmpeg decodes every container the chat accepts (webm/opus, mp3, m4a, mp4, mkv)
# and normalises it to the 48 kHz mono the model expects.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models \
    VOICE_ISOLATOR_MODELS=/models \
    # The compose limit is 2 CPUs; torch spawning one thread per host core
    # over-subscribes the quota and was measured to need more memory than the
    # same run with a matching thread count.
    OMP_NUM_THREADS=2

# Torch from the CPU index: the PyPI wheel for Linux bundles CUDA libraries this
# container can never use, and it costs two gigabytes of image. The package's own
# requirement (torch>=2.1) is already satisfied by this build, so pip keeps it.
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu \
      "torch>=2.1" "torchaudio>=2.1" \
 && pip install --no-cache-dir flask inworld-voice-isolation

WORKDIR /app
COPY app.py entrypoint.sh ./

# No USER: the container starts as root only long enough for the entrypoint to
# hand the bind-mounted weights directory to the service user, then drops to it.
RUN useradd --system --uid 10001 isolator \
 && chmod +x /app/entrypoint.sh \
 && mkdir -p /models \
 && chown -R isolator:isolator /app /models

EXPOSE 8002
ENTRYPOINT ["/app/entrypoint.sh"]
