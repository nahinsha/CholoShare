from django.db import models


class InetAddressField(models.CharField):
    description = 'PostgreSQL inet address'

    def __init__(self, *args, **kwargs):
        kwargs.setdefault('max_length', 39)
        super().__init__(*args, **kwargs)

    def db_type(self, connection):
        return 'inet'
