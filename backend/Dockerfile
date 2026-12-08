FROM python:3.11-slim AS builder

WORKDIR /build

COPY pyproject.toml ./
COPY src ./src

RUN python -m pip wheel --no-cache-dir --wheel-dir /wheels .


FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system amoeba \
    && useradd --system --gid amoeba --create-home --home-dir /home/amoeba amoeba

WORKDIR /app

COPY --from=builder /wheels /wheels
RUN python -m pip install --no-cache-dir /wheels/*.whl \
    && rm -rf /wheels

USER amoeba

EXPOSE 8080

CMD ["sh", "-c", "uvicorn amoeba_api.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
