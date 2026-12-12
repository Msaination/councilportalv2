"""Import councillor photos as user avatars.

Usage:
    manage.py import_avatars tmp/UserProfiles.xlsx python/media/files/2026/12
    manage.py import_avatars tmp/UserProfiles.xlsx <photo_dir> --dry-run
    manage.py import_avatars tmp/UserProfiles.xlsx <photo_dir> --overwrite

The spreadsheet needs a ``photo_number`` column matching ``username``. Files
are matched on the number at the end of the photo number ("ward-13-7914" →
"Ward-13-7914.jpg"), which tolerates the file name's casing and prefix.
Users who already have an avatar are skipped unless --overwrite is passed.
"""

from __future__ import annotations

import os
import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from accounts.models import UserProfile

# photo_number values that do not carry the number used in the file name.
PHOTO_OVERRIDES = {
    'ward-28-': 'Ward-28.jpg',
    'ward-12-': 'WARD-12-8086.jpg',
}

IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}


def trailing_number(value: str) -> str | None:
    match = re.search(r'(\d{3,})$', value.strip())
    return match.group(1) if match else None


class Command(BaseCommand):
    help = 'Load each user\'s avatar from a photo sheet and photo folder.'

    def add_arguments(self, parser):
        parser.add_argument('sheet', help='UserProfiles.xlsx path')
        parser.add_argument('photo_dir', help='Folder holding the photo files')
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument(
            '--overwrite', action='store_true',
            help='Replace avatars that are already set.',
        )

    def handle(self, *args, **options):
        try:
            from openpyxl import load_workbook
        except ImportError as exc:  # pragma: no cover - environment issue
            raise CommandError('openpyxl is required: pip install openpyxl') from exc

        photo_dir = options['photo_dir']
        if not os.path.isdir(photo_dir):
            raise CommandError(f'Photo folder not found: {photo_dir}')

        by_number = self._index_photos(photo_dir)
        rows = self._sheet_rows(load_workbook(options['sheet'], data_only=True).active)

        applied, skipped = 0, []
        for row in rows:
            username = row.get('username')
            photo = str(row.get('photo_number') or '').strip()
            if not photo:
                skipped.append((username, 'no photo number'))
                continue

            filename = PHOTO_OVERRIDES.get(photo) or by_number.get(trailing_number(photo) or photo)
            if not filename:
                skipped.append((username, f'no file for {photo}'))
                continue

            profile = self._profile_for(row)
            if profile is None:
                skipped.append((username, 'user not found'))
                continue
            if profile.avatar and not options['overwrite']:
                skipped.append((username, 'avatar already set'))
                continue

            if not options['dry_run']:
                self._save(profile, os.path.join(photo_dir, filename), filename)
            applied += 1

        verb = 'Would apply' if options['dry_run'] else 'Applied'
        self.stdout.write(self.style.SUCCESS(f'{verb} {applied} avatar(s).'))
        for username, reason in skipped:
            self.stdout.write(f'  skipped {username}: {reason}')

    @staticmethod
    def _index_photos(photo_dir: str) -> dict[str, str]:
        index: dict[str, str] = {}
        for filename in os.listdir(photo_dir):
            stem, ext = os.path.splitext(filename)
            if ext.lower() not in IMAGE_EXTENSIONS:
                continue
            number = trailing_number(stem)
            if number:
                index[number] = filename
        return index

    @staticmethod
    def _sheet_rows(sheet) -> list[dict[str, object]]:
        headers = [str(cell.value or '').strip() for cell in next(sheet.iter_rows())]
        return [dict(zip(headers, row)) for row in sheet.iter_rows(min_row=2, values_only=True)]

    @staticmethod
    def _profile_for(row: dict[str, object]) -> UserProfile | None:
        from django.contrib.auth import get_user_model

        user_model = get_user_model()
        user = None
        if row.get('user_id'):
            user = user_model.objects.filter(pk=row['user_id']).first()
        if user is None and row.get('username'):
            user = user_model.objects.filter(username=row['username']).first()
        if user is None:
            return None
        profile, _ = UserProfile.objects.get_or_create(user=user)
        return profile

    @staticmethod
    def _save(profile: UserProfile, path: str, filename: str) -> None:
        previous = profile.avatar.name if profile.avatar else ''
        with open(path, 'rb') as handle:
            profile.avatar.save(filename, handle, save=True)
        # Drop the replaced file so media/avatars does not accumulate orphans.
        if previous and previous != profile.avatar.name:
            old_path = os.path.join(settings.MEDIA_ROOT, previous)
            if os.path.exists(old_path):
                os.remove(old_path)
