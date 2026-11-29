"""Document Management health report.

Document Management is the reason ECoP exists; complaints are an integration
on top of it. This module therefore answers questions about the *documents*,
never about CMS complaints, and it deliberately reports what is **missing**
rather than what exists — a dashboard that only counts successes tells an
administrator nothing they can act on.

Every figure here reads correctly at zero, so a freshly seeded install is not
shown a wall of alarming numbers.
"""

from collections import defaultdict

from django.db.models import Count, Q, Sum
from django.utils import timezone

from accounts.models import Team
from calendar_app.models import Meeting
from documents.models import Category, DownloadLog, StoredFile, UploadLog

RECENT_UPLOAD_LIMIT = 5


def normalise_title(title):
    """Collapse whitespace and case so cosmetic differences compare equal."""
    return ' '.join((title or '').split()).casefold()


def category_file_totals():
    """Map each published category id to the published files in its subtree.

    Computed in Python from a single prefetch. `Category.total_file_count()`
    recurses one query per node, which is fine for a single page render but
    wasteful when the whole tree is walked — and impossible to bound.
    """
    categories = list(
        Category.objects.filter(is_published=True).prefetch_related('files'),
    )
    by_id = {category.id: category for category in categories}
    own = {
        category.id: sum(
            1 for stored in category.files.all() if stored.is_published
        )
        for category in categories
    }

    totals = {category.id: 0 for category in categories}
    for category in categories:
        node = category
        visited = set()
        while node is not None and node.id not in visited:
            visited.add(node.id)
            totals[node.id] += own[category.id]
            node = by_id.get(node.parent_id)
    return totals


def meetings_without_records(totals):
    """Past meetings with no attached document and no populated folder.

    Future meetings are excluded on purpose: one that has not happened yet
    cannot be expected to have minutes.
    """
    missing = []
    past = (Meeting.objects.filter(starts_at__lt=timezone.now())
            .select_related('category', 'file', 'team')
            .order_by('-starts_at'))
    for meeting in past:
        if meeting.file_id:
            continue
        if meeting.category_id and totals.get(meeting.category_id, 0) > 0:
            continue
        missing.append(meeting)
    return missing


def duplicate_category_groups():
    """Categories whose title repeats within the same parent and team.

    Scope matters: SECTION 79 and SECTION 80 both legitimately hold a
    "Technical Services" folder, so grouping by title alone would report
    false duplicates. Only a repeat *under the same parent* is a real clash.
    """
    groups = defaultdict(list)
    for category in Category.objects.order_by('id'):
        groups[(
            normalise_title(category.title),
            category.team_id,
            category.parent_id,
        )].append(category)

    duplicates = []
    for (title, team_id, parent_id), members in groups.items():
        if len(members) < 2:
            continue
        duplicates.append({
            'key': title,
            'team': team_id,
            'parent': parent_id,
            'members': [
                {
                    'id': category.id,
                    'title': category.title,
                    'slug': category.slug,
                    'documents': sum(
                        1 for stored in category.files.all()
                        if stored.is_published
                    ),
                }
                for category in members
            ],
        })
    return duplicates


def team_coverage():
    """Documents, folders, and meetings per committee.

    A document belongs to a committee either directly (``StoredFile.team``)
    or through the folder that holds it (``Category.team``) — the CMS treats
    both as scoping, so a file filed under a committee's folder must count
    for that committee even when its own ``team`` is blank.

    Summary counts are annotated; documents are tallied in Python from one
    query because they need a union of two relations, which would be either
    two annotations double-counting the overlap or a query per committee.
    Annotation names also avoid `categories` / `files` / `meetings`, which
    are Team's reverse accessors and raise "conflicts with a field".
    """
    teams = (
        Team.objects
        .annotate(
            category_count=Count(
                'categories', filter=Q(categories__is_published=True),
                distinct=True),
            meeting_count=Count('meetings', distinct=True),
        )
        .order_by('name')
    )

    documents_by_team = defaultdict(set)
    scoped = (StoredFile.objects.filter(is_published=True)
              .values_list('id', 'team_id', 'category__team_id'))
    for file_id, team_id, category_team_id in scoped:
        if team_id is not None:
            documents_by_team[team_id].add(file_id)
        if category_team_id is not None:
            documents_by_team[category_team_id].add(file_id)

    return [
        {
            'team_id': team.id,
            'team_name': team.name,
            'team_slug': team.slug,
            'documents': len(documents_by_team.get(team.id, ())),
            'categories': team.category_count,
            'meetings': team.meeting_count,
        }
        for team in teams
    ]


def recent_uploads(limit=RECENT_UPLOAD_LIMIT):
    """Newest uploads, newest first."""
    logs = (UploadLog.objects
            .select_related('file', 'user')
            .order_by('-uploaded_at')[:limit])
    return [
        {
            'id': log.id,
            'file_id': log.file_id,
            'file_title': log.file.title if log.file_id else '',
            'action': log.action,
            'username': log.user.username if log.user_id else None,
            'uploaded_at': log.uploaded_at.isoformat(),
        }
        for log in logs
    ]


def document_health():
    """Assemble the full report for GET /api/admin/stats/document-health/."""
    published_files = StoredFile.objects.filter(is_published=True)
    published_categories = Category.objects.filter(is_published=True)

    totals = category_file_totals()
    missing_meetings = meetings_without_records(totals)

    storage_bytes = published_files.aggregate(
        total=Sum('filesize'))['total'] or 0

    empty_categories = sum(
        1 for category_id in totals if totals[category_id] == 0
    )

    earliest_download = (DownloadLog.objects
                         .order_by('downloaded_at')
                         .values_list('downloaded_at', flat=True)
                         .first())

    return {
        'generated_at': timezone.now().isoformat(),
        'totals': {
            'documents': published_files.count(),
            'categories': published_categories.count(),
            'meetings': Meeting.objects.count(),
            'upcoming_meetings': Meeting.objects.filter(
                starts_at__gte=timezone.now()).count(),
            'storage_bytes': storage_bytes,
        },
        'health': {
            'unfiled_documents': published_files.filter(
                category__isnull=True).count(),
            'empty_categories': empty_categories,
            'meetings_without_records': len(missing_meetings),
            'never_downloaded': published_files.filter(
                download_count=0).count(),
            'duplicate_category_groups': len(duplicate_category_groups()),
        },
        'duplicate_categories': duplicate_category_groups(),
        'meetings_missing_records': [
            {
                'id': meeting.id,
                'title': meeting.title,
                'starts_at': meeting.starts_at.isoformat(),
                'team': meeting.team.name if meeting.team_id else None,
            }
            for meeting in missing_meetings[:5]
        ],
        'recent_uploads': recent_uploads(),
        'coverage': team_coverage(),
        'unassigned': {
            'documents': published_files.filter(team__isnull=True).count(),
            'categories': published_categories.filter(
                team__isnull=True).count(),
        },
        # DownloadLog starts empty on a fresh portal. Without this the
        # "never downloaded" figure reads as a failure rather than an
        # absence of history, so the UI can caption it honestly.
        'download_history_since': (
            earliest_download.isoformat() if earliest_download else None
        ),
    }
