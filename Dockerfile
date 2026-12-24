FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# FFmpeg and Opus are for music and audio
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc ffmpeg libopus0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt

# The bot doesn't run as root
RUN useradd -m -u 1000 vantiq
COPY --chown=vantiq:vantiq . .
RUN mkdir -p data logs && chown -R vantiq:vantiq /app
USER vantiq

CMD ["python", "main.py"]