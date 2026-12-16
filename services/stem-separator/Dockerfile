FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# ffmpeg decodes every container the chat accepts and writes the two mp3 stems;
# ffprobe answers the duration before any work starts.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TORCH_HOME=/models \
    OMP_NUM_THREADS=2

# Torch first, from the CPU index: the PyPI Linux wheel bundles CUDA libraries
# this container can never use and costs two gigabytes of image. The NVIDIA
# overlay builds the same file with TORCH_INDEX_URL pointing at PyPI, where the
# wheel carries CUDA, and then reports device: cuda.
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir --index-url ${TORCH_INDEX_URL} \
      "torch==2.15.0" "torchaudio==2.11.1"

# Demucs is installed without its dependency list so pip cannot replace the torch
# build above with a CUDA one; its own requirements are listed explicitly.
RUN pip install --no-cache-dir --no-deps "demucs==4.0.1" \
 && pip install --no-cache-dir \
      dora-search einops julius lameenc openunmix pyyaml tqdm soundfile flask

WORKDIR /app
COPY app.py lifecycle.py entrypoint.sh ./

RUN useradd --system --uid 10002 stems \
 && chmod +x /app/entrypoint.sh \
 && mkdir -p /models \
 && chown -R stems:stems /app /models

EXPOSE 8003
ENTRYPOINT ["/app/entrypoint.sh"]
