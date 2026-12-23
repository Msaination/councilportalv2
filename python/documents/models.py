"""
Domain models for the Emalahleni Council Portal resource repository.

Heavily inspired by Phoca Download (Joomla). Resource categories form a recursive
storehouse tree; files live in categories and may be stored locally or on an
external server. Access control is group/user based (Phoca-style ACL) so that a
resource category or file is visible only to whitelisted groups/users (or public
if unrestricted).
"""

import secrets

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from django.utils import timezone


# ─── ACL helpers (Phoca-style) ───────────────────────────────

# Committee that holds folders nobody has been given yet. It has no members,
# so anything scoped to it is readable by superusers only.
RESTRICTED_TEAM_SLUG = 'restricted-access'
RESTRICTED_TEAM_NAME = 'RESTRICTED ACCESS'


def restricted_team():
    """The committee that parks a folder until an administrator classifies it."""
    from accounts.models import Team

    team, _ = Team.objects.get_or_create(
        slug=RESTRICTED_TEAM_SLUG,
        defaults={'name': RESTRICTED_TEAM_NAME},
    )
    return team


def default_category_team(user, parent):
    """Which committee a brand-new folder belongs to.

    A subfolder gets no committee of its own so it keeps inheriting whatever
    the folder above it decides — including a later reassignment, which a
    copied team would silently survive.

    A root folder is scoped to the creator's active committee, or to
    RESTRICTED ACCESS when they have none. Deny-all is then explicit and
    visible in the admin rather than a blank that reads like an oversight.
    """
    if parent is not None:
        return None

    from accounts.models import get_active_team

    return get_active_team(user) or restricted_team()


def _enclosing_node(obj):
    """The folder that physically holds *obj*, if any."""
    category = getattr(obj, 'category', None)
    if category is not None:
        return category
    return getattr(obj, 'parent', None)


def _acl_chain(obj):
    """Yield *obj* then every enclosing folder, nearest first."""
    seen = set()
    current = obj
    while current is not None:
        # Keyed on model *and* pk: a file and a folder routinely share an id
        # (separate tables, separate sequences), and deduplicating on pk
        # alone would cut the chain off at the file.
        key = (current._meta.label_lower, current.pk)
        if key in seen:
            break
        seen.add(key)
        yield current
        current = _enclosing_node(current)


def _nearest_acl(obj):
    """The ACL in force for *obj*, resolved one dimension at a time.

    Each of team, allowed groups and allowed users is taken from the nearest
    folder that declares one, so anything not stated is inherited. A folder
    that *does* state its own rule replaces the inherited one — that is what
    lets a single subfolder be tighter than the committee folder around it
    (``SECTION 79 / In Committee`` closed to ETHICS while ``SECTION 79``
    itself stays open to its members).

    Resolving each dimension separately keeps the common case intact: adding
    a group allowlist to a subfolder does not discard the committee it
    inherited, it stacks on top of it.
    """
    team_id = None
    group_ids = None
    user_ids = None
    for node in _acl_chain(obj):
        if team_id is None:
            team_id = getattr(node, 'team_id', None)
        if group_ids is None:
            # `.all()` rather than `values_list()` so a prefetch_related on
            # the viewset is reused instead of re-querying per node.
            group_ids = [group.pk for group in node.access_groups.all()] or None
        if user_ids is None:
            user_ids = [member.pk for member in node.access_users.all()] or None
        if team_id is not None and group_ids and user_ids:
            break
    return team_id, group_ids, user_ids


def _in_sealed_archive(obj):
    """True when *obj* is, or sits inside, a sealed meeting archive.

    Sealing freezes the record; the flags live on the folder, so files
    inside it resolve through the enclosing chain rather than their own.
    """
    for node in _acl_chain(obj):
        if getattr(node, 'is_archive', False) and getattr(
                node, 'archived_at', None):
            return True
    return False


def _is_archive_navigation(obj):
    """The archive root and its year buckets: structure, not content.

    Browsable by any authenticated user so members can drill down to the
    years and meetings. Every meeting folder beneath them still gates
    itself — hidden until sealed, then its own committee allowlist — so
    this reveals only the shape of the archive, never its records.
    """
    from calendar_app.archive import ARCHIVE_ROOT_SLUG

    if getattr(obj, '_meta', None) is None:
        return False
    if obj._meta.label_lower != 'documents.category':
        return False
    if obj.slug == ARCHIVE_ROOT_SLUG:
        return True
    parent = getattr(obj, 'parent', None)
    return parent is not None and parent.slug == ARCHIVE_ROOT_SLUG


def _can_view(obj, user):
    """Return True if *user* is allowed to view *obj* (Category or StoredFile).

    Least privilege: nothing is visible until something grants it. A folder
    must name an audience — its committee, an allowed group, or named people
    — before any non-superuser can open it. Rules are inherited down the
    folder tree, so a permission stated on SECTION 79 also covers
    SECTION 79 / Technical Services, and one stated on a single subfolder
    covers only that subfolder's branch.

    Unsealed meeting archives are additionally hidden from ordinary members:
    the pre-meeting folder exists so staff can stage the agenda, but members
    open it only once the meeting ends and the folder is sealed. Staff,
    superusers and archive holders always open it.
    """
    if user.is_superuser:
        return True
    if not getattr(obj, 'is_published', True):
        return False

    if _is_archive_navigation(obj):
        return True

    if getattr(obj, 'is_archive', False) and not getattr(
            obj, 'archived_at', None):
        # Per-meeting folders hide pre-seal. Staff and archive holders
        # stage the agenda inside; ordinary members wait for the seal.
        if user.is_staff or user.has_perm('calendar_app.archive_meetings'):
            pass
        else:
            return False

    team_id, group_ids, user_ids = _nearest_acl(obj)

    # Deny by default: a folder that names nobody grants nobody. Silence is
    # not consent — a newly created folder is closed until an administrator
    # says who it is for.
    if team_id is None and not group_ids and not user_ids:
        return False

    # Naming people is the most specific statement a folder can make, so it
    # outranks the committee it would otherwise inherit: a confidential
    # branch can be opened to one named officer who is not a member.
    if user_ids and user.pk in user_ids:
        return True

    # Committee isolation: one committee's folder is invisible to the rest.
    if team_id is not None and not user.team_memberships.filter(
            team_id=team_id).exists():
        return False

    # Naming anyone at all is a decision to name *everyone* — so once a
    # allowlist exists, being a committee member is no longer enough. This is
    # what lets SECTION 79 / Corporate Services name its own staff while the
    # committee's other members keep the rest of SECTION 79.
    if not user_ids and not group_ids:
        return True
    return bool(group_ids) and user.groups.filter(pk__in=group_ids).exists()


class ACLResolver:
    """Answer "may this user view it?" for a whole tree, in a few queries.

    Serialising a category tree asks the same questions thousands of times:
    every folder, every file, and (for totals) every folder *again* per
    ancestor. ``_can_view`` answers each one from scratch, walking to the
    root and querying the M2Ms as it goes.

    This resolver mirrors ``_can_view``'s rules exactly, but loads all
    folders with their ACLs and the caller's committees/groups once, then
    answers from memory. Use it for list and tree endpoints; a single-object
    permission check can stay on ``_can_view``.
    """

    def __init__(self, user):
        self.user = user
        self.is_superuser = bool(user is not None and user.is_superuser)
        self._categories: dict[int, Category] = {}
        self._children: dict[int | None, list[Category]] = {}
        self._group_ids: dict[int, set[int]] = {}
        self._user_ids: dict[int, set[int]] = {}
        self._own_file_counts: dict[int, int] | None = None
        self._first_image: dict[int, StoredFile | None] | None = None
        self._memberships: set[int] = set()
        self._user_groups: set[int] = set()
        self._loaded = False

    def _load(self):
        if self._loaded:
            return
        self._loaded = True
        if self.user is not None:
            self._memberships = set(
                self.user.team_memberships.values_list('team_id', flat=True))
            self._user_groups = set(
                self.user.groups.values_list('pk', flat=True))

        categories = list(
            Category.objects.select_related('parent', 'cover_file')
            .prefetch_related('access_groups', 'access_users')
        )
        self._categories = {category.pk: category for category in categories}
        self._group_ids = {
            category.pk: {group.pk for group in category.access_groups.all()}
            for category in categories
        }
        self._user_ids = {
            category.pk: {member.pk for member in category.access_users.all()}
            for category in categories
        }
        for category in categories:
            self._children.setdefault(category.parent_id, []).append(category)

    def children_of(self, category):
        """Published subfolders, read from the one preloaded category list."""
        self._load()
        return [child for child in self._children.get(category.pk, [])
                if child.is_published]

    def _category_chain(self, category):
        """The folder and its ancestors, nearest first."""
        seen = set()
        node = category
        while node is not None and node.pk not in seen:
            seen.add(node.pk)
            yield node
            node = self._categories.get(node.parent_id)

    def _resolved_acl(self, category):
        """Mirror of ``_nearest_acl``, answered from memory."""
        team_id = None
        group_ids = None
        user_ids = None
        for node in self._category_chain(category):
            team_id = team_id or node.team_id
            if group_ids is None:
                group_ids = self._group_ids.get(node.pk) or None
            if user_ids is None:
                user_ids = self._user_ids.get(node.pk) or None
            if team_id is not None and group_ids and user_ids:
                break
        return team_id, group_ids, user_ids

    def can_view_category(self, category) -> bool:
        self._load()
        if self.is_superuser:
            return True
        if not category.is_published:
            return False
        if _is_archive_navigation(category):
            return True
        if category.is_archive and not category.archived_at and not (
                self.user.is_staff
                or self.user.has_perm('calendar_app.archive_meetings')):
            return False
        return self._acl_allows(*self._resolved_acl(category))

    def _acl_allows(self, team_id, group_ids, user_ids) -> bool:
        """The deny-by-default decision shared by folders and files."""
        if team_id is None and not group_ids and not user_ids:
            return False
        if user_ids and self.user.pk in user_ids:
            return True
        if team_id is not None and team_id not in self._memberships:
            return False
        if not user_ids and not group_ids:
            return True
        return bool(group_ids) and bool(group_ids & self._user_groups)

    def can_view_file(self, file_obj) -> bool:
        self._load()
        category = self._categories.get(file_obj.category_id)
        if not self.is_superuser:
            if not file_obj.is_published:
                return False
            # Mirrors StoredFile.can_view: its own rule, then the folder's.
            acl = self._resolved_acl(category) if category else (None, None, None)
            if not self._acl_allows(*acl):
                return False
        return category is None or self.can_view_category(category)

    def prefetch_file_counts(self):
        """Counts of published files per folder, in one query."""
        self._load()
        counts: dict[int, int] = {}
        for category_id in StoredFile.objects.filter(
                is_published=True, category__isnull=False,
        ).values_list('category_id', flat=True):
            counts[category_id] = counts.get(category_id, 0) + 1
        self._own_file_counts = counts

    def visible_file_count(self, category) -> int:
        """Files the caller may read in this folder and its open subtree."""
        self._load()
        if self._own_file_counts is None:
            self.prefetch_file_counts()
        if not self.can_view_category(category):
            return 0
        total = 0
        stack = [category]
        while stack:
            node = stack.pop()
            total += self._own_file_counts.get(node.pk, 0)
            stack.extend(
                child for child in self._children.get(node.pk, [])
                if child.is_published and self.can_view_category(child)
            )
        return total

    def _prefetch_first_images(self):
        """The earliest image in each folder, in one query."""
        self._load()
        firsts: dict[int, StoredFile] = {}
        # StoredFile orders by -created, so "first image" means the newest.
        for image in (StoredFile.objects
                      .filter(is_published=True,
                              mime_type__startswith='image/')
                      .order_by('-created')):
            firsts.setdefault(image.category_id, image)
        self._first_image = firsts

    def first_image(self, category):
        """Cover photo, else the first image: mirrors ``get_cover_url``."""
        if self._first_image is None:
            self._prefetch_first_images()
        # `cover_file` is inherited from the nearest ancestor that sets one.
        cover = next(
            (node.cover_file for node in self._category_chain(category)
             if node.cover_file is not None), None)
        if cover is not None and self.can_view_file(cover):
            return cover
        image = self._first_image.get(category.pk)
        if image is not None and self.can_view_file(image):
            return image
        return None


# ─── Category (recursive tree) ───────────────────────────────

class Category(models.Model):
    parent = models.ForeignKey(
        'self', null=True, blank=True,
        on_delete=models.CASCADE, related_name='children',
    )
    title = models.CharField(max_length=255)
    slug = models.SlugField(unique=True)            # Phoca "alias"
    description = models.TextField(blank=True)
    image = models.ImageField(upload_to='categories/', blank=True)

    # Multi-tenancy — the committee that owns this folder. Empty means the
    # folder inherits its parent's committee; a folder with no committee and
    # no access groups or users is closed to everyone but superusers.
    team = models.ForeignKey(
        'accounts.Team', null=True, blank=True, on_delete=models.CASCADE,
        related_name='categories',
    )

    # ACL
    access_groups = models.ManyToManyField(
        'auth.Group', blank=True, related_name='category_access',
    )
    access_users = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True,
        related_name='category_access',
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
        related_name='owned_categories',
    )
    is_published = models.BooleanField(default=True)
    ordering = models.PositiveIntegerField(default=0,
                                           help_text='Used by the frontend tree sort.')
    is_shareable = models.BooleanField(
        default=True,
        help_text='Allow share links for files in this category. '
                  'Disable for confidential folders.',
    )
    is_gallery = models.BooleanField(
        default=False,
        help_text='Render this folder as a photo album: thumbnails and a '
                  'lightbox instead of file cards. Set explicitly — a folder '
                  'holding one non-image should not silently stop being an '
                  'album.',
    )
    # ─── Meeting archive (sealed per-meeting folders) ──────────
    # An archive folder is an ordinary Category: preview, download logging,
    # ACL and search all keep working. The flags below only control the
    # lifecycle — created hidden with the meeting, sealed when it ends.
    is_archive = models.BooleanField(
        default=False,
        help_text='Sealed meeting archive: ordinary members open it only '
                  'once sealed. Staff and archive holders open it any time.',
    )
    archived_at = models.DateTimeField(
        null=True, blank=True,
        help_text='When the meeting ended and this folder was sealed.',
    )
    retain_until = models.DateField(
        null=True, blank=True,
        help_text='Keep files until this date (12-month retention). Review, '
                  'never auto-delete.',
    )
    cover_file = models.ForeignKey(
        'StoredFile', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='covered_categories',
        help_text='Photo shown on the resource tile. Empty falls back to the '
                  'first image in the folder.',
    )

    class Meta:
        verbose_name = 'Resource category'
        verbose_name_plural = 'Resource categories'
        ordering = ['ordering', 'title']

    def __str__(self):
        return self.title

    @property
    def is_root(self):
        return self.parent is None

    def can_view(self, user):
        return _can_view(self, user)

    def children_for(self, user):
        return [c for c in self.children.filter(is_published=True)
                if c.can_view(user)]

    def ancestors(self):
        """Every enclosing folder, outermost first.

        Ordered so a breadcrumb reads left to right from the root down to
        this folder's parent — the order the reader scans them in.
        """
        chain = []
        seen = {self.pk}
        current = self.parent
        while current is not None and current.pk not in seen:
            chain.append(current)
            seen.add(current.pk)
            current = current.parent
        return list(reversed(chain))

    def total_file_count(self):
        """Return the total number of files in this category and all its children."""
        count = self.files.filter(is_published=True).count()
        for child in self.children.all():
            count += child.total_file_count()  # Recursive call
        return count

    # ─── Meeting archive lifecycle ───────────────────────────

    @property
    def is_sealed(self):
        """A sealed folder keeps its files for the retention period."""
        return bool(self.is_archive and self.archived_at)

    @property
    def is_retention_expired(self):
        """True once the sealed folder's 12-month retention has run out.

        Expiry is a review trigger, never an automatic delete: an
        administrator decides when the archive is purged.
        """
        if not self.is_sealed or self.retain_until is None:
            return False
        return self.retain_until <= timezone.localdate()

    def seal(self, retain_months=12):
        """Seal the folder at meeting end and stamp the retention date."""
        from datetime import timedelta

        if self.is_sealed:
            return False
        self.is_archive = True
        self.archived_at = timezone.now()
        self.retain_until = (
            self.archived_at + timedelta(days=30 * retain_months)
        ).date()
        self.save(update_fields=['is_archive', 'archived_at',
                                 'retain_until'])
        return True


# ─── StoredFile (local or external) ─────────────────────────

class StoredFile(models.Model):
    class StorageKind(models.TextChoices):
        LOCAL = 'local', 'Local file'
        EXTERNAL = 'external', 'External (URL)'

    category = models.ForeignKey(
        Category, null=True, blank=True,
        on_delete=models.SET_NULL, related_name='files',
        help_text='Optional file category. Files without one belong to the '
                  'root Files area.',
    )
    title = models.CharField(max_length=255)
    slug = models.SlugField(unique=True)
    description = models.TextField(blank=True)
    caption = models.CharField(
        max_length=255, blank=True,
        help_text='Short line shown under the photo in a gallery. Left blank '
                  'for ordinary documents.',
    )

    # Multi-tenancy — the committee that owns this file. Empty means the
    # containing folder decides; an unfiled document with no access groups
    # or users is closed to everyone but superusers.
    team = models.ForeignKey(
        'accounts.Team', null=True, blank=True, on_delete=models.CASCADE,
        related_name='files',
    )

    storage = models.CharField(
        max_length=10, choices=StorageKind.choices,
        default=StorageKind.LOCAL,
    )
    local_file = models.FileField(upload_to='files/%Y/%m/', blank=True)
    external_url = models.URLField(blank=True,
                                   help_text='Full URL when storage == external.')

    filesize = models.BigIntegerField(default=0)
    mime_type = models.CharField(max_length=100, blank=True)

    # ACL — mirrors Category
    access_groups = models.ManyToManyField(
        'auth.Group', blank=True, related_name='file_access',
    )
    access_users = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True,
        related_name='file_access',
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
    )
    is_published = models.BooleanField(default=True)
    download_count = models.PositiveIntegerField(default=0)

    created = models.DateTimeField(default=timezone.now)
    modified = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title

    def can_view(self, user):
        """Files inherit their category's ACL when they have a category.

        Checked twice on purpose: the file may only *add* to the rule its
        folder chain imposes, never escape it. A document that happens to
        carry a different team than the folder holding it cannot be used to
        smuggle access into that folder.
        """
        if not _can_view(self, user):
            return False
        return self.category is None or _can_view(self.category, user)

    @classmethod
    def available_slug(cls, base, exclude_pk=None):
        """Return *base*, or the first free ``base-2``, ``base-3`` … variant.

        File names must be unique, so uploads of a duplicate name get a
        numeric suffix instead of failing.
        """
        limit = cls._meta.get_field('slug').max_length
        base = (base or 'file')[:limit]
        taken = cls.objects.exclude(pk=exclude_pk)
        candidate = base
        suffix = 1
        while taken.filter(slug=candidate).exists():
            suffix += 1
            tail = f'-{suffix}'
            candidate = f'{base[:limit - len(tail)]}{tail}'
        return candidate

    def can_download(self, user):
        """Alias kept for the API; same ACL gates download."""
        return self.can_view(user)

    class Meta:
        verbose_name = 'File'
        verbose_name_plural = 'Files'
        ordering = ['-created']
        permissions = [
            ('manage_content', 'Can upload, edit and remove resources'),
            ('view_platform_stats', 'Can view portal-wide statistics'),
            ('view_document_health', 'Can view the document health report'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(storage='external', external_url__gt='') |
                    models.Q(storage='local', local_file__gt='')
                ),
                name='file_has_payload',
            ),
        ]


# ─── Shared links (client sharing) ─────────────────────────

def _generate_share_token():
    return secrets.token_urlsafe(32)


class SharedLink(models.Model):
    """Time-limited, password-protected public link to a file."""
    token = models.CharField(max_length=64, unique=True, editable=False,
                             default=_generate_share_token)
    file = models.ForeignKey(
        StoredFile, on_delete=models.CASCADE, related_name='shared_links',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
        related_name='shared_links',
    )
    password_hash = models.CharField(max_length=128, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    is_revoked = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Shared file link'
        verbose_name_plural = 'Shared file links'
        ordering = ['-created_at']
        permissions = [
            ('share_files', 'Can create and manage share links'),
        ]

    def __str__(self):
        return f'Share of "{self.file}" ({self.token[:8]})'

    @property
    def is_expired(self):
        return self.expires_at is not None and self.expires_at <= timezone.now()

    @property
    def is_active(self):
        return not self.is_revoked and not self.is_expired

    def set_password(self, raw_password):
        self.password_hash = make_password(raw_password) if raw_password else ''

    def check_password(self, raw_password):
        if not self.password_hash:
            return True
        return check_password(raw_password or '', self.password_hash)


# ─── Comments (generic FK — files AND categories) ──────────

class Comment(models.Model):
    content_type = models.ForeignKey(
        'contenttypes.ContentType', on_delete=models.CASCADE,
    )
    object_id = models.PositiveIntegerField()
    # content_object via GenericForeignKey in the module below
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='document_comments',
    )
    text = models.TextField()
    is_approved = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Comment'
        verbose_name_plural = 'Comments'
        ordering = ['created']
        permissions = [
            ('comment', 'Can comment on resources'),
        ]

    def __str__(self):
        return f'Comment by {self.user} on {self.content_type}:{self.object_id}'


class Rating(models.Model):
    """One rating (1–5) per user per object (file or category)."""
    content_type = models.ForeignKey(
        'contenttypes.ContentType', on_delete=models.CASCADE,
    )
    object_id = models.PositiveIntegerField()
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='document_ratings',
    )
    value = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)],
    )

    class Meta:
        verbose_name = 'Rating'
        verbose_name_plural = 'Ratings'
        unique_together = ('content_type', 'object_id', 'user')
        ordering = ['-value']
        permissions = [
            ('rate', 'Can rate resources'),
        ]

    def __str__(self):
        return f'{self.value}★ by {self.user}'


# ─── Statistics logs ───────────────────────────────────────

class DownloadLog(models.Model):
    file = models.ForeignKey(
        StoredFile, on_delete=models.CASCADE, related_name='download_logs',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
        related_name='download_logs',
    )
    downloaded_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ['-downloaded_at']

    def __str__(self):
        return f'Download of "{self.file}" at {self.downloaded_at}'


class UploadLog(models.Model):
    class Action(models.TextChoices):
        CREATED = 'created'
        REPLACED = 'replaced'

    file = models.ForeignKey(
        StoredFile, on_delete=models.CASCADE, related_name='upload_logs',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
        related_name='upload_logs',
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)
    action = models.CharField(max_length=10, choices=Action.choices)

    class Meta:
        ordering = ['-uploaded_at']

    def __str__(self):
        return f'{self.action.title()} upload of "{self.file}" by {self.user}'


# Now attach GenericForeignKey fields (need the import)
from django.contrib.contenttypes.fields import GenericForeignKey  # noqa: E402
Comment.add_to_class(
    'content_object', GenericForeignKey('content_type', 'object_id')
)
Rating.add_to_class(
    'content_object', GenericForeignKey('content_type', 'object_id')
)
