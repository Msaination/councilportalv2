"""
API views for the Emalahleni Council Portal.

ACL is enforced server-side on every endpoint via the model-level
``can_view`` / ``can_download`` helpers.  The Next.js frontend must never
trust client-side permission checks.
"""

import mimetypes
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import UploadedFile
from django.db import models
from django.http import FileResponse, Http404, HttpResponseForbidden, JsonResponse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import mixins, serializers, viewsets, permissions, status
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework_simplejwt.tokens import RefreshToken

try:
    import magic  # python-magic; requires the native libmagic library
    HAS_LIBMAGIC = True
except ImportError:  # e.g. Windows without libmagic installed
    HAS_LIBMAGIC = False

from accounts.features import (
    feature_enabled, feature_map_for, user_can_use_capability,
)
from accounts.models import UserProfile, get_active_team
from accounts.permissions import (
    CanCommentOnFiles, CanManageContent, CanRateFiles, CanShareFiles,
    CanViewDocumentHealth, CanViewPlatformStats, PasswordChangeRequired,
)
from accounts.serializers import CAPABILITY_PERMISSIONS

User = get_user_model()

from . import health
from .models import (
    Category, StoredFile, SharedLink, Comment, Rating, DownloadLog, UploadLog,
    _in_sealed_archive, default_category_team,
)
from .serializers import (
    CategoryTreeSerializer, StoredFileSerializer, SharedLinkSerializer,
    preview_kind,
    CommentSerializer, RatingSerializer,
    DownloadLogSerializer, UploadLogSerializer,
)


def _client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


DEFAULT_SHARE_EXPIRY_HOURS = 24 * 7


def strip_extension(title, extension):
    """Drop a trailing ``.ext`` from *title* when it repeats *extension*.

    Titles are document names; the type is carried by an icon and a badge.
    Only the file's own extension is stripped, so ``Bylaw v1.2`` survives.
    """
    if not extension:
        return title
    suffix = f'.{extension}'
    if title.lower().endswith(suffix):
        return title[:-len(suffix)].strip() or title
    return title


# ─── Permissions ────────────────────────────────────────────


def _visible_categories(user):
    """All published categories the user is allowed to see."""
    cats = Category.objects.filter(is_published=True).prefetch_related(
        'access_groups', 'access_users',
    )
    return [c for c in cats if c.can_view(user)]


def _files_in_subtree(category):
    """Every file in *category* and its descendants, depth-first.

    Iterative so a pathological nesting depth cannot blow the stack, and
    the list is materialised before deletion so the caller still has the
    payload paths to remove from disk.
    """
    files = []
    stack = [category]
    seen = set()
    while stack:
        node = stack.pop()
        if node.pk in seen:
            continue
        seen.add(node.pk)
        files.extend(node.files.all())
        stack.extend(node.children.all())
    return files


# ─── Categories ─────────────────────────────────────────────

class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    """Root category tree (ACL-filtered)."""
    serializer_class = CategoryTreeSerializer
    permission_classes = [
        permissions.IsAuthenticated, PasswordChangeRequired,
    ]
    lookup_field = 'slug'

    def get_permissions(self):
        """Reads: any authenticated user. Create/remove: admin only."""
        if self.request.method in permissions.SAFE_METHODS:
            return super().get_permissions()
        return [
            permissions.IsAuthenticated(), CanManageContent(),
            PasswordChangeRequired(),
        ]

    def get_queryset(self):
        # The tree serializer resolves visibility through one ACLResolver per
        # request, so only the relations it walks are prefetched. Depth is
        # left to the resolver: `children` here would be one query per level.
        return Category.objects.filter(is_published=True).prefetch_related(
            'access_groups', 'access_users',
        )

    def list(self, request):
        """Root-level categories, ACL-filtered unless asked for otherwise.

        ?include_locked=1 returns every published root and lets `can_view`
        say which ones the caller may open. The dashboard needs that to show
        a committee it is *not* a member of as visibly locked rather than
        silently absent — a folder that vanishes looks like a bug, whereas a
        locked one explains itself.

        The default stays filtered: a list that is only ever rendered as
        clickable links should not contain links that 404.
        """
        user = request.user
        include_locked = request.query_params.get('include_locked') in (
            '1', 'true', 'yes',
        )
        qs = self.filter_queryset(self.get_queryset())
        roots = [c for c in qs if c.is_root]
        if not include_locked:
            roots = [c for c in roots if c.can_view(user)]
        page = self.paginate_queryset(roots)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self._cacheable(self.get_paginated_response(serializer.data))
        serializer = self.get_serializer(roots, many=True)
        return self._cacheable(Response(serializer.data))

    @staticmethod
    def _cacheable(response):
        """Let the browser reuse the tree briefly.

        The answer depends on who is asking (`can_view` and the counts), so
        it is `private`: shared proxies and Apache must not hand one user's
        tree to another. Thirty seconds is short enough that a newly granted
        folder appears on the next navigation, long enough that clicking
        around the dashboard does not re-walk the ACL every time.
        """
        response['Cache-Control'] = 'private, max-age=30'
        response['Vary'] = 'Authorization'
        return response

    def get_object(self):
        """Fetch and ACL-check before returning."""
        obj = super().get_object()
        if not obj.can_view(self.request.user):
            raise Http404()
        return obj

    def retrieve(self, request, slug=None):
        """Detail view: tree fields, breadcrumb trail, ACL-filtered files."""
        category = self.get_object()  # ACL-checked, 404 if not visible
        data = CategoryTreeSerializer(
            category, context=self.get_serializer_context(),
        ).data
        # The trail is sent by the server rather than reassembled from the
        # tree client-side: a folder can be reachable without its parent
        # being reachable (a name-specific allowlist outranks the committee),
        # so each step carries its own `can_view` and the UI can show a
        # locked step instead of linking somewhere that 404s.
        data['breadcrumbs'] = [
            {
                'id': node.id,
                'title': node.title,
                'slug': node.slug,
                'can_view': node.can_view(request.user),
            }
            for node in category.ancestors()
        ]
        visible = [f for f in category.files.filter(is_published=True)
                   if f.can_view(request.user)]
        data['files'] = StoredFileSerializer(
            visible, many=True, context={'request': request},
        ).data
        return Response(data)

    # ─── Create / remove (admin & staff) ─────────────────────

    def create(self, request):
        """Create a resource category (staff/admin only).

        Body: title (required), parent slug, description, is_published,
        and optionally ``is_archive`` to open a manual archive folder.
        """
        title = (request.data.get('title') or '').strip()
        if not title:
            return Response({'error': 'Title is required.'},
                            status=status.HTTP_400_BAD_REQUEST)

        slug = slugify(title)
        if not slug:
            return Response({'error': 'Title must contain letters or digits.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if Category.objects.filter(slug=slug).exists():
            return Response(
                {'error': f'A resource category with slug "{slug}" already exists.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        parent = None
        parent_slug = request.data.get('parent')
        if parent_slug:
            try:
                parent = Category.objects.get(slug=parent_slug)
            except Category.DoesNotExist:
                return Response({'error': 'Parent resource category not found.'},
                                status=status.HTTP_400_BAD_REQUEST)
            if not parent.can_view(request.user):
                raise Http404()

        category = Category.objects.create(
            title=title,
            slug=slug,
            description=(request.data.get('description') or '').strip(),
            parent=parent,
            owner=request.user,
            team=default_category_team(request.user, parent),
            is_published=bool(request.data.get('is_published', True)),
            # A manual archive folder opens unsealed: documents are filed
            # into it by hand, then it is sealed (retention starts) when the
            # administrator says so. Meeting archives are never created here.
            is_archive=bool(request.data.get('is_archive', False)),
        )
        serializer = CategoryTreeSerializer(category,
                                            context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def destroy(self, request, slug=None):
        """Remove a resource category (staff/admin only).

        Subcategories cascade. Files are detached rather than deleted —
        they move to the root Files area (``category = NULL``).

        Sealed meeting archives refuse: the retention record must survive.
        """
        category = self.get_object()  # ACL-checked, 404 if not visible
        if _in_sealed_archive(category):
            return Response(
                {'error': 'This meeting archive is sealed and cannot be deleted.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        category.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'], url_path='seal')
    def seal(self, request, slug=None):
        """Seal a manual archive folder and start its 12-month retention.

        Meeting archives seal themselves when the meeting ends; this is the
        explicit equivalent for a folder an administrator filled by hand.
        """
        category = self.get_object()  # ACL-checked, 404 if not visible
        if not category.is_archive:
            return Response(
                {'error': 'Only archive folders can be sealed.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if category.is_sealed:
            return Response(
                {'error': 'This archive is already sealed.',
                 'retain_until': category.retain_until},
                status=status.HTTP_400_BAD_REQUEST,
            )

        category.seal()
        serializer = CategoryTreeSerializer(category,
                                            context={'request': request})
        return Response(serializer.data)

    @action(detail=True, methods=['post'], url_path='purge')
    def purge(self, request, slug=None):
        """Delete an expired archive folder and everything inside it.

        Permission is enforced by the parent viewset's ``get_permissions``
        (staff/admin). Two guards protect the retention record: the folder
        must be sealed, and its retention date must have passed. Nothing is
        purged on a timer — an administrator makes this call explicitly.
        """
        category = self.get_object()  # ACL-checked, 404 if not visible
        if not category.is_archive:
            return Response(
                {'error': 'Only archive folders can be purged.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not category.is_sealed:
            return Response(
                {'error': 'This archive is not sealed yet.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not category.is_retention_expired:
            return Response(
                {
                    'error': 'Retention has not expired.',
                    'retain_until': category.retain_until,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Payloads first, so a database failure afterwards leaves rows
        # pointing at missing bytes (which the health report flags) rather
        # than orphaned files nobody can find again.
        doomed = _files_in_subtree(category)
        for file_obj in doomed:
            if file_obj.local_file:
                file_obj.local_file.delete(save=False)

        subfolder_count = category.children.count()
        # The StoredFile -> Category FK is SET_NULL, so deleting the folder
        # would leave the rows filing themselves under "root". Purge means
        # gone: delete the file records explicitly before the folder.
        StoredFile.objects.filter(pk__in=[f.pk for f in doomed]).delete()
        category.delete()
        return Response({
            'purged': True,
            'files_deleted': len(doomed),
            'subfolders_deleted': subfolder_count,
        })

    def partial_update(self, request, slug=None):
        """Set the gallery flag and cover photo (admin only).

        Deliberately narrow: title, slug and the ACL are edited in Django
        admin, where the consequences are visible. This exists so a cover can
        be chosen while looking at the photographs, which is where the
        decision is actually made.
        """
        category = self.get_object()  # ACL-checked, 404 if not visible
        fields = []

        if 'is_gallery' in request.data:
            category.is_gallery = bool(request.data['is_gallery'])
            fields.append('is_gallery')

        if 'cover_file' in request.data:
            raw = request.data['cover_file']
            if raw in (None, '', 'null'):
                category.cover_file = None
            else:
                try:
                    photo = StoredFile.objects.get(pk=int(raw))
                except (TypeError, ValueError, StoredFile.DoesNotExist):
                    return Response({'error': 'Photo not found.'},
                                    status=status.HTTP_400_BAD_REQUEST)
                # A cover is one of the folder's own photos: anything else
                # would put a thumbnail on a folder the caller cannot browse.
                if photo.category_id != category.pk:
                    return Response(
                        {'error': 'The cover must be a photo in this folder.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if not photo.can_view(request.user):
                    return Response({'error': 'Photo not found.'},
                                    status=status.HTTP_400_BAD_REQUEST)
                category.cover_file = photo
            fields.append('cover_file')

        if not fields:
            return Response(
                {'error': 'Nothing to update. Send is_gallery or cover_file.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        category.save(update_fields=fields)
        serializer = CategoryTreeSerializer(category,
                                            context={'request': request})
        return Response(serializer.data)

    @action(detail=True, methods=['get'], url_path='files')
    def files(self, request, slug=None):
        """Files directly in this category (ACL-filtered)."""
        category = self.get_object()
        user = request.user
        fs = category.files.filter(is_published=True)
        visible = [f for f in fs if f.can_view(user)]
        serializer = StoredFileSerializer(visible, many=True,
                                          context=self.get_serializer_context())
        return Response(serializer.data)


# ─── Files ──────────────────────────────────────────────────

class StoredFileViewSet(viewsets.ReadOnlyModelViewSet):
    """Read-only files endpoint with download tracking."""
    serializer_class = StoredFileSerializer
    permission_classes = [
        permissions.IsAuthenticated, PasswordChangeRequired,
    ]

    WRITE_ACTIONS = ('upload', 'replace', 'destroy', 'bulk_delete',
                     'move_to_archive')

    def get_permissions(self):
        """Reads: any authenticated user. Upload/replace/remove: admin only."""
        if getattr(self, 'action', None) in self.WRITE_ACTIONS:
            return [
                permissions.IsAuthenticated(), CanManageContent(),
                PasswordChangeRequired(),
            ]
        return super().get_permissions()

    def get_queryset(self):
        """Return all files — ACL filtering happens in get_object / list.

        ``?category=root`` (or ``uncategorised``) returns files that are not
        attached to any resource category. ``?q=`` searches titles and
        descriptions, including sealed archives the caller may open — past
        meeting packs stay searchable for the retention period.
        """
        qs = StoredFile.objects.select_related('category').all()
        cat_slug = self.request.query_params.get('category')
        if cat_slug in ('root', 'uncategorised', 'uncategorized'):
            qs = qs.filter(category__isnull=True)
        elif cat_slug:
            qs = qs.filter(category__slug=cat_slug)
        query = (self.request.query_params.get('q') or '').strip()
        if query:
            qs = qs.filter(
                models.Q(title__icontains=query) |
                models.Q(description__icontains=query) |
                models.Q(slug__icontains=query),
            )
        return qs

    def list(self, request):
        """Override to apply ACL filtering on every item."""
        user = request.user
        qs = self.filter_queryset(self.get_queryset())
        visible = [f for f in qs if f.can_view(user)]
        page = self.paginate_queryset(visible)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(visible, many=True)
        return Response(serializer.data)

    def get_object(self):
        """Fetch the file and enforce ACL before returning it."""
        obj = super().get_object()
        if not obj.can_view(self.request.user):
            raise Http404()
        return obj

    # ─── Remove (admin & staff) ──────────────────────────────

    def destroy(self, request, pk=None):
        """Delete a file, its media payload and cascading logs.

        Files inside a sealed meeting archive refuse: the retention record
        must survive until the retention date is reviewed.
        """
        file_obj = self.get_object()  # ACL-checked, 404 if not visible
        if _in_sealed_archive(file_obj):
            return Response(
                {'error': 'This file is in a sealed meeting archive and cannot be deleted.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        if file_obj.local_file:
            file_obj.local_file.delete(save=False)
        file_obj.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=['post'], url_path='move-to-archive')
    def move_to_archive(self, request):
        """File selected documents into an archive folder (staff/admin).

        Body: ``{"ids": [1, 2], "category": "meeting-archive-2026"}``.
        The destination must be an archive folder — sealing is what makes a
        folder 'live in the archive', so an ordinary folder is rejected and
        the caller must tick "Archive folder" when creating the target.
        Titles and slugs are untouched: moving never breaks an existing link.
        """
        raw_ids = request.data.get('ids')
        if not isinstance(raw_ids, list) or not raw_ids:
            return Response(
                {'error': 'Provide a non-empty list of file ids.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            ids = {int(value) for value in raw_ids}
        except (TypeError, ValueError):
            return Response(
                {'error': 'File ids must be integers.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        destination_slug = (request.data.get('category') or '').strip()
        destination = Category.objects.filter(
            slug=destination_slug, is_archive=True,
        ).first()
        if destination is None:
            return Response(
                {'error': 'Destination must be an archive folder.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if _in_sealed_archive(destination):
            return Response(
                {'error': 'That archive is sealed and accepts no new files.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        files = StoredFile.objects.filter(pk__in=ids)
        if files.count() != len(ids):
            return Response(
                {'error': 'One or more files were not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        if any(not f.can_view(request.user) for f in files):
            raise Http404()
        if any(_in_sealed_archive(f) for f in files):
            return Response(
                {'error': 'One or more files are sealed in another archive.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        moved = files.update(category=destination)
        return Response({'moved': moved, 'category': destination.slug})

    @action(detail=False, methods=['post'], url_path='bulk-delete')
    def bulk_delete(self, request):
        """Delete several files at once (admin & staff only).

        Body: ``{"ids": [1, 2, 3]}``. Every id must resolve to a file the
        caller can see — otherwise nothing is deleted.
        """
        raw_ids = request.data.get('ids')
        if not isinstance(raw_ids, list) or not raw_ids:
            return Response(
                {'error': 'Provide a non-empty list of file ids.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            ids = {int(value) for value in raw_ids}
        except (TypeError, ValueError):
            return Response(
                {'error': 'File ids must be integers.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        files = StoredFile.objects.filter(pk__in=ids)
        if files.count() != len(ids):
            return Response(
                {'error': 'One or more files were not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        if any(not f.can_view(request.user) for f in files):
            raise Http404()

        sealed = [f for f in files if _in_sealed_archive(f)]
        if sealed:
            return Response(
                {'error': 'One or more files are in a sealed meeting archive and cannot be deleted.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        for file_obj in files:
            if file_obj.local_file:
                file_obj.local_file.delete(save=False)
            file_obj.delete()
        return Response({'deleted': len(ids)})

    @action(detail=True, methods=['get'], url_path='download')
    def download(self, request, pk=None):
        """Serve or redirect — ACL + counter + log."""
        file_obj = self.get_object()
        user = request.user

        if not file_obj.can_download(user):
            return HttpResponseForbidden()

        DownloadLog.objects.create(
            file=file_obj,
            user=user if user.is_authenticated else None,
            ip_address=_client_ip(request),
        )
        file_obj.download_count += 1
        file_obj.save(update_fields=['download_count'])

        if file_obj.storage == StoredFile.StorageKind.EXTERNAL:
            return Response({'url': file_obj.external_url})

        if file_obj.local_file:
            response = FileResponse(
                file_obj.local_file.open('rb'),
                as_attachment=True,
                filename=file_obj.local_file.name.split('/')[-1],
            )
            return response
        raise Http404()

    @action(detail=True, methods=['get'], url_path='inline')
    def inline(self, request, pk=None):
        """Serve a local image for inline display (posters on meeting pages).

        Read-only and side-effect free: it does not log a download or bump the
        counter, and it only serves images to callers who may already view the
        file — everything else 404s rather than falling back to a download.
        """
        file_obj = self.get_object()
        if not file_obj.can_view(request.user) or not file_obj.local_file:
            raise Http404()
        if preview_kind(file_obj.local_file.name) != 'image':
            raise Http404()
        response = FileResponse(file_obj.local_file.open('rb'))
        # Private: the browser may cache, shared proxies may not.
        response['Cache-Control'] = 'private, max-age=600'
        return response

    # ─── Sharing ──────────────────────────────────────────────

    @action(detail=True, methods=['post'], url_path='share',
            permission_classes=[permissions.IsAuthenticated, CanShareFiles,
                                PasswordChangeRequired])
    def share(self, request, pk=None):
        """Create a public share link with optional password + expiry."""
        file_obj = self.get_object()
        if file_obj.category is not None and not file_obj.category.is_shareable:
            return Response(
                {'error': 'Sharing is disabled for this category.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        expires_in_hours = request.data.get(
            'expires_in_hours', DEFAULT_SHARE_EXPIRY_HOURS,
        )

        expires_at = None
        if expires_in_hours not in (None, '', 0, '0'):
            try:
                hours = int(expires_in_hours)
            except (TypeError, ValueError):
                return Response(
                    {'error': 'expires_in_hours must be an integer.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if hours < 0:
                return Response(
                    {'error': 'expires_in_hours cannot be negative.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            expires_at = timezone.now() + timedelta(hours=hours)

        shared_link = SharedLink(
            file=file_obj,
            created_by=request.user,
            expires_at=expires_at,
        )
        shared_link.set_password(request.data.get('password') or '')
        shared_link.save()

        return Response(
            SharedLinkSerializer(
                shared_link, context=self.get_serializer_context(),
            ).data,
            status=status.HTTP_201_CREATED,
        )

    # ─── Upload / replace ─────────────────────────────────────

    MAX_FILE_SIZE = 500 * 1024 * 1024  # 500 MB
    ALLOWED_EXTENSIONS = {
        # Microsoft Word — including macro-enabled and template variants;
        # council documents are routinely saved as .dotx or .docm.
        'doc', 'docx', 'docm', 'dot', 'dotx', 'dotm',
        # Microsoft Excel — .xlsm is what the gazette spreadsheets arrive as.
        'xls', 'xlsx', 'xlsm', 'xlsb', 'xlt', 'xltx', 'xltm',
        # Microsoft PowerPoint
        'ppt', 'pptx', 'pptm', 'pot', 'potx', 'potm', 'pps', 'ppsx', 'ppsm',
        # XML (Office 2003 XML, exports, data files)
        'xml',
        'pdf', 'txt', 'csv', 'zip', 'rar', '7z',
        # media that the frontend can preview/play
        'png', 'jpg', 'jpeg', 'gif', 'webp',
        'mp3', 'wav', 'ogg', 'mp4', 'webm',
    }

    @action(detail=False, methods=['post'], url_path='upload')
    def upload(self, request):
        """Upload a new file, optionally into a file category (admin only).

        Accepts multipart form:
            file        — the uploaded file
            title       — display name
            slug        — URL slug
            category    — optional category slug; omit to file it at the root
            description — optional
        """
        return self._do_upload(request)

    @action(detail=True, methods=['post'], url_path='replace')
    def replace(self, request, pk=None):
        """Replace an existing file's payload (admin only).

        Writes a new UploadLog entry; does NOT change metadata.
        """
        self.get_object()
        return self._do_replace(request)

    def _validate_file(self, uploaded: UploadedFile):
        errors = []
        if uploaded.size > self.MAX_FILE_SIZE:
            errors.append(f'File too large (max {self.MAX_FILE_SIZE // (1024*1024)} MB).')

        ext = uploaded.name.rsplit('.', 1)[-1].lower() if '.' in uploaded.name else ''
        if ext not in self.ALLOWED_EXTENSIONS:
            errors.append(
                f'Extension ".{ext}" not allowed. '
                f'Permitted: {", ".join(sorted(self.ALLOWED_EXTENSIONS))}'
            )
        return errors

    def _mime_and_size(self, uploaded: UploadedFile):
        if HAS_LIBMAGIC:
            mime = magic.from_buffer(uploaded.read(2048), mime=True)
        else:
            mime = mimetypes.guess_type(uploaded.name)[0] or ''
        uploaded.seek(0)
        return {
            'mime_type': mime,
            'filesize': uploaded.size,
        }

    @action(detail=False, methods=['get'], url_path='content-types')
    def content_types(self, request):
        """Return ContentType IDs for file and category models."""
        file_ct = ContentType.objects.get_for_model(StoredFile)
        cat_ct = ContentType.objects.get_for_model(Category)
        return Response({
            'storedfile': file_ct.id,
            'category': cat_ct.id,
        })

    def _do_upload(self, request):
        errors = []
        file_obj = request.data.get('file')
        if not file_obj:
            return Response({'error': 'No file provided.'},
                            status=status.HTTP_400_BAD_REQUEST)

        errors.extend(self._validate_file(file_obj))

        category_slug = (request.data.get('category') or '').strip()
        category = None
        if category_slug:
            try:
                category = Category.objects.get(slug=category_slug)
            except Category.DoesNotExist:
                errors.append('File category not found.')

        if errors:
            return Response({'errors': errors},
                            status=status.HTTP_400_BAD_REQUEST)

        if category is not None and _in_sealed_archive(category):
            return Response(
                {'error': 'This meeting archive is sealed and accepts no new files.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        # SlugField caps at 50 chars — SQLite ignored it, Postgres enforces it.
        slug_base = slugify(
            request.data.get('slug') or file_obj.name.rsplit('.', 1)[0],
        )
        slug_base = slug_base[:StoredFile._meta.get_field('slug').max_length]
        if not slug_base:
            errors.append('File name must contain letters or digits for a slug.')
            return Response({'errors': errors},
                            status=status.HTTP_400_BAD_REQUEST)

        # File names are unique — suffix duplicates instead of rejecting them.
        slug = StoredFile.available_slug(slug_base)

        # The title is the document's name, not its filename: the extension is
        # shown as an icon and badge instead, so it is stripped here. A title
        # the caller typed is kept, minus the extension if they repeated it.
        stem, dot, ext = file_obj.name.rpartition('.')
        extension = ext.lower() if dot else ''
        if not dot:
            stem = file_obj.name

        provided_title = (request.data.get('title') or '').strip()
        if provided_title:
            title = strip_extension(provided_title, extension)
        else:
            title = stem
            if slug != slug_base:
                number = slug[len(slug_base):].lstrip('-')
                title = f'{stem} ({number})'
        title = title[:255]

        meta = self._mime_and_size(file_obj)
        obj = StoredFile.objects.create(
            category=category,
            title=title,
            slug=slug,
            description=request.data.get('description', ''),
            storage=StoredFile.StorageKind.LOCAL,
            local_file=file_obj,
            mime_type=meta['mime_type'][:100],
            filesize=meta['filesize'],
            # No committee is inferred from the uploader: a document belongs
            # to the committee an administrator says it belongs to, and the
            # folder's own scoping applies until then.
            team=None,
            owner=request.user,
            is_published=True,
        )
        UploadLog.objects.create(
            file=obj, user=request.user,
            action=UploadLog.Action.CREATED,
        )
        return Response(StoredFileSerializer(obj, context={'request': request}).data,
                        status=status.HTTP_201_CREATED)

    def _do_replace(self, request):
        """Replace only the file payload — metadata stays unchanged."""
        file_obj = request.data.get('file')
        if not file_obj:
            return Response({'error': 'No file provided.'},
                            status=status.HTTP_400_BAD_REQUEST)

        errors = self._validate_file(file_obj)
        if errors:
            return Response({'errors': errors},
                            status=status.HTTP_400_BAD_REQUEST)

        self.get_object()  # ACL / 404
        obj = self.get_object()
        if _in_sealed_archive(obj):
            return Response(
                {'error': 'This file is in a sealed meeting archive and cannot be replaced.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        meta = self._mime_and_size(file_obj)
        obj.local_file = file_obj
        obj.mime_type = meta['mime_type']
        obj.filesize = meta['filesize']
        obj.save(update_fields=['local_file', 'mime_type', 'filesize'])

        UploadLog.objects.create(
            file=obj, user=request.user,
            action=UploadLog.Action.REPLACED,
        )
        return Response(StoredFileSerializer(obj, context={'request': request}).data)


# ─── Shared links (management) ──────────────────────────────

class SharedLinkViewSet(mixins.ListModelMixin,
                        mixins.RetrieveModelMixin,
                        mixins.DestroyModelMixin,
                        viewsets.GenericViewSet):
    """List/revoke share links owned by the current user (staff see all)."""
    serializer_class = SharedLinkSerializer
    permission_classes = [
        permissions.IsAuthenticated, CanShareFiles, PasswordChangeRequired,
    ]
    lookup_field = 'token'

    def get_queryset(self):
        qs = SharedLink.objects.select_related('file', 'created_by')
        if self.request.user.is_staff:
            return qs
        return qs.filter(created_by=self.request.user)

    def perform_destroy(self, instance):
        """Revoke instead of deleting so the audit trail survives."""
        instance.is_revoked = True
        instance.save(update_fields=['is_revoked'])


def _get_active_share(token):
    # A switched-off sharing module kills existing public links immediately.
    if not feature_enabled('sharing'):
        raise Http404()
    try:
        shared_link = SharedLink.objects.select_related(
            'file', 'file__category',
        ).get(token=token)
    except SharedLink.DoesNotExist:
        raise Http404()
    if not shared_link.is_active:
        raise Http404()
    category = shared_link.file.category
    if category is not None and not category.is_shareable:
        raise Http404()
    return shared_link


def _share_password_matches(shared_link, request):
    if not shared_link.password_hash:
        return True
    supplied = (request.query_params.get('password') or
                request.headers.get('X-Share-Password') or '')
    return shared_link.check_password(supplied)


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def shared_link_detail(request, token):
    """Public metadata for a share link (password-gated when set)."""
    shared_link = _get_active_share(token)
    if not _share_password_matches(shared_link, request):
        return Response({'password_required': True},
                        status=status.HTTP_401_UNAUTHORIZED)
    return Response(SharedLinkSerializer(shared_link).data)


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def shared_link_download(request, token):
    """Public download; logs the hit and serves inline for previews."""
    shared_link = _get_active_share(token)
    if not _share_password_matches(shared_link, request):
        return Response({'password_required': True},
                        status=status.HTTP_401_UNAUTHORIZED)

    file_obj = shared_link.file
    DownloadLog.objects.create(
        file=file_obj, user=None, ip_address=_client_ip(request),
    )
    file_obj.download_count += 1
    file_obj.save(update_fields=['download_count'])

    if file_obj.storage == StoredFile.StorageKind.EXTERNAL:
        return Response({'url': file_obj.external_url})

    if not file_obj.local_file:
        raise Http404()

    inline = request.query_params.get('inline') in ('1', 'true', 'yes')
    return FileResponse(
        file_obj.local_file.open('rb'),
        as_attachment=not inline,
        filename=file_obj.local_file.name.split('/')[-1],
    )


# ─── Comments ───────────────────────────────────────────────

class CommentViewSet(viewsets.ModelViewSet):
    """Create / list / moderate comments for any commentable object.

    The target object (file or category) must exist and be viewable by
    the requesting user — otherwise the comment is rejected.
    """
    serializer_class = CommentSerializer
    permission_classes = [
        permissions.IsAuthenticated, CanCommentOnFiles, PasswordChangeRequired,
    ]

    def get_queryset(self):
        return Comment.objects.filter(is_approved=True).select_related('user')

    def _target_object(self):
        """Resolve the content_type + object_id to validate visibility."""
        ct_id = self.request.data.get('content_type') or \
            self.request.query_params.get('content_type')
        obj_id = self.request.data.get('object_id') or \
            self.request.query_params.get('object_id')
        if not ct_id or not obj_id:
            return None, None
        try:
            ct = ContentType.objects.get(pk=ct_id)
        except ContentType.DoesNotExist:
            return None, None
        model = ct.model_class()
        if model is None:
            return None, None
        try:
            return ct, model.objects.get(pk=obj_id)
        except model.DoesNotExist:
            return None, None

    def perform_create(self, serializer):
        """Only allow comments on objects the user can view."""
        ct, obj = self._target_object()
        if obj is None:
            raise serializers.ValidationError(
                'Target object does not exist or is not accessible.')
        # Check ACL — use can_view if available, otherwise require is_published
        if hasattr(obj, 'can_view'):
            if not obj.can_view(self.request.user):
                raise serializers.ValidationError('You cannot view this object.')
        elif not getattr(obj, 'is_published', False) and not self.request.user.is_staff:
            raise serializers.ValidationError('Object is not published.')

        serializer.save(
            user=self.request.user,
            is_approved=self.request.user.is_staff,  # auto-approve staff
        )


# ─── Ratings ────────────────────────────────────────────────

class RatingViewSet(viewsets.ModelViewSet):
    """Upsert ratings (1–5 stars) for files or categories.

    Users can only rate objects they can view.  The unique_together
    constraint on (content_type, object_id, user) enforces one rating
    per user per object; ``create`` handles the upsert.
    """
    serializer_class = RatingSerializer
    permission_classes = [
        permissions.IsAuthenticated, CanRateFiles, PasswordChangeRequired,
    ]

    def get_queryset(self):
        return Rating.objects.filter(user=self.request.user)


# ─── Statistics (admin only) ────────────────────────────────

class AdminStatsViewSet(viewsets.ReadOnlyModelViewSet):
    """Download / upload logs and summary totals — staff or granted analysts."""
    permission_classes = [CanViewPlatformStats, PasswordChangeRequired]

    def get_permissions(self):
        """`document-health` is also open to committee owners, who receive a
        report scoped to their own committees. The log endpoints stay
        platform-wide: they expose every user's activity across the portal.
        """
        if getattr(self, 'action', None) == 'document_health':
            return [
                permissions.IsAuthenticated(),
                CanViewDocumentHealth(),
                PasswordChangeRequired(),
            ]
        return super().get_permissions()

    @action(detail=False, methods=['get'], url_path='downloads')
    def downloads(self, request):
        qs = DownloadLog.objects.select_related('file', 'user').all()
        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(
                DownloadLogSerializer(page, many=True).data)
        return Response(DownloadLogSerializer(qs, many=True).data)

    @action(detail=False, methods=['get'], url_path='uploads')
    def uploads(self, request):
        qs = UploadLog.objects.select_related('file', 'user').all()
        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(
                UploadLogSerializer(page, many=True).data)
        return Response(UploadLogSerializer(qs, many=True).data)

    @action(detail=False, methods=['get'], url_path='summary')
    def summary(self, request):
        return Response({
            'total_downloads': DownloadLog.objects.count(),
            'total_uploads': UploadLog.objects.count(),
            'top_files': list(
                StoredFile.objects
                .order_by('-download_count')[:10]
                .values('id', 'title', 'download_count')
            ),
        })

    @action(detail=False, methods=['get'], url_path='user-activity')
    def user_activity(self, request):
        """Per-user history: last login, download and upload totals, and a
        merged timeline of recent activity.

        ``?user=<id>`` narrows everything to one user (full timeline, latest
        first); without it the response lists every user who has ever logged
        in or produced a log, plus a platform-wide recent timeline.
        """
        users = User.objects.select_related('profile').filter(is_active=True)

        user_param = request.query_params.get('user')
        if user_param:
            users = users.filter(pk=user_param)

        download_totals = dict(
            DownloadLog.objects.values_list('user').annotate(n=models.Count('id'))
            .values_list('user', 'n'))
        upload_totals = dict(
            UploadLog.objects.values_list('user').annotate(n=models.Count('id'))
            .values_list('user', 'n'))

        rows = []
        for user in users.order_by('username'):
            profile = getattr(user, 'profile', None)
            rows.append({
                'id': user.id,
                'username': user.username,
                'first_name': user.first_name,
                'last_name': user.last_name,
                'is_superuser': user.is_superuser,
                'representation': profile.representation if profile else '',
                'ward': profile.ward if profile else None,
                'date_joined': user.date_joined,
                'last_login': user.last_login,
                'download_count': download_totals.get(user.id, 0),
                'upload_count': upload_totals.get(user.id, 0),
            })

        limit = self._activity_limit(request)
        timeline = self._activity_timeline(users if user_param else None, limit)
        return Response({'users': rows, 'timeline': timeline})

    @staticmethod
    def _activity_limit(request):
        try:
            return min(max(int(request.query_params.get('limit', 100)), 1), 500)
        except (TypeError, ValueError):
            return 100

    @staticmethod
    def _activity_timeline(users, limit):
        """Merge download and upload logs into one newest-first feed."""
        download_qs = DownloadLog.objects.select_related('file')
        upload_qs = UploadLog.objects.select_related('file')
        if users is not None:
            download_qs = download_qs.filter(user__in=users)
            upload_qs = upload_qs.filter(user__in=users)

        events = [
            {
                'id': f'd-{log.id}',
                'type': 'download',
                'user_id': log.user_id,
                'username': log.user.username if log.user else 'Anonymous',
                'file': str(log.file),
                'at': log.downloaded_at,
            }
            for log in download_qs.order_by('-downloaded_at')[:limit]
        ]
        events += [
            {
                'id': f'u-{log.id}',
                'type': 'upload',
                'user_id': log.user_id,
                'username': log.user.username if log.user else 'Unknown',
                'file': str(log.file),
                'at': log.uploaded_at,
            }
            for log in upload_qs.order_by('-uploaded_at')[:limit]
        ]
        events.sort(key=lambda event: event['at'], reverse=True)
        return events[:limit]

    @action(detail=False, methods=['get'], url_path='document-health')
    def document_health(self, request):
        """What is missing from Document Management, not how much exists.

        Document Management is the core of ECoP; complaints are an
        integration layered on top. This endpoint reads only documents,
        categories, and meetings — never the CMS.

        The report is scoped to the caller: staff see the whole portal,
        committee owners see only their committees.
        """
        return Response(health.document_health(request.user))


# ─── Session auth helpers ────────────────────────────────────

@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def impersonate_user(request, user_id):
    """Mint JWTs for another user — a support tool, not a privilege escalation.

    Only a superuser may do this, and the caller cannot target another
    superuser, so an admin session cannot be silently handed to someone else.
    The response carries the admin's own refresh token alongside the target's
    so the frontend can offer a one-click "return to admin" without asking
    for a password again.
    """
    if not request.user.is_superuser:
        return Response(
            {'detail': 'Only a superadmin can switch users.'},
            status=status.HTTP_403_FORBIDDEN,
        )

    target = get_user_model().objects.filter(pk=user_id, is_active=True).first()
    if target is None:
        return Response(
            {'detail': 'User not found.'}, status=status.HTTP_404_NOT_FOUND,
        )
    if target.is_superuser:
        return Response(
            {'detail': 'Admins cannot switch into another superadmin.'},
            status=status.HTTP_403_FORBIDDEN,
        )

    target_refresh = RefreshToken.for_user(target)
    admin_refresh = RefreshToken.for_user(request.user)
    return Response({
        'user': {'id': target.pk, 'username': target.username},
        'access': str(target_refresh.access_token),
        'refresh': str(target_refresh),
        'admin_access': str(admin_refresh.access_token),
        'admin_refresh': str(admin_refresh),
    })


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def current_user(request):
    """Return the current authenticated user + their groups and workspace."""
    active_team = get_active_team(request.user)
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    capabilities = {
        name: user_can_use_capability(request.user, permission)
        for name, permission in CAPABILITY_PERMISSIONS.items()
    }
    # Membership is enough to see the committee you belong to; managing it is
    # a separate capability.
    capabilities['view_teams'] = (
        capabilities['view_teams'] or
        request.user.team_memberships.exists()
    )
    # Staff retain platform-wide analytics and meeting CRUD; the capabilities
    # let non-staff analysts/clarks do the same without entering Django admin.
    for staff_capability in (
        'view_platform_stats', 'view_meetings', 'manage_meetings',
    ):
        capabilities[staff_capability] = (
            capabilities[staff_capability] or request.user.is_staff
        )
    # Staff see the whole portal's Document Management health; committee
    # owners see their own slice. Mirrors CanViewDocumentHealth.
    capabilities['view_document_health'] = (
        capabilities['view_document_health'] or
        request.user.is_staff or
        request.user.team_memberships.filter(
            role__in=('owner', 'admin'),
        ).exists()
    )
    return Response({
        'id': request.user.id,
        'username': request.user.username,
        'first_name': request.user.first_name,
        'last_name': request.user.last_name,
        'email': request.user.email,
        'groups': [g.name for g in request.user.groups.all()],
        'is_staff': request.user.is_staff,
        'is_superuser': request.user.is_superuser,
        'avatar': (request.build_absolute_uri(profile.avatar.url)
                   if profile.avatar else ''),
        'capabilities': capabilities,
        'features': feature_map_for(request.user),
        # Lets the UI say plainly that this is not the live portal.
        'environment': {
            'name': settings.ENVIRONMENT,
            'is_production': settings.IS_PRODUCTION,
            'training_mode': settings.TRAINING_MODE,
        },
        'must_change_password': profile.must_change_password,
        'active_team': ({
            'id': active_team.id,
            'name': active_team.name,
            'slug': active_team.slug,
        } if active_team else None),
    })


@ensure_csrf_cookie
def csrf_cookie(request):
    """Set the CSRF cookie so the Next.js frontend can make POSTs."""
    return JsonResponse({'detail': 'CSRF cookie set.'})
