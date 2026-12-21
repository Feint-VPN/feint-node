FROM python:3.11-slim

LABEL org.opencontainers.image.source="https://github.com/Feint-VPN/feint-node"
LABEL org.opencontainers.image.description="Feint VPN Node API - Automated VPN runtime management"
LABEL org.opencontainers.image.licenses="MIT"
LABEL org.opencontainers.image.title="Feint VPN Node"
LABEL org.opencontainers.image.vendor="Feint VPN"

WORKDIR /app

RUN useradd -m -u 1000 appuser && \
    chown -R appuser:appuser /app

COPY --chown=appuser:appuser requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=appuser:appuser src/ ./src/

USER appuser
ENV PYTHONPATH=/app/src
EXPOSE ${API_PORT:-8000}

# Run uvicorn; skip SSL when DEV_MODE=true
CMD ["sh", "-c", "if [ \"${DEV_MODE:-false}\" = \"true\" ]; then exec uvicorn main:app --host 0.0.0.0 --port ${API_PORT:-8000}; else exec uvicorn main:app --host 0.0.0.0 --port ${API_PORT:-8000} --ssl-keyfile ${TLS_KEY_PATH} --ssl-certfile ${TLS_CERT_PATH}; fi"]
