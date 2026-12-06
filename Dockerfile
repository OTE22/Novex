ARG WHEEL_SOURCE=scratch
FROM ${WHEEL_SOURCE} AS wheelhouse
FROM python:3.12-slim
WORKDIR /app
ARG PIP_NO_INDEX
COPY requirements.txt .
RUN --mount=type=bind,from=wheelhouse,target=/wheels,ro --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --timeout 120 --require-hashes --find-links=/wheels -r requirements.txt
COPY src ./src
COPY frontend ./frontend
RUN useradd --create-home agent && mkdir /data && chown agent /data
ENV PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1
USER agent
EXPOSE 8765
CMD ["python", "-m", "voice_agent.cli", "serve", "--data", "/data", "--host", "0.0.0.0"]
