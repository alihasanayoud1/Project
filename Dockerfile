# Dockerfile
FROM python:3.12

WORKDIR /app
# Install dependencies
RUN apt-get update && apt-get install -y \
    libgl1 \
    libgl1-mesa-dri \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --upgrade pip
COPY requirements.txt /app/

RUN pip install --no-cache-dir -r requirements.txt

RUN apt-get update && apt-get install -y cron
RUN apt-get update && apt-get install -y netcat-openbsd

COPY . /app/
RUN python manage.py collectstatic --noinput
RUN chmod +x start.sh

CMD ["/app/start.sh"]
