import math
from collections.abc import Mapping
from datetime import timedelta, timezone as datetime_timezone

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.db import IntegrityError, transaction
from django.db import connection
from django.db.models.functions import Now
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed, NotAuthenticated, PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import RefreshToken

from api.authentication import VersionedJWTAuthentication
from api.csrf import require_cookie_csrf, set_csrf_cookie
from api.exceptions import ContractError
from api.permissions import (
    BLOCKED,
    ContractAccessPermission,
    FULL,
    RESTORE_ONLY,
    TRIP_RESOLUTION,
    access_mode,
    qualifying_ride_queryset,
)
from api.responses import success
from api.tokens import blacklist_session, clear_refresh_cookie, issue_session, refresh_for_logout, rotate_refresh, set_refresh_cookie, validate_registration_token
from .models import DriverProfile, LoginIpState, OtpChallenge
from .otp import OtpDeliveryUnavailable, OtpRateLimited, request_challenge, verify_challenge
from .services import (
    apply_gender_change,
    apply_phone_change,
    phone_change_eligible,
    request_account_deletion,
    restore_account,
    restore_deadline,
    set_driver_availability,
    utc_timestamp,
    PHONE_PATTERN,
)

UserAccount = get_user_model()
_DUMMY_PASSWORD_HASH = make_password(None)


def _request_has_body(request):
    content_length = request.META.get('CONTENT_LENGTH')
    if content_length not in (None, ''):
        try:
            if int(content_length) > 0:
                return True
        except (TypeError, ValueError):
            pass
    if getattr(request._request, '_body', b''):
        return True
    return bool(request.data)


def _require_decimal_id(value, field):
    if (
        not isinstance(value, str) or not value.isascii() or not value.isdigit()
        or value.startswith('0') or int(value) < 1
    ):
        raise ContractError(
            'The request contains an invalid identifier.', code='VALIDATION_ERROR',
            fields={field: ['Must be a positive decimal-string ID.']},
        )
    return value


def _record_failed_ip_login(ip):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO login_ip_state
                (ip, window_started_at, failed_count, blocked_until)
            VALUES (%s, NOW(), 1, NULL)
            ON CONFLICT (ip) DO UPDATE SET
                window_started_at = CASE
                    WHEN login_ip_state.window_started_at + INTERVAL '15 minutes' <= NOW()
                     AND (login_ip_state.blocked_until IS NULL OR login_ip_state.blocked_until <= NOW())
                    THEN NOW() ELSE login_ip_state.window_started_at END,
                failed_count = CASE
                    WHEN login_ip_state.window_started_at + INTERVAL '15 minutes' <= NOW()
                     AND (login_ip_state.blocked_until IS NULL OR login_ip_state.blocked_until <= NOW())
                    THEN 1 ELSE LEAST(login_ip_state.failed_count + 1, 20) END,
                blocked_until = CASE
                    WHEN login_ip_state.window_started_at + INTERVAL '15 minutes' <= NOW()
                     AND (login_ip_state.blocked_until IS NULL OR login_ip_state.blocked_until <= NOW())
                    THEN NULL
                    WHEN login_ip_state.blocked_until > NOW() THEN login_ip_state.blocked_until
                    WHEN login_ip_state.failed_count >= 19 THEN NOW() + INTERVAL '15 minutes'
                    ELSE NULL END
            RETURNING failed_count, blocked_until
            """,
            [ip],
        )
        return cursor.fetchone()


def _record_failed_user_login(user):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE user_account
            SET failed_login_count = CASE
                    WHEN login_locked_until IS NOT NULL AND login_locked_until <= NOW() THEN 1
                    ELSE LEAST(failed_login_count + 1, 5) END,
                login_locked_until = CASE
                    WHEN login_locked_until IS NOT NULL AND login_locked_until > NOW() THEN login_locked_until
                    WHEN login_locked_until IS NOT NULL AND login_locked_until <= NOW() THEN NULL
                    WHEN failed_login_count >= 4 THEN NOW() + INTERVAL '15 minutes'
                    ELSE NULL END
            WHERE id = %s
            RETURNING failed_login_count, login_locked_until
            """,
            [user.pk],
        )
        return cursor.fetchone()


class LoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        require_cookie_csrf(request)
        phone = request.data.get('phone_number')
        password = request.data.get('password')
        if (
            not isinstance(phone, str)
            or not phone
            or len(phone) > 20
            or not isinstance(password, str)
            or not password
        ):
            raise ContractError(
                'The request contains invalid fields.',
                code='VALIDATION_ERROR',
                fields={'phone_number': ['Required; maximum length is 20.'], 'password': ['Required.']},
            )

        remote_ip = request.META.get('REMOTE_ADDR')
        if remote_ip and LoginIpState.objects.filter(ip=remote_ip, blocked_until__gt=Now()).exists():
            raise ContractError(
                'The request limit has been reached.',
                code='RATE_LIMITED',
                status_code=429,
            )

        # Uniform authentication failure; detailed account eligibility is not disclosed.
        user = UserAccount.objects.filter(phone=phone).first()
        password_matches = check_password(
            password,
            user.password if user is not None else _DUMMY_PASSWORD_HASH,
        )
        locked = bool(user and user.login_locked_until and user.login_locked_until > timezone.now())
        valid = bool(
            user
            and password_matches
            and not locked
            and user.is_active
            and user.status != UserAccount.Status.ANONYMIZED
            and (
                user.role == UserAccount.Role.ADMIN
                or user.phone_verified_at is not None
            )
        )
        if not valid:
            if user and not locked:
                _record_failed_user_login(user)
            if remote_ip:
                _, blocked_until = _record_failed_ip_login(remote_ip)
                if blocked_until and blocked_until > timezone.now():
                    # The failed credential is still reported uniformly; the next request is throttled.
                    pass
            raise AuthenticationFailed('Phone number or password is incorrect.')

        UserAccount.objects.filter(pk=user.pk).update(
            failed_login_count=0,
            login_locked_until=None,
            last_login=Now(),
        )

        access, refresh = issue_session(user)
        response = success(
            {
                'access_token': access,
                'user': {
                    'id': str(user.pk),
                    'role': user.role,
                    'status': user.status,
                },
            }
        )
        set_refresh_cookie(response, refresh)
        set_csrf_cookie(response, request)
        return response


class RegistrationView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        allowed = {'full_name', 'phone_number', 'password', 'gender', 'role'}
        if set(request.data) != allowed:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Expected full_name, phone_number, password, gender, and role.']},
            )
        name = request.data.get('full_name')
        phone = request.data.get('phone_number')
        password = request.data.get('password')
        gender = request.data.get('gender')
        role = request.data.get('role')
        fields = {}
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 150:
            fields['full_name'] = ['Enter a non-empty name of at most 150 characters.']
        if not isinstance(phone, str) or not PHONE_PATTERN.fullmatch(phone):
            fields['phone_number'] = ['Enter a valid Bangladesh mobile number.']
        if not isinstance(password, str) or not password:
            fields['password'] = ['A password is required.']
        if gender not in UserAccount.Gender.values:
            fields['gender'] = ['Choose FEMALE or MALE.']
        if role not in {UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER}:
            fields['role'] = ['Public registration is limited to PASSENGER or DRIVER.']
        if fields:
            raise ContractError('The request contains invalid fields.', code='VALIDATION_ERROR', fields=fields)
        try:
            validate_password(password)
        except Exception as exc:
            errors = getattr(exc, 'messages', ['The password does not meet the configured policy.'])
            raise ContractError(
                'The password does not meet the configured policy.', code='VALIDATION_ERROR',
                fields={'password': errors},
            ) from exc
        try:
            UserAccount.objects.create_user(
                phone=phone, full_name=name.strip(), password=password,
                role=role, gender=gender,
            )
        except IntegrityError:
            # Treat a unique-phone race exactly like accepted registration;
            # never return an account ID or a distinct duplicate response.
            if not UserAccount.objects.filter(phone=phone).exists():
                raise
        return success({'registration_received': True}, status=202)


class OtpRequestView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        if set(request.data) != {'phone_number', 'purpose'}:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Expected phone_number and purpose only.']},
            )
        phone = request.data.get('phone_number')
        purpose = request.data.get('purpose')
        if not isinstance(phone, str) or not PHONE_PATTERN.fullmatch(phone):
            raise ContractError('The request contains invalid fields.', code='VALIDATION_ERROR', fields={'phone_number': ['Invalid phone number.']})
        if purpose not in OtpChallenge.Purpose.values:
            raise ContractError('The request contains invalid fields.', code='VALIDATION_ERROR', fields={'purpose': ['Invalid OTP purpose.']})

        user = request.user if request.user and request.user.is_authenticated else None
        if purpose != OtpChallenge.Purpose.PHONE_VERIFICATION and user is None:
            raise NotAuthenticated()
        if user is not None:
            if user.role not in {UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER}:
                raise PermissionDenied()
            mode = access_mode(user)
            if purpose in {OtpChallenge.Purpose.PHONE_CHANGE, OtpChallenge.Purpose.GENDER_CHANGE} and mode != FULL:
                raise PermissionDenied()
            if purpose == OtpChallenge.Purpose.ACCOUNT_RESTORE and mode not in {FULL, TRIP_RESOLUTION, RESTORE_ONLY}:
                raise PermissionDenied()
            if purpose in {OtpChallenge.Purpose.GENDER_CHANGE, OtpChallenge.Purpose.ACCOUNT_RESTORE} and phone != user.phone:
                # Same generic operation result as an ineligible account.
                phone = ''
        try:
            handle = request_challenge(
                purpose=purpose, phone=phone,
                request_ip=request.META.get('REMOTE_ADDR'), authenticated_user=user,
            )
        except OtpRateLimited:
            raise
        except OtpDeliveryUnavailable:
            raise
        return success({
            'operation_handle': handle,
            # Deployment-wide configuration; this is identical for eligible
            # and ineligible opaque operation handles.
            'delivery_mode': settings.OTP_DELIVERY_MODE,
        }, status=201)


class OtpVerifyView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        if set(request.data) != {'operation_handle', 'code'}:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Expected operation_handle and code only.']},
            )
        handle = request.data.get('operation_handle')
        code = request.data.get('code')
        if not isinstance(handle, str) or not isinstance(code, str) or not code:
            raise ContractError('The verification request could not be completed.', code='VALIDATION_ERROR')
        user = request.user if request.user and request.user.is_authenticated else None
        try:
            result = verify_challenge(
                operation_handle=handle, code=code, authenticated_user=user,
            )
        except ValueError as exc:
            raise ContractError(
                'The verification request could not be completed.',
                code='VALIDATION_ERROR', status_code=400,
            ) from exc
        return success(result)


class RegistrationCompleteView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        authorization = request.headers.get('Authorization', '')
        scheme, _, raw_token = authorization.partition(' ')
        if scheme.lower() != 'bearer' or not raw_token.strip():
            raise AuthenticationFailed('The registration credential is invalid.')
        claims = validate_registration_token(raw_token.strip())
        if set(request.data) != {'challenge_id'}:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'challenge_id': ['Required; other fields are not accepted.']},
            )
        challenge_id = request.data.get('challenge_id')
        if (
            not isinstance(challenge_id, str) or not challenge_id.isdecimal()
            or str(int(challenge_id)) != challenge_id or int(challenge_id) < 1
            or claims.get('challenge_id') != challenge_id
        ):
            raise AuthenticationFailed('The registration credential is invalid.')
        try:
            user_id = int(claims.get('user_id'))
        except (TypeError, ValueError) as exc:
            raise AuthenticationFailed('The registration credential is invalid.') from exc
        now = timezone.now()
        with transaction.atomic():
            user = UserAccount.objects.select_for_update(no_key=True, of=('self',)).filter(pk=user_id).first()
            if user is None or user.role not in {UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER}:
                raise AuthenticationFailed('The registration credential is invalid.')
            challenge = OtpChallenge.objects.select_for_update().filter(
                pk=int(challenge_id), user_id=user.pk,
                purpose=OtpChallenge.Purpose.PHONE_VERIFICATION,
                consumed_at__isnull=False, invalidated_at__isnull=True,
                expires_at__gt=now,
            ).first()
            if challenge is None or claims.get('purpose') != OtpChallenge.Purpose.PHONE_VERIFICATION:
                raise AuthenticationFailed('The registration credential is invalid.')
            if user.phone_verified_at is not None:
                return success({'user_id': str(user.pk), 'phone_verified': True})
            changed = UserAccount.objects.filter(
                pk=user.pk, phone_verified_at__isnull=True,
            ).update(phone_verified_at=now, updated_at=now)
            if changed != 1:
                raise AuthenticationFailed('The registration credential is invalid.')
            user.phone_verified_at = now
            access, refresh = issue_session(user)
            response = success({
                'user_id': str(user.pk), 'phone_verified': True,
                'access_token': access,
            })
            set_refresh_cookie(response, refresh)
            set_csrf_cookie(response, request)
            return response


class RefreshView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        require_cookie_csrf(request)
        if _request_has_body(request):
            raise ContractError(
                'This command does not accept a request body.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Request body must be empty.']},
            )
        raw = request.COOKIES.get(settings.REFRESH_COOKIE_NAME)
        if not raw:
            raise AuthenticationFailed('The refresh session is invalid.')
        try:
            user, access, rotated = rotate_refresh(raw)
            # A current-account check prevents refresh from widening a restricted mode.
            if not user.is_active or access_mode(user) == BLOCKED:
                raise AuthenticationFailed('The refresh session is invalid.')
        except AuthenticationFailed as exc:
            raise ContractError(
                'The refresh session is invalid.',
                code='UNAUTHENTICATED',
                status_code=401,
            ) from exc
        response = success({'access_token': access})
        set_refresh_cookie(response, rotated)
        set_csrf_cookie(response, request)
        return response


class LogoutView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        require_cookie_csrf(request)
        if _request_has_body(request):
            raise ContractError(
                'This command does not accept a request body.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Request body must be empty.']},
            )
        raw = request.COOKIES.get(settings.REFRESH_COOKIE_NAME)
        if raw:
            try:
                refresh = refresh_for_logout(raw)
                user_id = refresh[api_settings.USER_ID_CLAIM]
                user = UserAccount.objects.filter(
                    **{api_settings.USER_ID_FIELD: user_id}
                ).first()
                if user and refresh.get('token_version') == user.token_version:
                    with transaction.atomic():
                        user = UserAccount.objects.select_for_update().get(pk=user.pk)
                        if refresh.get('token_version') == user.token_version:
                            # Serialize logout with refresh rotation so a racing
                            # refresh cannot leave this device session active.
                            blacklist_session(refresh, user)
            except TokenError:
                pass
        response = Response(status=status.HTTP_204_NO_CONTENT)
        clear_refresh_cookie(response)
        return response


class CurrentUserView(APIView):
    authentication_classes = [VersionedJWTAuthentication]
    permission_classes = [ContractAccessPermission]
    allowed_modes = (FULL, TRIP_RESOLUTION, RESTORE_ONLY)

    def get(self, request):
        user = request.user
        data = {
            'id': str(user.pk),
            'full_name': user.full_name,
            'phone_number': user.phone,
            'role': user.role,
            'account_status': user.status,
            'is_suspended': user.suspended_at is not None,
            'phone_verified': user.phone_verified_at is not None,
        }
        if user.role == UserAccount.Role.DRIVER:
            data['availability'] = 'ONLINE' if DriverProfile.objects.filter(
                user_id=user.pk, is_online=True,
            ).exists() else 'OFFLINE'
        return success(data)


class ProfileView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
    allowed_modes = (FULL,)

    def patch(self, request):
        if set(request.data) != {'full_name'}:
            raise ContractError(
                'Only full_name may be updated.',
                code='VALIDATION_ERROR',
                fields={'full_name': ['Required; other fields are not editable here.']},
            )
        name = request.data.get('full_name')
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 150:
            raise ContractError(
                'The request contains invalid fields.',
                code='VALIDATION_ERROR',
                fields={'full_name': ['Must be a non-empty string of at most 150 characters.']},
            )
        with transaction.atomic():
            user = UserAccount.objects.select_for_update().get(pk=request.user.pk)
            user.full_name = name.strip()
            user.updated_at = timezone.now()
            user.save(update_fields=['full_name', 'updated_at'])
        return success({'id': str(user.pk), 'full_name': user.full_name})


class PhoneChangeEligibilityView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
    allowed_modes = (FULL,)

    def post(self, request):
        if set(request.data) != {'new_phone_number', 'current_password'}:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Expected new_phone_number and current_password only.']},
            )
        phone = request.data.get('new_phone_number')
        password = request.data.get('current_password')
        if not isinstance(phone, str) or not isinstance(password, str) or not password:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'new_phone_number': ['Must be a string.'], 'current_password': ['Required.']},
            )
        eligible, outcome = phone_change_eligible(
            request.user.pk, new_phone=phone, current_password=password,
        )
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome == 'FORBIDDEN':
            raise PermissionDenied('This action is not permitted.')
        if outcome == 'INVALID_PHONE':
            raise ContractError(
                'The request contains an invalid phone number.', code='VALIDATION_ERROR',
                fields={'new_phone_number': ['Use the supported international mobile-number format.']},
            )
        if outcome == 'CONFLICT':
            raise ContractError('The phone number cannot be changed in the current state.', code='CONFLICT', status_code=409)
        return success({'eligible_for_phone_change': eligible})


class PhoneChangeApplyView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
    allowed_modes = (FULL,)

    def post(self, request):
        if set(request.data) != {'challenge_id'}:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'challenge_id': ['Required; other fields are not accepted.']},
            )
        challenge_id = request.data.get('challenge_id')
        _require_decimal_id(challenge_id, 'challenge_id')
        user, outcome = apply_phone_change(request.user.pk, challenge_id)
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome == 'FORBIDDEN':
            raise PermissionDenied('This action is not permitted.')
        if outcome == 'INVALID_PHONE':
            raise ContractError('The verified number is invalid.', code='VALIDATION_ERROR', fields={'challenge_id': ['Invalid phone-change challenge.']})
        if outcome == 'INVALID_CHALLENGE':
            raise ContractError('The verified challenge is invalid or expired.', code='CONFLICT', status_code=409)
        if outcome == 'CONFLICT':
            raise ContractError('The phone number cannot be changed in the current state.', code='CONFLICT', status_code=409)
        return success({'phone_verified': True, 'phone_number': user.phone})


class GenderChangeView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER,)
    allowed_modes = (FULL,)

    def post(self, request):
        if set(request.data) != {'new_gender', 'current_password', 'challenge_id'}:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Expected new_gender, current_password, and challenge_id only.']},
            )
        password = request.data.get('current_password')
        new_gender = request.data.get('new_gender')
        if not isinstance(password, str) or not password:
            raise ContractError('A current password is required.', code='VALIDATION_ERROR', fields={'current_password': ['Required.']})
        if new_gender not in UserAccount.Gender.values:
            raise ContractError('The gender value is invalid.', code='VALIDATION_ERROR', fields={'new_gender': ['Choose FEMALE or MALE.']})
        challenge_id = _require_decimal_id(request.data.get('challenge_id'), 'challenge_id')
        user, outcome = apply_gender_change(
            request.user.pk,
            challenge_id=challenge_id,
            new_gender=new_gender,
            current_password=password,
        )
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome == 'FORBIDDEN':
            raise PermissionDenied('This action is not permitted.')
        if outcome == 'INVALID_CHALLENGE':
            raise ContractError('The verified challenge is invalid or expired.', code='CONFLICT', status_code=409)
        if outcome == 'CONFLICT':
            raise ContractError('Gender cannot be changed while an active ride exists.', code='CONFLICT', status_code=409)
        if outcome == 'COOLDOWN':
            raise ContractError('The gender-change cooldown has not elapsed.', code='CONFLICT', status_code=409)
        if outcome == 'NO_CHANGE':
            raise ContractError('The requested gender is already set.', code='CONFLICT', status_code=409)
        latest = user.genderchangehistory_set.order_by('-changed_at', '-pk').first()
        next_allowed = latest.changed_at + timedelta(days=30) if latest else None
        return success({'gender': user.gender, 'next_change_allowed_at': _timestamp(next_allowed)})


class AccountRestoreView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
    allowed_modes = (FULL, TRIP_RESOLUTION, RESTORE_ONLY)

    def post(self, request):
        if set(request.data) != {'password', 'confirmed', 'challenge_id'}:
            raise ContractError(
                'The request contains invalid fields.', code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Expected password, confirmed, and challenge_id only.']},
            )
        password = request.data.get('password')
        if not isinstance(password, str) or not password:
            raise ContractError('A password is required.', code='VALIDATION_ERROR', fields={'password': ['Required.']})
        challenge_id = _require_decimal_id(request.data.get('challenge_id'), 'challenge_id')
        user, outcome = restore_account(
            request.user.pk, password=password, confirmed=request.data.get('confirmed'),
            challenge_id=challenge_id,
        )
        if outcome == 'NOT_FOUND':
            raise NotFound()
        if outcome == 'FORBIDDEN':
            raise PermissionDenied('This action is not permitted.')
        if outcome == 'INVALID_CHALLENGE':
            raise ContractError('The verified challenge is invalid or expired.', code='CONFLICT', status_code=409)
        if outcome == 'INVALID_CONFIRMATION':
            raise ContractError('Explicit confirmation is required.', code='VALIDATION_ERROR', fields={'confirmed': ['Must be true.']})
        if outcome == 'RESTORE_EXPIRED':
            raise ContractError('The account restoration period has expired.', code='CONFLICT', status_code=409)
        if outcome == 'CONFLICT':
            raise ContractError('The account cannot be restored in its current state.', code='CONFLICT', status_code=409)
        return success({'account_status': user.status, 'is_suspended': user.suspended_at is not None})


class AccountLifecycleView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
    allowed_modes = (FULL, TRIP_RESOLUTION, RESTORE_ONLY)

    def get(self, request):
        user = request.user
        deadline = user.grace_started_at + timedelta(days=15) if user.grace_started_at else None
        ride_ids = []
        if user.status == UserAccount.Status.DELETION_PENDING:
            ride_ids = [str(pk) for pk in qualifying_ride_queryset(user).values_list('pk', flat=True)]
        return success({
            'account_status': user.status,
            'is_suspended': user.suspended_at is not None,
            'grace_started_at': _timestamp(user.grace_started_at),
            'restore_deadline': _timestamp(deadline),
            'restricted_ride_ids': ride_ids,
        })


class AccountDeletionRequestView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER)
    # A replay after the first request is a read of the current request result;
    # it does not repeat the deletion mutation.
    allowed_modes = (FULL, TRIP_RESOLUTION, RESTORE_ONLY)

    def post(self, request):
        if not isinstance(request.data, Mapping) or request.data:
            raise ContractError(
                'This command does not accept a request body.',
                code='VALIDATION_ERROR',
                fields={'non_field_errors': ['Request body must be empty.']},
            )
        user = request_account_deletion(request.user.pk)
        if user is None:
            raise AuthenticationFailed('The authenticated account is unavailable.')
        if user is False:
            raise ContractError(
                'The account cannot request deletion in its current state.',
                code='CONFLICT',
                status_code=409,
            )
        return success({
            'account_status': user.status,
            'deletion_requested_at': utc_timestamp(user.deletion_requested_at),
            'grace_started_at': utc_timestamp(user.grace_started_at),
            'restore_deadline': utc_timestamp(restore_deadline(user.grace_started_at)),
        })


class DriverAvailabilityOnlineView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL,)

    def post(self, request):
        if not isinstance(request.data, Mapping) or set(request.data) != {'latitude', 'longitude'}:
            raise ContractError(
                'The request must contain exactly one latitude and longitude.',
                code='VALIDATION_ERROR',
                fields={'latitude': ['Required.'], 'longitude': ['Required.']},
            )
        for field, low, high in (('latitude', -90, 90), ('longitude', -180, 180)):
            value = request.data.get(field)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not low <= value <= high
                or not math.isfinite(value)
            ):
                raise ContractError(
                    'The request contains invalid coordinates.',
                    code='VALIDATION_ERROR',
                    fields={field: [f'Must be numeric and between {low} and {high}.']},
                )
        set_driver_availability(
            request.user.pk,
            online=True,
            location=(request.data['latitude'], request.data['longitude']),
        )
        return success({'availability': 'ONLINE'})


class DriverAvailabilityOfflineView(APIView):
    permission_classes = [ContractAccessPermission]
    allowed_roles = (UserAccount.Role.DRIVER,)
    allowed_modes = (FULL,)

    def post(self, request):
        if not isinstance(request.data, Mapping) or set(request.data) != {'reason'}:
            raise ContractError(
                'The request must contain exactly one reason.',
                code='VALIDATION_ERROR',
                fields={'reason': ['Required; other fields are not accepted.']},
            )
        reason = request.data.get('reason')
        if not isinstance(reason, str) or not reason.strip():
            raise ContractError(
                'The request contains invalid fields.',
                code='VALIDATION_ERROR',
                fields={'reason': ['Must be a non-empty string.']},
            )
        profile, pool_id = set_driver_availability(
            request.user.pk,
            online=False,
            reason=reason.strip(),
        )
        return success({
            'availability': 'ONLINE' if profile.is_online else 'OFFLINE',
            'unassigned_pool_id': str(pool_id) if pool_id is not None else None,
        })


def _timestamp(value):
    if value is None:
        return None
    return value.astimezone(datetime_timezone.utc).isoformat().replace('+00:00', 'Z')
