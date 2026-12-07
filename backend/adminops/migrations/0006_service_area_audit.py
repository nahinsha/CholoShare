from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [('adminops', '0005_d5_payment_method_until_paid')]

    operations = [
        migrations.AlterField(
            model_name='adminauditlog',
            name='action',
            field=models.CharField(max_length=20, choices=[
                ('RIDE_CANCEL', 'Ride Cancel'), ('POOL_FORCE_UNASSIGN', 'Pool Force Unassign'),
                ('VEHICLE_SUSPEND', 'Vehicle Suspend'), ('VEHICLE_REACTIVATE', 'Vehicle Reactivate'),
                ('USER_SUSPEND', 'User Suspend'), ('USER_REACTIVATE', 'User Reactivate'),
                ('EMERGENCY_RESOLVE', 'Emergency Resolve'), ('COMPLAINT_DECISION', 'Complaint Decision'),
                ('SENSITIVE_ACCESS', 'Sensitive Access'), ('SERVICE_AREA_UPDATE', 'Service Area Update'),
            ]),
        ),
        migrations.AlterField(
            model_name='adminauditlog',
            name='target_type',
            field=models.CharField(max_length=20, choices=[
                ('RIDE_REQUEST', 'Ride Request'), ('POOL', 'Pool'), ('VEHICLE', 'Vehicle'),
                ('USER', 'User'), ('EMERGENCY_REPORT', 'Emergency Report'),
                ('DRIVER_COMPLAINT', 'Driver Complaint'), ('SERVICE_AREA', 'Service Area'),
            ]),
        ),
        migrations.RemoveConstraint('adminauditlog', 'ck_audit_action'),
        migrations.RemoveConstraint('adminauditlog', 'ck_audit_target_type'),
        migrations.RemoveConstraint('adminauditlog', 'ck_audit_action_target'),
        migrations.AddConstraint('adminauditlog', models.CheckConstraint(
            condition=Q(action__in=['RIDE_CANCEL', 'POOL_FORCE_UNASSIGN', 'VEHICLE_SUSPEND', 'VEHICLE_REACTIVATE', 'USER_SUSPEND', 'USER_REACTIVATE', 'EMERGENCY_RESOLVE', 'COMPLAINT_DECISION', 'SENSITIVE_ACCESS', 'SERVICE_AREA_UPDATE']),
            name='ck_audit_action')),
        migrations.AddConstraint('adminauditlog', models.CheckConstraint(
            condition=Q(target_type__in=['RIDE_REQUEST', 'POOL', 'VEHICLE', 'USER', 'EMERGENCY_REPORT', 'DRIVER_COMPLAINT', 'SERVICE_AREA']),
            name='ck_audit_target_type')),
        migrations.AddConstraint('adminauditlog', models.CheckConstraint(
            condition=Q(action='RIDE_CANCEL', target_type='RIDE_REQUEST')
                | Q(action='POOL_FORCE_UNASSIGN', target_type='POOL')
                | Q(action__in=['VEHICLE_SUSPEND', 'VEHICLE_REACTIVATE'], target_type='VEHICLE')
                | Q(action__in=['USER_SUSPEND', 'USER_REACTIVATE', 'SENSITIVE_ACCESS'], target_type='USER')
                | Q(action='EMERGENCY_RESOLVE', target_type='EMERGENCY_REPORT')
                | Q(action='COMPLAINT_DECISION', target_type='DRIVER_COMPLAINT')
                | Q(action='SERVICE_AREA_UPDATE', target_type='SERVICE_AREA'),
            name='ck_audit_action_target')),
    ]
