#!/bin/bash

NAMESPACE="kaion-chat-service"
LOCAL_DIR="./pods_log" 

mkdir -p $LOCAL_DIR

for pod in $(kubectl get pods -n $NAMESPACE -o jsonpath='{.items[*].metadata.name}'); do
    echo "Copying from $pod"

    kubectl cp -n $NAMESPACE $pod:/app/logs/app.log \
        $LOCAL_DIR/${pod}-app.log 2>/dev/null

done