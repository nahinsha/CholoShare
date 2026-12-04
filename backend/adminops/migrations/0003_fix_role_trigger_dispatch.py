from django.db import migrations

from ._stage1_sql import T1_T2_T10_FUNCTIONS_SQL


class Migration(migrations.Migration):
    dependencies = [
        ('adminops', '0002_stage1_integrity'),
        ('rides', '0002_remove_ridestatushistory_ck_h3_reason_and_more'),
    ]

    operations = [
        migrations.RunSQL(T1_T2_T10_FUNCTIONS_SQL, reverse_sql=migrations.RunSQL.noop),
    ]
