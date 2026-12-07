from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [('accounts', '0001_initial')]

    operations = [
        migrations.AddField('driverprofile', 'online_snapshot_lat', models.DecimalField(blank=True, decimal_places=6, max_digits=9, null=True)),
        migrations.AddField('driverprofile', 'online_snapshot_lng', models.DecimalField(blank=True, decimal_places=6, max_digits=9, null=True)),
        migrations.AddField('driverprofile', 'online_snapshot_at', models.DateTimeField(blank=True, null=True)),
        migrations.AddConstraint('driverprofile', models.CheckConstraint(
            condition=(Q(online_snapshot_lat__isnull=True, online_snapshot_lng__isnull=True, online_snapshot_at__isnull=True)
                       | Q(online_snapshot_lat__isnull=False, online_snapshot_lng__isnull=False, online_snapshot_at__isnull=False)),
            name='ck_driver_snapshot_pair')),
    ]
