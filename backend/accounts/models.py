from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Now

from dbfields import InetAddressField
from .managers import UserAccountManager

OTP_PURPOSE_VALUES = ['PHONE_VERIFICATION', 'PHONE_CHANGE', 'GENDER_CHANGE', 'ACCOUNT_RESTORE']


class UserAccount(AbstractBaseUser):
    class Role(models.TextChoices):
        PASSENGER = 'PASSENGER'
        DRIVER = 'DRIVER'
        ADMIN = 'ADMIN'

    class Gender(models.TextChoices):
        FEMALE = 'FEMALE'
        MALE = 'MALE'

    class Status(models.TextChoices):
        ACTIVE = 'ACTIVE'
        DELETION_PENDING = 'DELETION_PENDING'
        ANONYMIZED = 'ANONYMIZED'

    full_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=20, null=True, blank=True, unique=True)
    gender = models.CharField(max_length=6, choices=Gender.choices, null=True, blank=True)
    phone_verified_at = models.DateTimeField(null=True, blank=True)
    role = models.CharField(max_length=10, choices=Role.choices)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    suspended_at = models.DateTimeField(null=True, blank=True)
    deletion_requested_at = models.DateTimeField(null=True, blank=True)
    grace_started_at = models.DateTimeField(null=True, blank=True)
    anonymized_at = models.DateTimeField(null=True, blank=True)
    token_version = models.IntegerField(default=0)
    failed_login_count = models.SmallIntegerField(default=0)
    login_locked_until = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    is_superuser = models.BooleanField(default=False)
    created_at = models.DateTimeField(db_default=Now())
    updated_at = models.DateTimeField(db_default=Now())

    objects = UserAccountManager()

    USERNAME_FIELD = 'phone'
    REQUIRED_FIELDS = ['full_name']

    class Meta:
        db_table = 'user_account'
        indexes = [
            models.Index(fields=['status', 'grace_started_at'], condition=Q(status='DELETION_PENDING'), name='ix_user_pending_purge'),
            models.Index(fields=['suspended_at'], condition=Q(suspended_at__isnull=False), name='ix_user_suspended'),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(role__in=['PASSENGER', 'DRIVER', 'ADMIN']), name='ck_u_role'),
            models.CheckConstraint(condition=Q(status__in=['ACTIVE', 'DELETION_PENDING', 'ANONYMIZED']), name='ck_u_status'),
            models.CheckConstraint(condition=Q(gender__in=['FEMALE', 'MALE']) | Q(gender__isnull=True), name='ck_u_gender'),
            models.CheckConstraint(
                condition=(
                    (Q(status='ACTIVE', deletion_requested_at__isnull=True, grace_started_at__isnull=True, anonymized_at__isnull=True))
                    | (Q(status='DELETION_PENDING', deletion_requested_at__isnull=False, anonymized_at__isnull=True))
                    | (Q(status='ANONYMIZED', deletion_requested_at__isnull=False, grace_started_at__isnull=False, anonymized_at__isnull=False))
                ) & (Q(grace_started_at__isnull=True) | Q(grace_started_at__gte=F('deletion_requested_at'))),
                name='ck_u1_status_deletion',
            ),
            models.CheckConstraint(
                condition=(Q(status='ANONYMIZED', is_active=False, phone__isnull=True) | (~Q(status='ANONYMIZED') & Q(phone__isnull=False))),
                name='ck_u2_anonymized_phone',
            ),
            models.CheckConstraint(condition=~Q(role='ADMIN') | Q(status='ACTIVE', suspended_at__isnull=True), name='ck_u3_admin_state'),
            models.CheckConstraint(condition=(Q(is_staff=False) | Q(role='ADMIN')) & (Q(is_superuser=False) | Q(role='ADMIN')), name='ck_u4_staff_role'),
            models.CheckConstraint(condition=Q(is_active=True) | Q(role='ADMIN', status='ACTIVE') | Q(status='ANONYMIZED'), name='ck_u_active_state'),
            models.CheckConstraint(condition=Q(gender__isnull=False) | Q(role='ADMIN') | Q(status='ANONYMIZED'), name='ck_u5_gender_required'),
            models.CheckConstraint(
                condition=Q(failed_login_count__gte=0, failed_login_count__lte=5)
                & (Q(login_locked_until__isnull=True) | Q(failed_login_count=5)),
                name='ck_u6_login_lock',
            ),
            models.CheckConstraint(condition=Q(token_version__gte=0), name='ck_u_token_version'),
        ]

    def __str__(self):
        return self.phone or f'Anonymized account {self.pk}'

    def has_perm(self, perm, obj=None):
        return bool(self.is_active and self.is_superuser)

    def has_module_perms(self, app_label):
        return bool(self.is_active and self.is_superuser)

    @property
    def is_anonymous(self):
        return False

    @property
    def is_authenticated(self):
        return True


class DriverProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.PROTECT)
    is_online = models.BooleanField(default=False)
    online_changed_at = models.DateTimeField(null=True, blank=True)
    online_snapshot_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    online_snapshot_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    online_snapshot_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'driver_profile'
        constraints = [
            models.CheckConstraint(
                condition=(Q(online_snapshot_lat__isnull=True, online_snapshot_lng__isnull=True, online_snapshot_at__isnull=True)
                           | Q(online_snapshot_lat__isnull=False, online_snapshot_lng__isnull=False, online_snapshot_at__isnull=False)),
                name='ck_driver_snapshot_pair',
            ),
        ]


class GenderChangeHistory(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    old_gender = models.CharField(max_length=6)
    new_gender = models.CharField(max_length=6)
    changed_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = 'gender_change_history'
        indexes = [models.Index(fields=['user', '-changed_at'], name='ix_gender_user_changed')]
        constraints = [
            models.CheckConstraint(condition=Q(old_gender__in=['FEMALE', 'MALE']), name='ck_gender_old'),
            models.CheckConstraint(condition=Q(new_gender__in=['FEMALE', 'MALE']), name='ck_gender_new'),
            models.CheckConstraint(condition=~Q(old_gender=F('new_gender')), name='ck_gender_changed'),
        ]


class OtpChallenge(models.Model):
    class Purpose(models.TextChoices):
        PHONE_VERIFICATION = 'PHONE_VERIFICATION'
        PHONE_CHANGE = 'PHONE_CHANGE'
        GENDER_CHANGE = 'GENDER_CHANGE'
        ACCOUNT_RESTORE = 'ACCOUNT_RESTORE'

    class DeliveryMode(models.TextChoices):
        SIMULATED = 'SIMULATED'
        SMS = 'SMS'

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    purpose = models.CharField(max_length=25, choices=Purpose.choices)
    target_phone = models.CharField(max_length=20)
    code_hash = models.CharField(max_length=128)
    delivery_mode = models.CharField(max_length=10, choices=DeliveryMode.choices)
    request_ip = InetAddressField()
    created_at = models.DateTimeField(db_default=Now())
    expires_at = models.DateTimeField()
    wrong_attempts = models.SmallIntegerField(default=0)
    invalidated_at = models.DateTimeField(null=True, blank=True)
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'otp_challenge'
        indexes = [
            models.Index(fields=['target_phone', 'created_at'], name='ix_otp_phone_created'),
            models.Index(fields=['user', 'purpose', 'created_at'], name='ix_otp_user_purpose'),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(purpose__in=OTP_PURPOSE_VALUES), name='ck_otp_purpose'),
            models.CheckConstraint(condition=Q(delivery_mode__in=['SIMULATED', 'SMS']), name='ck_otp_delivery'),
            models.CheckConstraint(condition=Q(wrong_attempts__gte=0, wrong_attempts__lte=5), name='ck_otp_attempts'),
            models.CheckConstraint(condition=Q(expires_at=F('created_at') + models.Value(__import__('datetime').timedelta(minutes=5))), name='ck_otp_expiry'),
            models.UniqueConstraint(fields=['user', 'purpose'], condition=Q(invalidated_at__isnull=True, consumed_at__isnull=True), name='uq_otp_live_purpose'),
        ]


class LoginIpState(models.Model):
    ip = InetAddressField(primary_key=True)
    window_started_at = models.DateTimeField()
    failed_count = models.IntegerField()
    blocked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'login_ip_state'
        constraints = [
            models.CheckConstraint(condition=Q(failed_count__gte=0, failed_count__lte=20), name='ck_i1_failed_count'),
            models.CheckConstraint(condition=Q(blocked_until__isnull=True) | Q(failed_count=20), name='ck_i2_blocked'),
        ]


class RateLimitCounter(models.Model):
    class Scope(models.TextChoices):
        OTP_COOLDOWN = 'OTP_COOLDOWN'
        OTP_IP = 'OTP_IP'
        OTP_PHONE = 'OTP_PHONE'

    scope = models.CharField(max_length=12, choices=Scope.choices)
    key = models.CharField(max_length=64)
    window_started_at = models.DateTimeField()
    window_seconds = models.SmallIntegerField()
    request_count = models.IntegerField()
    pk = models.CompositePrimaryKey('scope', 'key')

    class Meta:
        db_table = 'rate_limit_counter'
        constraints = [
            models.CheckConstraint(condition=Q(scope__in=['OTP_COOLDOWN', 'OTP_IP', 'OTP_PHONE']), name='ck_l_scope'),
            models.CheckConstraint(
                condition=(Q(scope='OTP_COOLDOWN', window_seconds=60) | (~Q(scope='OTP_COOLDOWN') & Q(window_seconds=900))),
                name='ck_l1_window_seconds',
            ),
            models.CheckConstraint(condition=Q(request_count__gte=1), name='ck_l2_min_count'),
            models.CheckConstraint(
                condition=(Q(scope='OTP_COOLDOWN', request_count__lte=1)
                           | Q(scope='OTP_IP', request_count__lte=10)
                           | Q(scope='OTP_PHONE', request_count__lte=3)),
                name='ck_l3_counter_ceiling',
            ),
        ]
