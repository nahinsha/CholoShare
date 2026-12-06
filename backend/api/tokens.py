from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken


def issue_session(user):
    refresh = RefreshToken.for_user(user)
    refresh['token_version'] = user.token_version
    access = refresh.access_token
    return str(access), str(refresh)


def rotate_refresh(raw_token):
    try:
        initial = RefreshToken(raw_token)
        user_id = initial[api_settings.USER_ID_CLAIM]
        with transaction.atomic():
            user = get_user_model().objects.select_for_update().get(
                **{api_settings.USER_ID_FIELD: user_id}
            )
            # Revalidate under the account lock so concurrent use of one refresh
            # token cannot rotate it twice.
            refresh = RefreshToken(raw_token)
            if refresh.get(api_settings.USER_ID_CLAIM) != user_id:
                raise AuthenticationFailed('The refresh session is no longer valid.')
            if refresh.get('token_version') != user.token_version:
                raise AuthenticationFailed('The refresh session is no longer valid.')
            if not user.is_active or user.status == 'ANONYMIZED':
                raise AuthenticationFailed('The refresh session is no longer valid.')
            if user.role in {'PASSENGER', 'DRIVER'} and user.phone_verified_at is None:
                raise AuthenticationFailed('The refresh session is no longer valid.')
            if settings.SIMPLE_JWT.get('ROTATE_REFRESH_TOKENS', False):
                if settings.SIMPLE_JWT.get('BLACKLIST_AFTER_ROTATION', False):
                    refresh.blacklist()
                refresh.set_jti()
                refresh.set_exp()
            access = refresh.access_token
            access['token_version'] = user.token_version
            return user, str(access), str(refresh)
    except get_user_model().DoesNotExist as exc:
        raise AuthenticationFailed('The refresh session is no longer valid.') from exc
    except TokenError as exc:
        raise AuthenticationFailed('The refresh session is no longer valid.') from exc


def registration_token(challenge):
    """Separate, one-route credential; intentionally not a SimpleJWT token."""
    return signing.dumps(
        {
            'purpose': challenge.purpose,
            'challenge_id': str(challenge.pk),
            'user_id': str(challenge.user_id),
        },
        salt='choloshares.registration.v1',
        compress=True,
    )


def validate_registration_token(raw_token):
    try:
        token = signing.loads(
            raw_token,
            salt='choloshares.registration.v1',
            max_age=timedelta(minutes=5).total_seconds(),
        )
    except signing.BadSignature as exc:
        raise AuthenticationFailed('The registration credential is invalid.') from exc
    if not isinstance(token, dict) or token.get('purpose') != 'PHONE_VERIFICATION':
        raise AuthenticationFailed('The registration credential is invalid.')
    return token


def set_refresh_cookie(response, token):
    response.set_cookie(
        settings.REFRESH_COOKIE_NAME,
        token,
        max_age=int(settings.SIMPLE_JWT['REFRESH_TOKEN_LIFETIME'].total_seconds()),
        httponly=True,
        secure=True,
        samesite='Lax',
        path='/api/v1/auth/',
    )


def clear_refresh_cookie(response):
    response.delete_cookie(
        settings.REFRESH_COOKIE_NAME,
        path='/api/v1/auth/',
        samesite='Lax',
    )
