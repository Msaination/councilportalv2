"""Reset bootstrap passwords for accounts still requiring first-login change."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import UserProfile

User = get_user_model()


class Command(BaseCommand):
    help = (
        'Reset passwords for users still flagged for a forced first-login '
        'password change.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Report the number of matching accounts without changing them.',
        )

    def handle(self, *args, **options):
        pending = UserProfile.objects.filter(
            must_change_password=True,
        ).select_related('user')
        count = pending.count()
        if options['dry_run']:
            self.stdout.write(f'{count} pending account(s) would be updated.')
            return

        with transaction.atomic():
            for profile in pending.iterator():
                user = profile.user
                user.set_password(settings.DEFAULT_NEW_USER_PASSWORD)
                user.save(update_fields=['password'])

        self.stdout.write(self.style.SUCCESS(
            f'Updated bootstrap passwords for {count} pending account(s). '
            'Forced password changes remain enabled.'
        ))
