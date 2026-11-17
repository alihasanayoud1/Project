# middleware.py

from django.http import JsonResponse
from django.urls import resolve, Resolver404

class NotFoundMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):

        try:
            resolve(request.path)
        except Resolver404:
            return JsonResponse({
                "success": False,
                "error": {
                    "code": 404,
                    "message": "Route not found",
                    "path": request.path
                }
            }, status=404)

        return self.get_response(request)