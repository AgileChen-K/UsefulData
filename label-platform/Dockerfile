FROM python:3.13-slim
WORKDIR /app/label-platform
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
CMD ["python", "-Bu", "server.py"]
RUN sed -i "s|http://deb.debian.org|https://deb.debian.org|g" /etc/apt/sources.list.d/debian.sources && \
    apt-get update && apt-get install -y --no-install-recommends postgresql-client && \
    rm -rf /var/lib/apt/lists/*
