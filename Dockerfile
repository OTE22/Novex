ARG WHEEL_SOURCE=scratch
FROM ${WHEEL_SOURCE} AS wheelhouse
FROM python:3.12-slim
WORKDIR /app
ARG PIP_NO_INDEX
ARG REQUIREMENTS_FILE=requirements.txt
COPY ${REQUIREMENTS_FILE} /app/requirements.txt
RUN --mount=type=bind,from=wheelhouse,target=/wheels,ro --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --timeout 120 --require-hashes --find-links=/wheels -r requirements.txt
COPY src ./src
COPY frontend ./frontend
RUN useradd --create-home agent && mkdir /data && chown agent /data
ENV PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1
USER agent
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8765/health/ready', timeout=3)"
CMD ["python", "-m", "voice_agent.cli", "serve", "--data", "/data", "--host", "0.0.0.0"]
