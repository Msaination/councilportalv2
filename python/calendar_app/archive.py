"""Meeting archive helpers: archive creation, pack moves, and sealing.

An archive folder is an ordinary resource Category, so preview, download
logging, ACL and search keep working. The lifecycle is the only special
behaviour: a meeting's documents stay in their normal committee folder while
the meeting is upcoming, then move into the sealed archive 24 hours after it
ends.
"""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify

from .models import ARCHIVE_DELAY


ARCHIVE_ROOT_SLUG = 'meeting-archive'
ARCHIVE_ROOT_TITLE = 'Meeting Archive'


def archive_root():
    """Year-bucket parent. Scoped to RESTRICTED ACCESS: only year folders
    carry an audience, never the root, so browsing the root grants nothing.

    The root is structural navigation, not a meeting folder: it carries no
    archive flag, so ordinary members may browse through it. Each meeting
    folder inside still gates itself until sealed."""
    from documents.models import Category, restricted_team

    root, _ = Category.objects.get_or_create(
        slug=ARCHIVE_ROOT_SLUG,
        defaults={
            'title': ARCHIVE_ROOT_TITLE,
            'description': 'Sealed per-meeting folders, grouped by year.',
            'team': restricted_team(),
            'is_published': True,
            'is_shareable': False,
        },
    )
    return root


def year_bucket(year):
    """One folder per year under the archive root (created on demand).

    Structural navigation like the root: no archive flag, always browsable.
    Only the per-meeting folders beneath it hide until sealed."""
    from documents.models import Category, restricted_team

    root = archive_root()
    bucket, _ = Category.objects.get_or_create(
        slug=f'meeting-archive-{year}',
        defaults={
            'title': str(year),
            'description': f'Sealed meeting folders for {year}.',
            'parent': root,
            'team': restricted_team(),
            'is_published': True,
            'is_shareable': False,
        },
    )
    return bucket


def archive_slug(meeting):
    """Globally unique slug: the id prevents same-titled meeting clashes."""
    base = slugify(meeting.title) or 'meeting'
    return f'mtg-{meeting.pk}-{base}'[:50]


def create_archive_for_meeting(meeting):
    """Create the per-meeting archive folder with the meeting's ACL copied.

    Created when the meeting's documents are archived, never while the pack
    is still staged in the committee folder. The team replaces nothing — the
    folder gets its own committee — while group and user allowlists stack
    exactly like any subfolder scoping.

    Create the ACL in the same step, never later: a folder created without
    its audience leaks confidential annexures to archive browsers.
    """
    from documents.models import Category

    if meeting.archive_category_id:
        return meeting.archive_category
    bucket = year_bucket(meeting.starts_at.year)
    folder = Category.objects.create(
        title=f'{meeting.starts_at:%Y-%m-%d} {meeting.title}',
        slug=archive_slug(meeting),
        description=f'Archive for meeting on {meeting.starts_at:%Y-%m-%d}.',
        parent=bucket,
        team=meeting.team,
        owner=meeting.created_by,
        is_published=True,
        is_shareable=False,
        is_archive=True,  # hidden from ordinary members until sealed
    )
    folder.access_groups.set(meeting.groups.all())
    folder.access_users.set(meeting.attendees.all())
    meeting.archive_category = folder
    meeting.save(update_fields=['archive_category'])
    return folder


def staging_folder(meeting):
    """Folder holding a meeting's documents while the meeting is upcoming.

    The meeting's explicit collection wins; otherwise the committee's root
    folder is home (COUNCIL for council meetings, MAYORAL for mayoral ones).
    """
    from documents.models import Category

    if meeting.category_id:
        return meeting.category
    if meeting.team_id is None:
        return None
    return (
        Category.objects.filter(parent__isnull=True, team_id=meeting.team_id)
        .exclude(slug=ARCHIVE_ROOT_SLUG)
        .order_by('id')
        .first()
    )


def _within(category, root):
    """True when *category* is *root* or sits anywhere beneath it."""
    seen = set()
    current = category
    while current is not None and current.pk not in seen:
        if current.pk == root.pk:
            return True
        seen.add(current.pk)
        current = current.parent
    return False


def _relative_path(category, root):
    """Folders from *root* (exclusive) down to *category* (inclusive)."""
    path = []
    seen = set()
    current = category
    while current is not None and current.pk not in seen:
        if current.pk == root.pk:
            return list(reversed(path))
        seen.add(current.pk)
        path.append(current)
        current = current.parent
    return []


def _mirror_folder(meeting, source, root, folder, cache):
    """Mirror the active folder path beneath the archive folder.

    A pack staged in ``COUNCIL/Annexures`` archives into
    ``Archive/.../Annexures`` so the reader keeps the same grouping.
    """
    from documents.models import Category

    parent = folder
    for node in _relative_path(source, root):
        key = (parent.pk, node.pk)
        if key not in cache:
            child, _ = Category.objects.get_or_create(
                slug=f'mtg-{meeting.pk}-{node.pk}-{node.slug}'[:50],
                defaults={
                    'title': node.title,
                    'parent': parent,
                    'owner': meeting.created_by,
                    'is_published': True,
                    'is_shareable': False,
                },
            )
            cache[key] = child
        parent = cache[key]
    return parent


def _move_meeting_files(meeting, folder):
    """Move the meeting's staged files into its archive folder.

    Files already in a sealed archive stay put: they belong to the meeting
    that sealed them. Library files attached by reference from outside the
    meeting's staging folder also stay, so a policy linked from a meeting is
    never swallowed into its archive.
    """
    staging_root = staging_folder(meeting)
    mirrored = {}
    for stored in meeting.files.select_related('category'):
        current = stored.category
        if current is not None and current.is_sealed:
            continue
        if current is not None and current.pk == folder.pk:
            continue
        if current is None:
            destination = folder
        elif staging_root is not None and _within(current, staging_root):
            destination = _mirror_folder(
                meeting, current, staging_root, folder, mirrored,
            )
        else:
            continue
        if stored.category_id != destination.pk:
            stored.category = destination
            stored.save(update_fields=['category'])


def archive_meeting(meeting):
    """Move a due meeting's documents into a sealed archive.

    Idempotent: a sealed meeting, or a file already in place, is left alone.
    """
    if not meeting.is_archive_due:
        return None
    folder = meeting.archive_category
    if folder is not None and folder.is_sealed:
        return folder
    with transaction.atomic():
        folder = create_archive_for_meeting(meeting)
        _move_meeting_files(meeting, folder)
        folder.seal()
    return folder


def archive_due_meetings(now=None):
    """Archive every meeting whose 24-hour staging window has closed."""
    from .models import Meeting

    now = now or timezone.now()
    cutoff = now - ARCHIVE_DELAY
    due = Meeting.objects.filter(
        Q(ends_at__lt=cutoff) |
        Q(ends_at__isnull=True, starts_at__lt=cutoff),
    ).filter(
        Q(archive_category__isnull=True) |
        Q(archive_category__archived_at__isnull=True),
    ).select_related('archive_category')

    archived = []
    for meeting in due:
        folder = archive_meeting(meeting)
        if folder is not None:
            archived.append(folder)
    return archived


def seal_archive_for_meeting(meeting, retain_months=12):
    """Seal the folder once its staging period ends. Returns True when sealed."""
    folder = meeting.archive_category
    if folder is None or folder.is_sealed:
        return False
    return folder.seal(retain_months=retain_months)
