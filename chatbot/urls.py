from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from aiflow.views import health_check
from django.contrib.auth import views as auth_views
from aiflow.views import CustomLoginView

urlpatterns = [
    path('admin/', admin.site.urls),
    path('aiflow/', include('aiflow.urls')),
    path("accounts/login/",CustomLoginView.as_view(), name="login"),
    path('healthcheck', health_check, name='health_check'),
]

urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
# Serve media files in development
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)