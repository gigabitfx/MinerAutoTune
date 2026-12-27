FROM python:3.14-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
# So that it can run as another user, as on Umbrel.
RUN mkdir -p data logs && chown 1000:1000 data logs

# The settings are in a folder of their own, and the output appears at once.
ENV MINER_IN_DOCKER=1 MINER_CONFIG=data/config.json PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

EXPOSE 5000

CMD ["python", "main.py", "headless"]
