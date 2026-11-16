# Lightweight Python 3.11 slim base
FROM python:3.11-slim

# Prevent pyc clutter and ensure realtime stdout logs
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# Copy dependency definition and install
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source code
COPY . .

# Cloud Run injects PORT environment variable (default 8080)
EXPOSE 8080

# Launch application
CMD ["python", "main.py"]
