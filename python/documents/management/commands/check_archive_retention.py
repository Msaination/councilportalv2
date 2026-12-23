"""Weekly reminder: which sealed archives have passed their retention date.

Usage:
    manage.py check_archive_retention              # email the administrators
    manage.py check_archive_retention --dry-run    # print, send nothing
    manage.py check_archive_retention --to a@b.c   # one-off recipient

Nothing is deleted here — expiry is a review trigger. An administrator
opens the folder and presses Purge once the record has served its time
(see CategoryViewSet.purge).

Schedule it weekly, e.g. Monday 07:00:
    0 7 * * 1  cd /srv/ecop/python && ../.venv/bin/python \
               manage.py check_archive_retention >> /var/log/ecop-retention.log 2>&1
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.core.mail import send_mail
from django.db.models import Q
from django.utils import timezone

from documents.models import Category

User = get_user_model()

PURGE_PERMISSION_CODENAME = 'manage_content'


def expired_archives():
    """Sealed archive folders whose retention date has passed, oldest first."""
    return (
        Category.objects.filter(
            is_archive=True,
            archived_at__isnull=False,
            retain_until__lte=timezone.localdate(),
        )
        .order_by('retain_until', 'title')
    )


def expiry_notice(folders):
    """Subject and body for the reminder email."""
    lines = [
        'The following sealed archives have passed their retention date and',
        'can be reviewed for purging at /dashboard/collections:',
        '',
    ]
    for folder in folders:
        lines.append(
            f'  • {folder.title}\n'
            f'    retention ended {folder.retain_until:%Y-%m-%d} — '
            f'/dashboard/collections/{folder.slug}',
        )
    lines += [
        '',
        'Nothing has been deleted. Open a folder and use "Purge archive"',
        'once you are satisfied it no longer needs to be kept.',
    ]
    return f'{len(folders)} archive(s) past retention', '\n'.join(lines)


def administrators_with_email():
    """Active users who can purge an archive and have an address to reach."""
    return (
        User.objects.filter(is_active=True)
        .exclude(email='')
        .filter(
            Q(is_superuser=True)
            | Q(user_permissions__codename=PURGE_PERMISSION_CODENAME)
            | Q(groups__permissions__codename=PURGE_PERMISSION_CODENAME),
        )
        .distinct()
    )


class Command(BaseCommand):
    help = 'Email a reminder listing archives whose retention has expired.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Print the list instead of sending email.',
        )
        parser.add_argument(
            '--to', action='append', default=[],
            help='Send to this address instead of the portal administrators. '
                 'Repeatable.',
        )

    def handle(self, *args, **options):
        folders = list(expired_archives())
        if not folders:
            self.stdout.write('No archives past retention. Nothing to send.')
            return

        subject, body = expiry_notice(folders)

        if options['dry_run']:
            self.stdout.write(subject)
            self.stdout.write(body)
            return

        recipients = options['to'] or sorted(
            user.email for user in administrators_with_email()
        )
        if not recipients:
            self.stdout.write(self.style.WARNING(
                'No recipients found — set --to, or give an administrator '
                'an email address.',
            ))
            return

        send_mail(subject, body, None, recipients, fail_silently=False)
        self.stdout.write(self.style.SUCCESS(
            f'Reminder sent to {len(recipients)} recipient(s) '
            f'about {len(folders)} archive(s).',
        ))
