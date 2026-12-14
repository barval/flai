# WeMM-Video runtime sidecar.
#
# The runtime is Tencent's own `wemm-native` — a pinned llama.cpp with the
# `wemm_audio` architecture — so it cannot come from the app's llama-swap image
# and is built here. The build fetches the repository at a fixed commit and the
# llama.cpp revision its own lock file names; a floating branch would move the
# engine under a release.
#
#   docker build --build-arg BACKEND=cuda --build-arg CUDA_ARCHITECTURES=120 services/wemm
#   docker build --build-arg BACKEND=cpu  --build-arg RUNTIME_IMAGE=ubuntu:24.04 services/wemm

ARG RUNTIME_IMAGE=ubuntu:24.04
ARG BUILDER_IMAGE=ubuntu:24.04

FROM ${BUILDER_IMAGE} AS builder
ARG WEMM_COMMIT=c076ad2b6b58d5233e5d103f5b0d504755898d1c
ARG BACKEND=cpu
ARG CUDA_ARCHITECTURES=120
RUN apt-get update \
    && apt-get install -y --no-install-recommends git cmake build-essential python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN git clone https://github.com/Tencent/WeMM-Video.git /src \
    && git -C /src checkout "${WEMM_COMMIT}"
# The CUDA toolkit image ships the driver stub as libcuda.so, while llama.cpp
# links its executables against libcuda.so.1; without the alias the link fails
# with "undefined reference to cuMemCreate" (measured 2026-12-10).
RUN if [ "${BACKEND}" = "cuda" ]; then \
        ln -sf /usr/local/cuda/lib64/stubs/libcuda.so /usr/lib/x86_64-linux-gnu/libcuda.so.1; \
    fi \
    && cd /src \
    && python3 native/build.py --backend "${BACKEND}" \
        $( [ "${BACKEND}" = "cuda" ] && echo "--cuda-architectures ${CUDA_ARCHITECTURES}" ) --jobs 6

FROM ${RUNTIME_IMAGE}
# The final stage redeclares the build argument in its own scope, so its default
# decides which runtime gets copied. The CPU runtime is the default; the NVIDIA
# overlay passes BACKEND=cuda (measured 2026-12-14: a cuda default here made the
# CPU image look for install-cuda and fail the build).
ARG BACKEND=cpu
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg python3 python3-pip ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=builder /src/native/install-${BACKEND} /opt/wemm
COPY requirements.txt /app/requirements.txt
RUN pip install --break-system-packages --no-cache-dir -r /app/requirements.txt
COPY app.py /app/app.py
WORKDIR /app
ENV WEMM_BIN=/opt/wemm/bin/wemm-native \
    WEMM_MODEL=/models/wemm/language.gguf \
    WEMM_MMPROJ=/models/wemm/mmproj.gguf \
    WEMM_AUDIO=/models/wemm/audio.gguf \
    WEMM_GPU_LAYERS=0 \
    WEMM_PORT=8020
EXPOSE 8020
CMD ["gunicorn", "-b", "0.0.0.0:8020", "-w", "1", "--timeout", "901", "app:app"]
