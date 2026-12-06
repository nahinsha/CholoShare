"""Challenge-based OTP operations for the approved AUTH-02/AUTH-03 flow."""

from datetime import timedelta
import hashlib
import importlib
import secrets

from django.conf import settings
from django.core.cache import cache
from django.contrib.auth.hashers import check_password, make_password
from django.db import connection, transaction
from django.utils import timezone
from rest_framework.exceptions import APIException

from .models import OtpChallenge, UserAccount
from api.tokens import registration_token


GENERIC_FAILURE = 'The verification request could not be completed.'
HANDLE_PREFIX = 'choloshares:otp-operation:'


class OtpDeliveryUnavailable(APIException):
    status_code = 503
    default_detail = 'OTP delivery is temporarily unavailable.'
    default_code = 'SERVICE_UNAVAILABLE'


class OtpRateLimited(APIException):
    status_code = 429
    default_detail = 'The request could not be completed at this time.'
    default_code = 'RATE_LIMITED'


class _RateLimitRejected(Exception):
    pass


def _counter_key(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _new_noop_handle():
    return secrets.token_urlsafe(32)


def _shared_cache_required():
    backend = settings.CACHES.get('default', {}).get('BACKEND', '')
    if not settings.DEBUG and backend.endswith('LocMemCache'):
        raise OtpDeliveryUnavailable()


def _take_counter(scope, key, seconds, maximum, now):
    """Atomically use a fixed-window counter, including concurrent first use."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO rate_limit_counter
                (scope, key, window_started_at, window_seconds, request_count)
            VALUES (%s, %s, %s, %s, 1)
            ON CONFLICT (scope, key) DO UPDATE SET
                window_started_at = CASE
                    WHEN rate_limit_counter.window_started_at
                         + make_interval(secs => rate_limit_counter.window_seconds) <= %s
                    THEN %s ELSE rate_limit_counter.window_started_at END,
                window_seconds = EXCLUDED.window_seconds,
                request_count = CASE
                    WHEN rate_limit_counter.window_started_at
                         + make_interval(secs => rate_limit_counter.window_seconds) <= %s
                    THEN 1
                    ELSE rate_limit_counter.request_count + 1 END
            WHERE rate_limit_counter.window_started_at
                      + make_interval(secs => rate_limit_counter.window_seconds) <= %s
               OR rate_limit_counter.request_count < %s
            RETURNING request_count
            """,
            [scope, key, now, seconds, now, now, now, now, maximum],
        )
        row = cursor.fetchone()
    if row is None:
        return False
    count = row[0]
    return count <= maximum


def _reserve_otp_limits(*, ip_key, phone_key, now):
    """Count a send in its own leaf-resource transaction and fixed lock order."""
    try:
        with transaction.atomic():
            cooldown_allowed = _take_counter('OTP_COOLDOWN', phone_key, 60, 1, now)
            ip_allowed = _take_counter('OTP_IP', ip_key, 900, 10, now)
            phone_allowed = _take_counter('OTP_PHONE', phone_key, 900, 3, now)
            if not (cooldown_allowed and ip_allowed and phone_allowed):
                # The source requires a rejected request to consume no counters.
                raise _RateLimitRejected()
    except _RateLimitRejected as exc:
        raise OtpRateLimited() from exc


def _delivery_backend():
    path = getattr(settings, 'OTP_DELIVERY_BACKEND', '')
    if not path:
        raise OtpDeliveryUnavailable()
    try:
        module_path, class_name = path.rsplit('.', 1)
        backend = getattr(importlib.import_module(module_path), class_name)()
    except (ImportError, AttributeError, ValueError, TypeError) as exc:
        raise OtpDeliveryUnavailable() from exc
    return backend


def _send_otp(challenge, code, backend):
    if challenge.delivery_mode == OtpChallenge.DeliveryMode.SIMULATED:
        if not settings.DEBUG or not getattr(settings, 'OTP_DEVELOPMENT_SINK_ENABLED', False):
            raise OtpDeliveryUnavailable()
    elif challenge.delivery_mode != OtpChallenge.DeliveryMode.SMS:
        raise OtpDeliveryUnavailable()
    try:
        backend.deliver(phone=challenge.target_phone, code=code, purpose=challenge.purpose)
    except Exception as exc:
        raise OtpDeliveryUnavailable() from exc


def request_challenge(*, purpose, phone, request_ip, authenticated_user=None):
    """Create an eligible challenge, or return an indistinguishable no-op handle."""
    valid_purpose = purpose in OtpChallenge.Purpose.values
    target_phone = phone if isinstance(phone, str) else ''
    if not valid_purpose or not target_phone:
        return _new_noop_handle()

    user = authenticated_user
    if purpose != OtpChallenge.Purpose.PHONE_VERIFICATION and user is None:
        return _new_noop_handle()

    if user is not None and purpose in {OtpChallenge.Purpose.GENDER_CHANGE, OtpChallenge.Purpose.ACCOUNT_RESTORE}:
        target_phone = user.phone
    if user is not None and purpose == OtpChallenge.Purpose.PHONE_CHANGE and user.role not in {
        UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER,
    }:
        return _new_noop_handle()

    now = timezone.now()
    ip_key = _counter_key(str(request_ip or 'unknown'))
    phone_key = _counter_key(target_phone)
    code = secrets.token_urlsafe(18)
    mode = getattr(settings, 'OTP_DELIVERY_MODE', '')
    if mode not in OtpChallenge.DeliveryMode.values:
        raise OtpDeliveryUnavailable()
    _shared_cache_required()
    delivery_backend = _delivery_backend()

    # These counters are leaf resources and must not be locked inside the
    # subsequent challenge transaction.
    _reserve_otp_limits(ip_key=ip_key, phone_key=phone_key, now=now)

    handle = None
    try:
        with transaction.atomic():
            if purpose == OtpChallenge.Purpose.PHONE_VERIFICATION:
                if authenticated_user is None:
                    user = UserAccount.objects.filter(
                        phone=target_phone,
                        role__in=[UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER],
                        status=UserAccount.Status.ACTIVE,
                        phone_verified_at__isnull=True,
                    ).first()
                else:
                    user = None
            locked_user = UserAccount.objects.select_for_update().filter(pk=user.pk).first() if user else None
            eligible = bool(locked_user and locked_user.phone and _eligible_locked(locked_user, purpose, target_phone))
            if eligible:
                active = OtpChallenge.objects.select_for_update().filter(
                    user=locked_user, purpose=purpose,
                ).order_by('-created_at', '-pk')
                list(active)
                # Expired-but-unconsumed rows still participate in the partial unique index.
                OtpChallenge.objects.filter(
                    user=locked_user, purpose=purpose,
                    invalidated_at__isnull=True, consumed_at__isnull=True,
                ).update(invalidated_at=now)

                challenge = OtpChallenge.objects.create(
                    user=locked_user,
                    purpose=purpose,
                    target_phone=target_phone,
                    code_hash=make_password(code),
                    delivery_mode=mode,
                    request_ip=request_ip,
                    created_at=now,
                    expires_at=now + timedelta(minutes=5),
                )
                handle = _new_noop_handle()
                try:
                    cached = cache.add(
                        HANDLE_PREFIX + handle,
                        {'challenge_id': str(challenge.pk), 'user_id': str(locked_user.pk), 'purpose': purpose},
                        timeout=300,
                    )
                except Exception as exc:
                    raise OtpDeliveryUnavailable() from exc
                if not cached:
                    raise OtpDeliveryUnavailable()
                try:
                    _send_otp(challenge, code, delivery_backend)
                except OtpDeliveryUnavailable:
                    cache.delete(HANDLE_PREFIX + handle)
                    raise
    except OtpDeliveryUnavailable:
        # Delivery failure must not reveal whether the submitted phone was eligible.
        return _new_noop_handle()
    return handle or _new_noop_handle()


def _eligible_locked(user, purpose, target_phone):
    if user.role == UserAccount.Role.ADMIN or user.status == UserAccount.Status.ANONYMIZED:
        return False
    if purpose == OtpChallenge.Purpose.PHONE_VERIFICATION:
        return (
            user.status == UserAccount.Status.ACTIVE and user.is_active
            and user.suspended_at is None and user.phone_verified_at is None
        )
    if purpose == OtpChallenge.Purpose.PHONE_CHANGE:
        return (
            user.status == UserAccount.Status.ACTIVE and user.is_active
            and user.suspended_at is None and user.phone_verified_at is not None
            and target_phone != user.phone
            and not UserAccount.objects.filter(phone=target_phone).exclude(pk=user.pk).exists()
        )
    if purpose == OtpChallenge.Purpose.GENDER_CHANGE:
        return (
            user.role == UserAccount.Role.PASSENGER
            and user.status == UserAccount.Status.ACTIVE
            and user.suspended_at is None
            and user.phone_verified_at is not None
        )
    if purpose == OtpChallenge.Purpose.ACCOUNT_RESTORE:
        return user.status == UserAccount.Status.DELETION_PENDING
    return False


def verify_challenge(*, operation_handle, code, authenticated_user=None):
    """Verify exactly the handle-bound active challenge; concurrent resends serialize."""
    if not isinstance(operation_handle, str) or not isinstance(code, str):
        raise ValueError(GENERIC_FAILURE)
    payload = cache.get(HANDLE_PREFIX + operation_handle)
    if not isinstance(payload, dict):
        raise ValueError(GENERIC_FAILURE)
    _shared_cache_required()
    challenge_id = payload.get('challenge_id')
    user_id = payload.get('user_id')
    purpose = payload.get('purpose')
    if not all(isinstance(value, str) and value.isascii() and value.isdigit() for value in (challenge_id, user_id)):
        raise ValueError(GENERIC_FAILURE)

    failed_attempt = False
    result = None
    with transaction.atomic():
        user = UserAccount.objects.select_for_update().filter(pk=user_id).first()
        if user is None:
            raise ValueError(GENERIC_FAILURE)
        if purpose != OtpChallenge.Purpose.PHONE_VERIFICATION:
            if authenticated_user is None or authenticated_user.pk != user.pk:
                raise ValueError(GENERIC_FAILURE)
        challenge = OtpChallenge.objects.select_for_update().filter(
            pk=challenge_id, user=user, purpose=purpose,
        ).first()
        if challenge is None:
            raise ValueError(GENERIC_FAILURE)
        now = timezone.now()
        if (
            challenge.invalidated_at is not None or challenge.consumed_at is not None
            or challenge.expires_at <= now or challenge.wrong_attempts >= 5
            or (
                challenge.delivery_mode == OtpChallenge.DeliveryMode.SIMULATED
                and not settings.DEBUG
            )
        ):
            raise ValueError(GENERIC_FAILURE)
        current = OtpChallenge.objects.filter(
            user=user, purpose=purpose, invalidated_at__isnull=True,
            consumed_at__isnull=True, expires_at__gt=now,
        ).order_by('-created_at', '-pk').values_list('pk', flat=True).first()
        if str(current) != str(challenge.pk):
            raise ValueError(GENERIC_FAILURE)
        if not check_password(code, challenge.code_hash):
            challenge.wrong_attempts += 1
            fields = ['wrong_attempts']
            if challenge.wrong_attempts >= 5:
                challenge.invalidated_at = now
                fields.append('invalidated_at')
            challenge.save(update_fields=fields)
            failed_attempt = True
        else:
            challenge.consumed_at = now
            challenge.save(update_fields=['consumed_at'])
            # The database consumed marker is authoritative; remove the opaque
            # cache handle only after that state commits. If cache deletion
            # fails, replay still fails against the consumed challenge row.
            transaction.on_commit(
                lambda: cache.delete(HANDLE_PREFIX + operation_handle),
                robust=True,
            )
            result = {'challenge_id': str(challenge.pk)}
            if purpose == OtpChallenge.Purpose.PHONE_VERIFICATION:
                result.update({
                    'registration_token': registration_token(challenge),
                    'expires_at': (now + timedelta(minutes=5)).isoformat().replace('+00:00', 'Z'),
                })
    if failed_attempt:
        raise ValueError(GENERIC_FAILURE)
    return result
