#!/bin/bash
echo "Start Django (Uvicorn)..."
uvicorn chatbot.asgi:application --host 0.0.0.0 --port 8011 --workers 1  --ws-ping-interval 10 --ws-ping-timeout 10

# echo "Start Celery Worker..."
# celery -A chatbot worker --loglevel=info &

# echo "Start Celery Beat..."
# celery -A chatbot beat --loglevel=info &
# # celery -A chatbot flower &

echo "All services started..."
wait