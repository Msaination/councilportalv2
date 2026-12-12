"""Make every portal user a member of the COUNCIL committee.

Usage:
    manage.py ensure_council_membership --dry-run
    manage.py ensure_council_membership

Council business (agendas, minutes, notices) is open to all members, so
every account belongs to COUNCIL. Existing members keep their role; nobody
is promoted to owner or admin by this command.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from accounts.models import Membership, Team


class Command(BaseCommand):
    help = 'Add every user to the COUNCIL committee as a member.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--slug', default='council')

    def handle(self, *args, **options):
        council = Team.objects.filter(slug=options['slug']).first()
        if council is None:
            raise CommandError(f'No committee with slug {options["slug"]!r}.')

        existing = set(
            Membership.objects.filter(team=council).values_list('user_id', flat=True)
        )
        missing = get_user_model().objects.exclude(pk__in=existing)

        if not options['dry_run']:
            Membership.objects.bulk_create(
                [Membership(team=council, user=user, role=Membership.Role.MEMBER)
                 for user in missing],
                ignore_conflicts=True,
            )

        verb = 'Would add' if options['dry_run'] else 'Added'
        self.stdout.write(self.style.SUCCESS(
            f'{verb} {missing.count()} user(s) to {council.name}.'))
