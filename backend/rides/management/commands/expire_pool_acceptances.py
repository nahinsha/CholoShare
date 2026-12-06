from django.core.management.base import BaseCommand

from rides.services import expire_open_pools


class Command(BaseCommand):
    help = 'Unassign OPEN pools whose five-minute Driver acceptance deadline elapsed.'

    def handle(self, *args, **options):
        expired_ids = expire_open_pools()
        self.stdout.write(f'Expired {len(expired_ids)} pool(s).')
