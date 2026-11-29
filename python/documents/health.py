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

from accounts.models import Membership, Team
from calendar_app.models import Meeting
from documents.models import Category, DownloadLog, StoredFile, UploadLog

RECENT_UPLOAD_LIMIT = 5


class HealthScope:
    """The slice of Document Management a viewer is allowed to see.

    Superusers and staff see everything. A committee owner — someone with an
    OWNER or ADMIN membership — sees only the committees they hold, so the
    figures can never describe documents they have no right to read.

    Scope is defined the same way ``team_coverage`` counts: an object belongs
    to a committee when its own ``team`` is that committee, or (for files)
    when the folder holding it is. That keeps the panel internally consistent.

    Figures that are only meaningful globally — documents with no folder,
    documents with no committee — are returned as ``None`` for a scoped
    viewer rather than ``0``. Zero would read as "you have none", which is a
    different and false statement.
    """

    def __init__(self, user):
        self.user = user
        self.is_global = bool(
            user and user.is_authenticated and
            (user.is_staff or user.is_superuser)
        )
        self.team_ids = set()
        if not self.is_global:
            self.team_ids = set(
                Membership.objects
                .filter(
                    user=user,
                    role__in=(Membership.Role.OWNER, Membership.Role.ADMIN),
                )
                .values_list('team_id', flat=True)
            )

    @property
    def label(self):
        return 'all' if self.is_global else 'committee'

    def category_ids(self):
        """In-scope category ids, honouring ancestor team inheritance.

        A folder nested inside a committee's folder belongs to that committee
        even without a team of its own — the same rule `_can_view` applies.
        Without this the panel would count a subfolder the owner can actually
        open as somebody else's.

        A subfolder that names its own team overrides the inherited one, so a
        committee that owns SECTION 79 does not get counts for a branch that
        was handed to SECTION 80.

        Returns None for a global scope, meaning "no filter".
        """
        if self.is_global:
            return None

        categories = list(Category.objects.filter(is_published=True))
        children = defaultdict(list)
        for category in categories:
            children[category.parent_id].append(category)

        allowed = set()
        stack = [(category, None) for category in children[None]]
        while stack:
            category, inherited = stack.pop()
            owning_team = (
                category.team_id if category.team_id is not None
                else inherited
            )
            in_scope = owning_team in self.team_ids
            if in_scope:
                allowed.add(category.id)
            for child in children[category.id]:
                stack.append((child, owning_team))
        return allowed

    def _file_scoped(self, prefix=''):
        """Q for files belonging to one of the scope's committees."""
        return (
            Q(**{f'{prefix}team_id__in': self.team_ids}) |
            Q(**{f'{prefix}category_id__in': self.category_ids()})
        )

    def categories(self):
        qs = Category.objects.filter(is_published=True)
        ids = self.category_ids()
        if ids is None:
            return qs
        return qs.filter(id__in=ids)

    def files(self):
        qs = StoredFile.objects.filter(is_published=True)
        if self.is_global:
            return qs
        return qs.filter(self._file_scoped())

    def meetings(self):
        qs = Meeting.objects.all()
        if self.is_global:
            return qs
        return qs.filter(team_id__in=self.team_ids)

    def upload_logs(self):
        qs = UploadLog.objects.all()
        if self.is_global:
            return qs
        return qs.filter(self._file_scoped(prefix='file__'))

    def download_logs(self):
        qs = DownloadLog.objects.all()
        if self.is_global:
            return qs
        return qs.filter(self._file_scoped(prefix='file__'))

    def teams(self):
        qs = Team.objects.all()
        if self.is_global:
            return qs
        return qs.filter(id__in=self.team_ids)


def normalise_title(title):
    """Collapse whitespace and case so cosmetic differences compare equal."""
    return ' '.join((title or '').split()).casefold()


def category_file_totals(scope):
    """Map each in-scope category id to the published files in its subtree.

    Computed in Python from a single prefetch. `Category.total_file_count()`
    recurses one query per node, which is fine for a single page render but
    wasteful when the whole tree is walked — and impossible to bound.

    The parent walk stops at any category outside the scope, so a committee
    owner's totals never include documents filed above their committee.
    """
    categories = list(scope.categories().prefetch_related('files'))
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


def meetings_without_records(scope, totals):
    """Past meetings with no attached document and no populated folder.

    Future meetings are excluded on purpose: one that has not happened yet
    cannot be expected to have minutes.

    ``prefetch_related('files')`` rather than ``select_related``: this is a
    many-to-many now, and the check below must not fire a query per meeting.
    """
    missing = []
    past = (scope.meetings()
            .filter(starts_at__lt=timezone.now())
            .select_related('category', 'team')
            .prefetch_related('files')
            .order_by('-starts_at'))
    for meeting in past:
        if any(meeting.files.all()):
            continue
        if meeting.category_id and totals.get(meeting.category_id, 0) > 0:
            continue
        missing.append(meeting)
    return missing


def duplicate_category_groups(scope):
    """Categories whose title repeats within the same parent and team.

    Scope matters: SECTION 79 and SECTION 80 both legitimately hold a
    "Technical Services" folder, so grouping by title alone would report
    false duplicates. Only a repeat *under the same parent* is a real clash.
    """
    groups = defaultdict(list)
    for category in scope.categories().order_by('id'):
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


def team_coverage(scope):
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
        scope.teams()
        .annotate(
            category_count=Count(
                'categories', filter=Q(categories__is_published=True),
                distinct=True),
            meeting_count=Count('meetings', distinct=True),
        )
        .order_by('name')
    )

    documents_by_team = defaultdict(set)
    for file_id, team_id, category_team_id in (
        scope.files().values_list('id', 'team_id', 'category__team_id')
    ):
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


def recent_uploads(scope, limit=RECENT_UPLOAD_LIMIT):
    """Newest uploads the viewer may see, newest first."""
    logs = (scope.upload_logs()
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


def document_health(user):
    """Assemble the report for GET /api/admin/stats/document-health/.

    ``user`` decides the scope: staff see the whole portal, committee owners
    see only their committees. Every figure below is filtered through it.
    """
    scope = HealthScope(user)
    published_files = scope.files()
    published_categories = scope.categories()

    totals = category_file_totals(scope)
    missing_meetings = meetings_without_records(scope, totals)

    storage_bytes = published_files.aggregate(
        total=Sum('filesize'))['total'] or 0

    empty_categories = sum(
        1 for category_id in totals if totals[category_id] == 0
    )

    earliest_download = (scope.download_logs()
                         .order_by('downloaded_at')
                         .values_list('downloaded_at', flat=True)
                         .first())

    # These two are statements about the *portal*, not about any committee,
    # so a scoped viewer is told "not applicable" rather than "zero".
    unfiled_documents = (
        published_files.filter(category__isnull=True).count()
        if scope.is_global else None
    )
    unassigned = (
        {
            'documents': published_files.filter(team__isnull=True).count(),
            'categories': published_categories.filter(
                team__isnull=True).count(),
        }
        if scope.is_global else None
    )

    return {
        'generated_at': timezone.now().isoformat(),
        'scope': scope.label,
        'totals': {
            'documents': published_files.count(),
            'categories': published_categories.count(),
            'meetings': scope.meetings().count(),
            'upcoming_meetings': scope.meetings().filter(
                starts_at__gte=timezone.now()).count(),
            'storage_bytes': storage_bytes,
        },
        'health': {
            'unfiled_documents': unfiled_documents,
            'empty_categories': empty_categories,
            'meetings_without_records': len(missing_meetings),
            'never_downloaded': published_files.filter(
                download_count=0).count(),
            'duplicate_category_groups': len(duplicate_category_groups(scope)),
        },
        'duplicate_categories': duplicate_category_groups(scope),
        'meetings_missing_records': [
            {
                'id': meeting.id,
                'title': meeting.title,
                'starts_at': meeting.starts_at.isoformat(),
                'team': meeting.team.name if meeting.team_id else None,
            }
            for meeting in missing_meetings[:5]
        ],
        'recent_uploads': recent_uploads(scope),
        'coverage': team_coverage(scope),
        'unassigned': unassigned,
        # DownloadLog starts empty on a fresh portal. Without this the
        # "never downloaded" figure reads as a failure rather than an
        # absence of history, so the UI can caption it honestly.
        'download_history_since': (
            earliest_download.isoformat() if earliest_download else None
        ),
    }
