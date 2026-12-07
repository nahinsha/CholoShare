from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.exceptions import TokenBackendError, TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.exceptions import TokenBackendError
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.state import token_backend
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken
from rest_framework_simplejwt.utils import datetime_from_epoch


def _ensure_session_marker(user, session_id, expires_at):
    marker = OutstandingToken.objects.filter(jti=session_id).first()
    if marker:
        if marker.user_id != user.pk:
            raise AuthenticationFailed('The refresh session is no longer valid.')
        if marker.expires_at < datetime_from_epoch(expires_at):
            marker.expires_at = datetime_from_epoch(expires_at)
            marker.save(update_fields=['expires_at'])
        return marker

    # Reuse SimpleJWT's outstanding-token and blacklist tables as a stable
    # per-session revocation marker; no account-wide version bump or new table.
    marker_token = AccessToken.for_user(user)
    marker_token['jti'] = session_id
    marker_token['token_type'] = 'session'
    marker_token['exp'] = expires_at
    return OutstandingToken.objects.create(
        user=user,
        jti=session_id,
        token=str(marker_token),
        created_at=timezone.now(),
        expires_at=datetime_from_epoch(expires_at),
    )


def session_is_blacklisted(session_id, user_id):
    if not session_id:
        return False
    return BlacklistedToken.objects.filter(
        token__jti=session_id,
        token__user_id=user_id,
    ).exists()


def blacklist_session(refresh, user):
    session_id = refresh.get('session_id')
    if not session_id:
        marker_token = AccessToken.for_user(user)
        session_id = marker_token['jti']
        refresh['session_id'] = session_id
    marker = _ensure_session_marker(user, session_id, refresh['exp'])
    BlacklistedToken.objects.get_or_create(token=marker)
    refresh.blacklist()


def refresh_for_logout(raw_token):
    # Validate signature and expiry while allowing a refresh token already
    # blacklisted by a concurrent rotation to identify its session family.
    try:
        payload = token_backend.decode(raw_token, verify=True)
    except TokenBackendError as exc:
        raise TokenError('The refresh session is invalid.') from exc
    if payload.get(api_settings.TOKEN_TYPE_CLAIM) != 'refresh':
        raise TokenError('A refresh token is required.')
    return RefreshToken(raw_token, verify=False)


def issue_session(user):
    refresh = RefreshToken.for_user(user)
    refresh['token_version'] = user.token_version
    marker_token = AccessToken.for_user(user)
    refresh['session_id'] = marker_token['jti']
    _ensure_session_marker(user, refresh['session_id'], refresh['exp'])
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
            session_id = refresh.get('session_id')
            if session_id and session_is_blacklisted(session_id, user.pk):
                raise AuthenticationFailed('The refresh session is no longer valid.')
            if not session_id:
                marker_token = AccessToken.for_user(user)
                session_id = marker_token['jti']
                refresh['session_id'] = session_id
            _ensure_session_marker(user, session_id, refresh['exp'])
            if not user.is_active or user.status == 'ANONYMIZED':
                raise AuthenticationFailed('The refresh session is no longer valid.')
            if user.role in {'PASSENGER', 'DRIVER'} and user.phone_verified_at is None:
                raise AuthenticationFailed('The refresh session is no longer valid.')
            if settings.SIMPLE_JWT.get('ROTATE_REFRESH_TOKENS', False):
                if settings.SIMPLE_JWT.get('BLACKLIST_AFTER_ROTATION', False):
                    refresh.blacklist()
                refresh.set_jti()
                refresh.set_exp()
                refresh.outstand()
            _ensure_session_marker(user, session_id, refresh['exp'])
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
        secure=settings.REFRESH_COOKIE_SECURE,
        samesite='Lax',
        path='/api/v1/auth/',
    )


def clear_refresh_cookie(response):
    response.delete_cookie(
        settings.REFRESH_COOKIE_NAME,
        path='/api/v1/auth/',
        samesite='Lax',
    )
