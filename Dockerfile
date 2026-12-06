FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --require-hashes -r requirements.txt
COPY src ./src
RUN useradd --create-home agent && mkdir /data && chown agent /data
ENV PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1
USER agent
EXPOSE 8765
CMD ["python", "-m", "voice_agent.cli", "serve", "--data", "/data", "--host", "0.0.0.0"]
