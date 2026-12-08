FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    SMELTER_RAG_DB=/app/data/smelter_furnace_rag.sqlite3 \
    SMELTER_RAG_POLICY=/app/configs/smelter_rag_policy.json \
    SMELTER_RAG_SEED=/app/configs/flash_sop_seed.json

WORKDIR /app

COPY pyproject.toml requirements.txt ./
COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY tests ./tests

RUN mkdir -p /app/data

EXPOSE 8000

CMD ["python3", "-m", "smelter_furnace_rag.server", "--host", "0.0.0.0", "--port", "8000"]
