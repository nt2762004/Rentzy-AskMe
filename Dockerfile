FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --system rentzy \
    && useradd --system --gid rentzy --home-dir /app --no-create-home rentzy

COPY --chown=rentzy:rentzy app/ ./app/
COPY --chown=rentzy:rentzy static/ ./static/

USER rentzy
EXPOSE 10000

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "10000", "--workers", "1"]
