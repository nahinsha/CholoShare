from django.core.management.base import BaseCommand
from django.core.management import call_command

from rides.services import expire_open_pools
from safety.services import auto_cancel_expired_interrupted_rides


class Command(BaseCommand):
    help = 'Unassign OPEN pools whose five-minute Driver acceptance deadline elapsed.'

    def handle(self, *args, **options):
        expired_ids = expire_open_pools()
        self.stdout.write(f'Expired {len(expired_ids)} pool(s).')
        cancelled_ids = auto_cancel_expired_interrupted_rides()
        self.stdout.write(f'Auto-cancelled {len(cancelled_ids)} interrupted ride(s).')
        # This command is the project's existing recurring maintenance entry
        # point; run the approved retention work alongside acceptance expiry.
        call_command('cleanup_retained_data')
