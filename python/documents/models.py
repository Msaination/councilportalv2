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

def _ancestor_team_ids(node):
    """Team ids on *node* and its ancestors, nearest first.

    A folder inside a committee's folder belongs to that committee even when
    it carries no team of its own — otherwise ``SECTION 79 / Technical
    Services`` would be open to everyone while its parent was locked.
    """
    team_ids = []
    seen = set()
    current = node
    while current is not None and current.pk not in seen:
        seen.add(current.pk)
        if getattr(current, 'team_id', None) is not None:
            team_ids.append(current.team_id)
        current = getattr(current, 'parent', None)
    return team_ids


def _team_scope_ids(obj):
    """Every team that can grant access to *obj*.

    For a file this is its own team plus the whole chain of folders holding
    it, so moving a document into a committee folder restricts it too.
    """
    team_ids = set()
    if getattr(obj, 'team_id', None) is not None:
        team_ids.add(obj.team_id)
    category = getattr(obj, 'category', None)
    if category is not None:
        team_ids.update(_ancestor_team_ids(category))
    elif hasattr(obj, 'parent'):
        team_ids.update(_ancestor_team_ids(obj))
    return team_ids


def _can_view(obj, user):
    """Return True if *user* is allowed to view *obj* (Category or StoredFile)."""
    if user.is_superuser:
        return True
    if not getattr(obj, 'is_published', True):
        return False
    # Committee isolation, inherited down the folder tree: committee-scoped
    # objects are visible to members of that committee only.
    team_ids = _team_scope_ids(obj)
    if team_ids and not user.team_memberships.filter(
            team_id__in=team_ids).exists():
        return False
    if obj.access_users.filter(pk=user.pk).exists():
        return True
    # If groups are restricted, the user must belong to an allowed group
    if obj.access_groups.exists() and not obj.access_groups.filter(
        pk__in=user.groups.all()
    ).exists():
        return False
    return True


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

    # Multi-tenancy — blank means visible to every authenticated user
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

    def total_file_count(self):
        """Return the total number of files in this category and all its children."""
        count = self.files.filter(is_published=True).count()
        for child in self.children.all():
            count += child.total_file_count()  # Recursive call
        return count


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

    # Multi-tenancy — blank means visible to every authenticated user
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
        """Files inherit their category's ACL when they have a category."""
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
