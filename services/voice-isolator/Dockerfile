FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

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
# The NVIDIA overlay builds the same file with TORCH_INDEX_URL pointing at
# PyPI, where the Linux wheel bundles CUDA; every other target keeps the CPU
# wheel, which is two gigabytes smaller and cannot use a card anyway.
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir --index-url ${TORCH_INDEX_URL} \
      "torch==2.15.0" "torchaudio==2.11.1" \
 && pip install --no-cache-dir flask==3.1.3 inworld-voice-isolation==1.0.0

WORKDIR /app
COPY app.py lifecycle.py entrypoint.sh ./

# No USER: the container starts as root only long enough for the entrypoint to
# hand the bind-mounted weights directory to the service user, then drops to it.
RUN useradd --system --uid 10001 isolator \
 && chmod +x /app/entrypoint.sh \
 && mkdir -p /models \
 && chown -R isolator:isolator /app /models

EXPOSE 8002
ENTRYPOINT ["/app/entrypoint.sh"]
