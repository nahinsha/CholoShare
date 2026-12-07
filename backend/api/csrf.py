from django.conf import settings
from django.http import HttpResponse
from django.middleware.csrf import CsrfViewMiddleware, get_token
from rest_framework.exceptions import PermissionDenied


def require_cookie_csrf(request):
    raw_request = request._request
    middleware = CsrfViewMiddleware(lambda req: HttpResponse())
    denied = middleware.process_view(raw_request, lambda req: None, (), {})
    if denied is not None:
        raise PermissionDenied('CSRF validation failed.')


def set_csrf_cookie(response, request):
    token = get_token(request._request)
    response.set_cookie(
        'csrftoken',
        token,
        httponly=False,
        secure=settings.CSRF_COOKIE_SECURE,
        samesite='Lax',
        path='/',
    )
