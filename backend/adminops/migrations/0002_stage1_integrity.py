from django.db import migrations

from ._stage1_sql import RESTRICT_FK_SQL, REVERSE_SQL, STAGE1_SQL, TRIGGER_SQL


class Migration(migrations.Migration):
    dependencies = [
        ('accounts', '0001_initial'),
        ('adminops', '0001_initial'),
        ('notifications', '0001_initial'),
        ('rides', '0001_initial'),
        ('safety', '0001_initial'),
        ('vehicles', '0001_initial'),
    ]

    operations = [
        migrations.RunSQL(STAGE1_SQL, reverse_sql=REVERSE_SQL),
        migrations.RunSQL(RESTRICT_FK_SQL, reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(TRIGGER_SQL, reverse_sql=migrations.RunSQL.noop),
    ]
