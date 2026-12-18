FROM python:3.12-slim
RUN pip install --no-cache-dir "pipecat-ai[openai,silero,websocket]==1.17.0" fastapi==0.123.0 \
      "uvicorn[standard]==0.38.0" trafilatura==2.0.0 httpx==0.28.1
RUN useradd -m -u 1000 nabu && mkdir -p /data && chown nabu:nabu /data
WORKDIR /app
COPY *.py *.toml /app/
USER nabu
CMD ["python", "bot.py"]
