from django.db import connection, transaction
from django.utils import timezone
from rest_framework.permissions import BasePermission

from accounts.models import UserAccount
from rides.models import NON_TERMINAL_POOL_STATUSES, Pool, RideRequest


FULL = 'FULL'
TRIP_RESOLUTION = 'TRIP_RESOLUTION'
RESTORE_ONLY = 'RESTORE_ONLY'
BLOCKED = 'BLOCKED'


def access_mode(user):
    if user.role == UserAccount.Role.PASSENGER:
        has_trip = RideRequest.objects.filter(
            passenger_id=user.pk,
            status__in=[RideRequest.Status.STARTED, RideRequest.Status.INTERRUPTED],
        ).exists()
    elif user.role == UserAccount.Role.DRIVER:
        has_trip = Pool.objects.filter(
            driver_id=user.pk,
            status__in=[Pool.Status.STARTED, Pool.Status.INTERRUPTED],
        ).exists()
    else:
        has_trip = False

    if user.status == UserAccount.Status.ANONYMIZED:
        return BLOCKED
    if user.status == UserAccount.Status.ACTIVE:
        if user.suspended_at is None:
            return FULL
        return TRIP_RESOLUTION if has_trip else BLOCKED
    if user.status == UserAccount.Status.DELETION_PENDING:
        return TRIP_RESOLUTION if has_trip else RESTORE_ONLY
    return BLOCKED


class ContractAccessPermission(BasePermission):
    """View declares allowed_roles and allowed_modes for each operation."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        allowed_roles = getattr(view, 'allowed_roles', None)
        if allowed_roles and user.role not in allowed_roles:
            return False
        modes = getattr(view, 'allowed_modes', (FULL,))
        return access_mode(user) in modes


class AdminPermission(BasePermission):
    def has_permission(self, request, view):
        allowed = bool(
            request.user
            and request.user.is_authenticated
            and request.user.role == UserAccount.Role.ADMIN
            and request.user.status == UserAccount.Status.ACTIVE
            and request.user.suspended_at is None
        )
        if not allowed and request.user and request.user.is_authenticated:
            _record_admin_endpoint_denial(request)
        return allowed


def _record_admin_endpoint_denial(request):
    ip = request.META.get('REMOTE_ADDR')
    if not ip:
        return
    minute_bucket = timezone.now().replace(second=0, microsecond=0)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO security_event
                (ip, endpoint, method, event_type, user_id, status_code,
                 minute_bucket, attempt_count, unauthenticated_count,
                 admin_denied_count, other_count, first_seen_at, last_seen_at)
            VALUES (%s, %s, %s, 'ADMIN_ENDPOINT_DENIED', %s, 403,
                    %s, 1, 0, 1, 0, statement_timestamp(), statement_timestamp())
            ON CONFLICT (ip, endpoint, minute_bucket) DO UPDATE SET
                attempt_count = security_event.attempt_count + 1,
                admin_denied_count = security_event.admin_denied_count + 1,
                last_seen_at = GREATEST(security_event.last_seen_at, EXCLUDED.last_seen_at)
            """,
            [ip, request.path[:255], request.method, request.user.pk, minute_bucket],
        )


def qualifying_ride_queryset(user):
    """Own rides a restricted account is permitted to resolve."""
    if user.role == UserAccount.Role.PASSENGER:
        return RideRequest.objects.filter(
            passenger_id=user.pk,
            status__in=[RideRequest.Status.STARTED, RideRequest.Status.INTERRUPTED],
        )
    if user.role == UserAccount.Role.DRIVER:
        return RideRequest.objects.filter(
            poolmembership__pool__driver_id=user.pk,
            poolmembership__pool__status__in=[Pool.Status.STARTED, Pool.Status.INTERRUPTED],
            poolmembership__closed_at__isnull=True,
            status__in=[RideRequest.Status.STARTED, RideRequest.Status.INTERRUPTED],
        ).distinct()
    return RideRequest.objects.none()


def can_resolve_ride(user, ride):
    if user.role == UserAccount.Role.PASSENGER:
        return ride.passenger_id == user.pk and ride.status in {'STARTED', 'INTERRUPTED'}
    if user.role == UserAccount.Role.DRIVER:
        return qualifying_ride_queryset(user).filter(pk=ride.pk).exists()
    return False


def has_trip_scope(user):
    return access_mode(user) == TRIP_RESOLUTION
