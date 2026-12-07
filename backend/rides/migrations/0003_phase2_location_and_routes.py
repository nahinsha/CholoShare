from pathlib import Path

import environ
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def grant_runtime_access(apps, schema_editor):
    env = environ.Env()
    env.read_env(Path(settings.PROJECT_ROOT) / '.env')
    app_role = schema_editor.connection.ops.quote_name(env('DB_APP_USER'))
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f'GRANT SELECT, INSERT, UPDATE ON TABLE service_area TO {app_role}')
        cursor.execute(f'REVOKE DELETE, TRUNCATE ON TABLE service_area FROM {app_role}')
        cursor.execute(f'GRANT SELECT, INSERT, DELETE ON TABLE ride_location_sample TO {app_role}')
        cursor.execute(f'REVOKE UPDATE, TRUNCATE ON TABLE ride_location_sample FROM {app_role}')
        cursor.execute(
            f'GRANT USAGE, SELECT ON SEQUENCE ride_location_sample_id_seq TO {app_role}'
        )


def revoke_runtime_access(apps, schema_editor):
    env = environ.Env()
    env.read_env(Path(settings.PROJECT_ROOT) / '.env')
    app_role = schema_editor.connection.ops.quote_name(env('DB_APP_USER'))
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f'REVOKE ALL ON TABLE service_area, ride_location_sample FROM {app_role}')
        cursor.execute(f'REVOKE ALL ON SEQUENCE ride_location_sample_id_seq FROM {app_role}')


class Migration(migrations.Migration):
    dependencies = [
        ('accounts', '0002_driver_location_snapshots'),
        ('rides', '0002_remove_ridestatushistory_ck_h3_reason_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField('riderequest', 'route_duration_s', models.IntegerField(blank=True, null=True)),
        migrations.AddField('riderequest', 'route_geometry', models.JSONField(blank=True, null=True)),
        migrations.AddField('pool', 'route_geometry', models.JSONField(blank=True, null=True)),
        migrations.AddField('pool', 'route_stops', models.JSONField(blank=True, null=True)),
        migrations.AddField('pool', 'route_distance_m', models.IntegerField(blank=True, null=True)),
        migrations.CreateModel(
            name='ServiceArea',
            fields=[
                ('id', models.SmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
                ('geometry', models.JSONField()),
                ('version', models.PositiveIntegerField(default=1)),
                ('updated_at', models.DateTimeField(db_default=__import__('django.db.models.functions', fromlist=['Now']).Now())),
                ('updated_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
            options={'db_table': 'service_area'},
        ),
        migrations.AddConstraint('servicearea', models.CheckConstraint(condition=models.Q(id=1), name='ck_service_area_singleton')),
        migrations.AddConstraint('servicearea', models.CheckConstraint(condition=models.Q(version__gte=1), name='ck_service_area_version')),
        migrations.CreateModel(
            name='RideLocationSample',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('latitude', models.DecimalField(decimal_places=5, max_digits=8)),
                ('longitude', models.DecimalField(decimal_places=5, max_digits=8)),
                ('accuracy_m', models.DecimalField(decimal_places=2, max_digits=7)),
                ('device_sampled_at', models.DateTimeField()),
                ('sequence', models.BigIntegerField()),
                ('received_at', models.DateTimeField(db_default=__import__('django.db.models.functions', fromlist=['Now']).Now())),
                ('driver', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('pool', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='rides.pool')),
                ('ride_request', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='rides.riderequest')),
            ],
            options={'db_table': 'ride_location_sample'},
        ),
        migrations.AddIndex('ridelocationsample', models.Index(fields=['ride_request', '-received_at'], name='ix_location_ride_received')),
        migrations.AddIndex('ridelocationsample', models.Index(fields=['received_at'], name='ix_location_retention')),
        migrations.AddConstraint('ridelocationsample', models.UniqueConstraint(fields=('ride_request', 'sequence'), name='uq_location_ride_sequence')),
        migrations.AddConstraint('ridelocationsample', models.CheckConstraint(condition=models.Q(latitude__gte=-90, latitude__lte=90), name='ck_location_lat')),
        migrations.AddConstraint('ridelocationsample', models.CheckConstraint(condition=models.Q(longitude__gte=-180, longitude__lte=180), name='ck_location_lng')),
        migrations.AddConstraint('ridelocationsample', models.CheckConstraint(condition=models.Q(accuracy_m__gt=0, accuracy_m__lte=100), name='ck_location_accuracy')),
        migrations.AddConstraint('ridelocationsample', models.CheckConstraint(condition=models.Q(sequence__gte=1), name='ck_location_sequence')),
        migrations.RunPython(grant_runtime_access, revoke_runtime_access),
    ]
