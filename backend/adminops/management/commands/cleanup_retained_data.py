from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import DriverProfile, GenderChangeHistory, LoginIpState, OtpChallenge, RateLimitCounter, UserAccount
from accounts.services import _lock_driver_vehicle
from adminops.models import SecurityEvent
from notifications.models import Notification
from rides.models import NON_TERMINAL_POOL_STATUSES, Pool, PoolMembership, RideLocationSample, RideRequest
from safety.models import DriverComplaint, EmergencyReport, EmergencyReportRide


class Command(BaseCommand):
    help = 'Apply approved transient, location and account retention rules.'

    def handle(self, *args, **options):
        now = timezone.now()
        counts = {}
        counts['otp_challenges'] = self._delete_terminal_challenges(now)
        counts['rate_limits'] = self._delete_rate_limits(now)
        counts['login_ip_states'] = self._delete_login_ip_states(now)
        counts['security_events'] = SecurityEvent.objects.filter(last_seen_at__lt=now - timedelta(days=90)).delete()[0]
        counts['notifications'] = Notification.objects.filter(created_at__lt=now - timedelta(days=30)).delete()[0]
        counts['gender_history'] = GenderChangeHistory.objects.filter(changed_at__lt=now - timedelta(days=90)).delete()[0]
        counts['expired_driver_snapshots'] = DriverProfile.objects.filter(
            online_snapshot_at__lt=now - timedelta(minutes=2),
        ).update(online_snapshot_lat=None, online_snapshot_lng=None, online_snapshot_at=None)
        counts['ride_locations'] = self._clear_ended_trip_locations(now)
        counts['anonymized_accounts'] = self._purge_accounts(now)
        self.stdout.write('Retention cleanup complete: ' + ', '.join(f'{key}={value}' for key, value in counts.items()))

    @staticmethod
    def _delete_terminal_challenges(now):
        with connection.cursor() as cursor:
            cursor.execute("""
                DELETE FROM otp_challenge
                 WHERE GREATEST(
                     expires_at,
                     COALESCE(consumed_at, expires_at),
                     COALESCE(invalidated_at, expires_at)
                 ) <= %s - INTERVAL '24 hours'
            """, [now])
            return cursor.rowcount

    @staticmethod
    def _delete_rate_limits(now):
        with connection.cursor() as cursor:
            cursor.execute("""
                DELETE FROM rate_limit_counter
                 WHERE window_started_at
                       + make_interval(secs => window_seconds)
                       + INTERVAL '24 hours' <= %s
            """, [now])
            return cursor.rowcount

    @staticmethod
    def _delete_login_ip_states(now):
        with connection.cursor() as cursor:
            cursor.execute("""
                DELETE FROM login_ip_state
                 WHERE GREATEST(
                     window_started_at + INTERVAL '15 minutes',
                     COALESCE(blocked_until, window_started_at + INTERVAL '15 minutes')
                 ) + INTERVAL '24 hours' <= %s
            """, [now])
            return cursor.rowcount

    @staticmethod
    def _ride_has_unresolved_evidence(ride):
        if DriverComplaint.objects.filter(
            ride_request_id=ride.pk, status__in=[DriverComplaint.Status.OPEN, DriverComplaint.Status.UNDER_REVIEW],
        ).exists():
            return True
        return EmergencyReportRide.objects.filter(
            ride_request_id=ride.pk,
            emergency_report_id__in=EmergencyReport.objects.filter(
                resolved_at__isnull=True,
            ).values_list('pk', flat=True),
        ).exists()

    def _clear_ended_trip_locations(self, now):
        cutoff = now - timedelta(hours=24)
        cleared = 0
        eligible = RideRequest.objects.filter(
            ended_at__lte=cutoff, locations_cleared_at__isnull=True,
        ).order_by('pk')
        for ride in eligible.iterator():
            with transaction.atomic():
                locked = RideRequest.objects.select_for_update().filter(pk=ride.pk).first()
                if locked is None or locked.locations_cleared_at is not None or self._ride_has_unresolved_evidence(locked):
                    continue
                RideLocationSample.objects.filter(ride_request_id=locked.pk).delete()
                locked.pickup_lat = None
                locked.pickup_lng = None
                locked.dest_lat = None
                locked.dest_lng = None
                locked.pickup_address = None
                locked.destination_address = None
                locked.route_geometry = None
                locked.locations_cleared_at = now
                locked.save(update_fields=[
                    'pickup_lat', 'pickup_lng', 'dest_lat', 'dest_lng',
                    'pickup_address', 'destination_address', 'route_geometry', 'locations_cleared_at',
                ])
                cleared += 1

        # Pool geometry and stop coordinates are removable once every member's
        # operational details have been cleared and the pool is terminal.
        terminal_pools = Pool.objects.filter(
            status__in=[Pool.Status.COMPLETED, Pool.Status.CANCELLED, Pool.Status.UNASSIGNED],
            route_stops__isnull=False,
        ).order_by('pk')
        for pool in terminal_pools.iterator():
            ride_ids = PoolMembership.objects.filter(pool_id=pool.pk).values_list('ride_request_id', flat=True)
            if ride_ids.exists() and not RideRequest.objects.filter(pk__in=ride_ids, locations_cleared_at__isnull=True).exists():
                Pool.objects.filter(pk=pool.pk).update(route_geometry=None, route_stops=None)
        return cleared

    @staticmethod
    def _user_has_unresolved_evidence(user):
        if DriverComplaint.objects.filter(
            Q(driver_id=user.pk) | Q(complainant_id=user.pk),
            status__in=[DriverComplaint.Status.OPEN, DriverComplaint.Status.UNDER_REVIEW],
        ).exists():
            return True
        if EmergencyReport.objects.filter(reported_by_id=user.pk, resolved_at__isnull=True).exists():
            return True
        driver_pool_ids = Pool.objects.filter(driver_id=user.pk).values_list('pk', flat=True)
        if EmergencyReport.objects.filter(
            pool_id__in=driver_pool_ids, resolved_at__isnull=True,
        ).exists():
            return True
        return EmergencyReportRide.objects.filter(
            ride_request_id__in=RideRequest.objects.filter(
                passenger_id=user.pk,
            ).values_list('pk', flat=True),
            emergency_report_id__in=EmergencyReport.objects.filter(
                resolved_at__isnull=True,
            ).values_list('pk', flat=True),
        ).exists()

    def _purge_accounts(self, now):
        eligible_ids = UserAccount.objects.filter(
            role__in=[UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER],
            status=UserAccount.Status.DELETION_PENDING,
            grace_started_at__lte=now - timedelta(days=15),
        ).order_by('pk').values_list('pk', flat=True)
        purged = 0
        for user_id in eligible_ids.iterator():
            role = UserAccount.objects.filter(pk=user_id).values_list('role', flat=True).first()
            with transaction.atomic():
                if role == UserAccount.Role.DRIVER:
                    _lock_driver_vehicle(user_id)
                user = UserAccount.objects.select_for_update(no_key=True, of=('self',)).filter(
                    pk=user_id,
                    status=UserAccount.Status.DELETION_PENDING,
                    grace_started_at__lte=now - timedelta(days=15),
                ).first()
                if user is None or self._user_has_unresolved_evidence(user):
                    continue
                if user.role == UserAccount.Role.PASSENGER and RideRequest.objects.filter(
                    passenger_id=user.pk, status__in=[
                        RideRequest.Status.REQUESTED, RideRequest.Status.MATCHED,
                        RideRequest.Status.ACCEPTED, RideRequest.Status.DRIVER_ARRIVED,
                        RideRequest.Status.STARTED, RideRequest.Status.INTERRUPTED,
                    ],
                ).exists():
                    continue
                if user.role == UserAccount.Role.DRIVER and Pool.objects.filter(
                    driver_id=user.pk, status__in=NON_TERMINAL_POOL_STATUSES,
                ).exists():
                    continue

                phone = user.phone
                name = user.full_name
                user.full_name = f'Anonymized {user.role.title()} account {user.pk}'[:150]
                user.phone = None
                user.gender = None
                user.phone_verified_at = None
                user.status = UserAccount.Status.ANONYMIZED
                user.is_active = False
                user.anonymized_at = now
                user.token_version += 1
                user.updated_at = now
                user.save(update_fields=[
                    'full_name', 'phone', 'gender', 'phone_verified_at', 'status',
                    'is_active', 'anonymized_at', 'token_version', 'updated_at',
                ])
                OtpChallenge.objects.filter(user_id=user.pk).delete()
                GenderChangeHistory.objects.filter(user_id=user.pk).delete()
                if user.role == UserAccount.Role.DRIVER:
                    DriverProfile.objects.filter(user_id=user.pk).update(
                        is_online=False, online_changed_at=now,
                        online_snapshot_lat=None, online_snapshot_lng=None, online_snapshot_at=None,
                    )
                # Preserve the factual incident record while removing direct
                # identifiers that can be matched deterministically.
                if phone or name:
                    for complaint in DriverComplaint.objects.filter(
                        Q(driver_id=user.pk) | Q(complainant_id=user.pk),
                    ):
                        text = complaint.description or ''
                        for identifier in (phone, name):
                            if identifier:
                                text = text.replace(identifier, '[redacted]')
                        if text != (complaint.description or ''):
                            complaint.description = text or None
                            complaint.save(update_fields=['description'])
                purged += 1
        return purged
