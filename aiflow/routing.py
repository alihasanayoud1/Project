from django.urls import re_path
from aiflow.consumers.websoket import RealtimeWebSocketManager
from aiflow.consumers.not_found import NotFoundConsumer

websocket_urlpatterns = [
    re_path(r'ws', RealtimeWebSocketManager.as_asgi()),    
    re_path(r'^.*$', NotFoundConsumer.as_asgi()),
]