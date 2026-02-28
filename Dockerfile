# ── Stage 1: build dependencies ─────────────────────────────────────────
FROM python:3.12-slim AS builder

WORKDIR /build

COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# ── Stage 2: production image ───────────────────────────────────────────
FROM python:3.12-slim

LABEL maintainer="SOC Team" \
      description="OTRS BOT - Asignador de Tickets (producción)"

# Instalar solo lo estrictamente necesario en runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl \
    && rm -rf /var/lib/apt/lists/*

# Copiar dependencias preinstaladas desde el builder
COPY --from=builder /install /usr/local

WORKDIR /app

# Copiar código fuente
COPY app.py config.py db.py schedule.py ./
COPY templates/ templates/
COPY static/ static/
COPY .env.example .env.example

# Crear directorios de datos que la app necesita en runtime
RUN mkdir -p historico planner

# Volúmenes para datos persistentes
VOLUME ["/app/historico", "/app/planner"]

# Usuario no-root para producción
RUN groupadd -r otrsbot && useradd -r -g otrsbot -d /app otrsbot \
    && chown -R otrsbot:otrsbot /app
USER otrsbot

EXPOSE 5050

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:5050/ || exit 1

# Gunicorn en producción: 1 worker + threads (la app usa estado en memoria)
CMD ["gunicorn", \
     "--bind", "0.0.0.0:5050", \
     "--workers", "1", \
     "--threads", "4", \
     "--timeout", "120", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "app:app"]
