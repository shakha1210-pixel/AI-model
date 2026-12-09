FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY runner.py /app/runner.py

RUN groupadd --system --gid 10001 runner \
    && useradd --system --uid 10001 --gid runner --no-create-home runner

USER 10001:10001
ENTRYPOINT ["python", "-I", "/app/runner.py"]
