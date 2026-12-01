# Wake word training + reference tools. Build: just train-image. Run: just train-run CMD...
FROM python:3.11-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends \
        git wget unzip ffmpeg build-essential \
    && rm -rf /var/lib/apt/lists/*

# CPU-only torch first, so nothing below pulls the CUDA build
RUN pip install --no-cache-dir torch torchaudio --index-url https://download.pytorch.org/whl/cpu

RUN pip install --no-cache-dir \
        'git+https://github.com/whatsnowplaying/audio-metadata@d4ebb238e6a401bb1a5aaaac60c9e2b3cb30929f' \
        'git+https://github.com/OHF-Voice/micro-wake-word@4665173cd35f1cff9a61e06fc427f124766c488e' \
        'git+https://github.com/rhasspy/piper-sample-generator@2971426a55072f7d22fec416ca7800df8bd23207' \
        pymicro-features==2.0.2 \
        tflite-micro==0.dev20261130192248 \
        tflite==2.18.0 \
        scipy

# piper_train isn't in the package; the generator imports it from the source tree
RUN git clone -q https://github.com/rhasspy/piper-sample-generator /opt/piper \
    && git -C /opt/piper checkout -q 2971426a55072f7d22fec416ca7800df8bd23207
ENV PYTHONPATH=/opt/piper

# piper's LibriTTS-R generator (many speakers, for variety)
RUN mkdir -p /opt/piper/models && wget -q -O /opt/piper/models/en_US-libritts_r-medium.pt \
        https://github.com/rhasspy/piper-sample-generator/releases/download/v2.0.0/en_US-libritts_r-medium.pt

# pymicro-features' C sources: the audio frontend we port and dump tables from
RUN cd /tmp && pip download --no-cache-dir --no-binary :all: --no-deps pymicro-features==2.0.2 \
    && mkdir /opt/pmf && tar -xzf pymicro_features-2.0.2.tar.gz -C /opt/pmf --strip-components=1 \
    && rm pymicro_features-2.0.2.tar.gz

ENV NUMBA_CACHE_DIR=/tmp/numba MPLCONFIGDIR=/tmp/mpl

# TFLite-Micro source at the commit the pinned tflite-micro wheel was built from: its headers
# generate the int8 LOGISTIC/QUANTIZE lookup tables (training/lut.cc) exactly.
RUN git init -q /opt/tflm && cd /opt/tflm \
    && git fetch -q --depth 1 https://github.com/tensorflow/tflite-micro 57bd10c0305c00b8d2a7df3d6c84bb6bf5fd5703 \
    && git checkout -q FETCH_HEAD
