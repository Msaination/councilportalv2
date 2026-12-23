"""
Serializers for the Emalahleni Council Portal REST API.

Every serializer that returns file/category data exposes computed ACL and
social fields so the Next.js frontend never has to trust the client for
permissions:
    preview_kind   — what player/preview component to render
    can_download   — whether the requesting user may fetch the file
    rating_avg     — average star rating (1–5) or None
    rating_count   — how many ratings exist
    comment_count  — approved comments only
"""

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db.models import Avg
from rest_framework import serializers

from .models import (
    ACLResolver,
    Category, StoredFile, SharedLink, Comment, Rating, DownloadLog, UploadLog,
)

User = get_user_model()


# ─── File-type detection ─────────────────────────────────────

import os

PREVIEW_MAP = {
    'pdf': 'pdf',
    'png': 'image', 'jpg': 'image', 'jpeg': 'image',
    'gif': 'image', 'webp': 'image',
    'mp3': 'audio', 'wav': 'audio', 'ogg': 'audio',
    'mp4': 'video', 'webm': 'video',
}


def preview_kind(filename):
    """Return the preview category for a filename/extension."""
    ext = os.path.splitext(filename)[1].lower().lstrip('.')
    return PREVIEW_MAP.get(ext, 'download')


def _ct_for(obj):
    """Get ContentType for a model instance."""
    return ContentType.objects.get_for_model(obj)


# ─── Auth serializer ─────────────────────────────────────────

class UserSerializer(serializers.ModelSerializer):
    groups = serializers.StringRelatedField(many=True)

    class Meta:
        model = User
        fields = ('id', 'username', 'first_name', 'last_name',
                  'email', 'groups')


# ─── Category ───────────────────────────────────────────────

class CategoryTreeSerializer(serializers.ModelSerializer):
    """Lightweight category for recursive tree views."""
    children = serializers.SerializerMethodField()
    file_count = serializers.SerializerMethodField()
    total_file_count = serializers.SerializerMethodField()
    can_view = serializers.SerializerMethodField()
    cover_url = serializers.SerializerMethodField()
    cover_file_id = serializers.SerializerMethodField()
    retention_expired = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = ('id', 'title', 'slug', 'is_published', 'ordering',
                  'is_gallery', 'cover_url', 'cover_file_id',
                  'is_archive', 'archived_at', 'retain_until',
                  'retention_expired',
                  'children', 'file_count', 'total_file_count', 'can_view')

    def _user(self):
        request = self.context.get('request')
        return getattr(request, 'user', None) if request else None

    def _resolver(self):
        """One ACL answer-set per request, shared by every node."""
        cached = self.context.get('acl_resolver')
        if cached is not None:
            return cached
        request = self.context.get('request')
        user = self._user()
        if request is not None and user is not None:
            # Pin it to the request so a child serializer built with a copied
            # context still shares the same answer-set.
            cached = getattr(request, '_acl_resolver', None)
            if cached is None:
                cached = ACLResolver(user)
                request._acl_resolver = cached
        else:
            cached = ACLResolver(user)
            self.context['acl_resolver'] = cached
        return cached

    def get_can_view(self, obj):
        user = self._user()
        return self._resolver().can_view_category(obj) if user else False

    def get_retention_expired(self, obj):
        """Sealed and past its retention date: the UI offers a purge button."""
        return obj.is_retention_expired

    def get_cover_file_id(self, obj):
        """The chosen cover photo, so the UI can mark it as already set."""
        user = self._user()
        if not user or not self._resolver().can_view_category(obj):
            return None
        return obj.cover_file_id

    def get_cover_url(self, obj):
        """Image for the folder tile: the chosen photo, else the first one.

        Absolute URL, not a path: the frontend is served from a different
        origin than Django, so a bare `/media/...` resolves against the
        Next.js host and 404s — which is what an empty tile frame looks like.

        Only ever names a photo the caller may read, so a locked folder does
        not leak a thumbnail path.
        """
        user = self._user()
        if not user:
            return None
        resolver = self._resolver()
        if not resolver.can_view_category(obj):
            return None
        photo = resolver.first_image(obj)
        return self._image_url(photo) if photo is not None else None

    def _image_url(self, photo):
        """Absolute URL for a photo's bytes."""
        if photo.storage == photo.StorageKind.EXTERNAL or photo.external_url:
            return photo.external_url or None
        if not photo.local_file:
            return None
        request = self.context.get('request')
        return (request.build_absolute_uri(photo.local_file.url)
                if request else photo.local_file.url)

    def get_children(self, obj):
        """Published subfolders, each flagged with its own `can_view`.

        Subfolders the caller cannot open are listed rather than dropped, so
        the collection page can show them as locked the same way the
        dashboard shows locked committees. Their subtree is withheld: a
        caller who may not open a folder has no business enumerating what is
        inside it.
        """
        request = self.context.get('request')
        # Memoise on the request: a locked parent is asked for its subtree
        # twice (once discarded, once rendered) and every node is reached
        # again while a sibling's tree is serialised.
        cache = getattr(request, '_category_tree_cache', None)
        if cache is None:
            cache = {}
            if request is not None:
                request._category_tree_cache = cache
        if obj.pk in cache:
            return cache[obj.pk]

        user = self._user()
        resolver = self._resolver()
        kids = [] if (user and not resolver.can_view_category(obj)) else \
            resolver.children_of(obj)
        data = CategoryTreeSerializer(kids, many=True,
                                      context=self.context).data
        cache[obj.pk] = data
        return data

    def get_file_count(self, obj):
        user = self._user()
        if not user:
            return 0
        resolver = self._resolver()
        if not resolver.can_view_category(obj):
            return 0
        if resolver._own_file_counts is None:
            resolver.prefetch_file_counts()
        return resolver._own_file_counts.get(obj.pk, 0)

    def get_total_file_count(self, obj):
        """Volume the caller is actually allowed to read.

        `Category.total_file_count()` is a raw recursive count with no ACL,
        so returning it verbatim would tell a non-member how many documents
        sit behind a locked folder. Volume is still a disclosure even when
        the titles are not — including where a single subfolder is reserved
        for named people.
        """
        user = self._user()
        if not user:
            return 0
        return self._resolver().visible_file_count(obj)


# ─── File ───────────────────────────────────────────────────

class StoredFileSerializer(serializers.ModelSerializer):
    preview_kind = serializers.SerializerMethodField()
    extension = serializers.SerializerMethodField()
    can_download = serializers.SerializerMethodField()
    rating_avg = serializers.SerializerMethodField()
    rating_count = serializers.SerializerMethodField()
    comment_count = serializers.SerializerMethodField()
    category = serializers.SerializerMethodField()

    class Meta:
        model = StoredFile
        fields = (
            'id', 'title', 'slug', 'description', 'caption', 'storage',
            'local_file', 'external_url', 'filesize', 'mime_type',
            'is_published', 'download_count', 'created', 'modified',
            'preview_kind', 'extension', 'can_download', 'category',
            'rating_avg', 'rating_count', 'comment_count',
        )

    def _user(self):
        request = self.context.get('request')
        return getattr(request, 'user', None) if request else None

    def _filename(self, obj):
        return obj.external_url or (obj.local_file.name if obj.local_file else '')

    def get_preview_kind(self, obj):
        return preview_kind(self._filename(obj))

    def get_extension(self, obj):
        """Lower-case extension without the dot, or '' when there is none.

        Titles no longer carry the extension, so the type has to arrive as
        its own field for the UI to render an icon and a badge.
        """
        name = self._filename(obj)
        _, dot, ext = name.rpartition('.')
        return ext.lower() if dot else ''

    def get_category(self, obj):
        """The file's category, or None for a root (uncategorised) file."""
        if obj.category is None:
            return None
        return {
            'id': obj.category.id,
            'title': obj.category.title,
            'slug': obj.category.slug,
        }

    def get_can_download(self, obj):
        user = self._user()
        return obj.can_download(user) if user else False

    def get_rating_avg(self, obj):
        ct = _ct_for(obj)
        qs = Rating.objects.filter(content_type=ct, object_id=obj.id)
        if not qs.exists():
            return None
        return round(qs.aggregate(Avg('value'))['value__avg'], 1)

    def get_rating_count(self, obj):
        ct = _ct_for(obj)
        return Rating.objects.filter(content_type=ct, object_id=obj.id).count()

    def get_comment_count(self, obj):
        ct = _ct_for(obj)
        return Comment.objects.filter(
            content_type=ct, object_id=obj.id, is_approved=True,
        ).count()


# ─── Shared link ────────────────────────────────────────────

class SharedLinkSerializer(serializers.ModelSerializer):
    file = serializers.SerializerMethodField()
    created_by = UserSerializer(read_only=True)
    has_password = serializers.SerializerMethodField()
    is_active = serializers.BooleanField(read_only=True)

    class Meta:
        model = SharedLink
        fields = ('token', 'file', 'created_by', 'created_at', 'expires_at',
                  'has_password', 'is_active')

    def get_has_password(self, obj):
        return bool(obj.password_hash)

    def get_file(self, obj):
        file_obj = obj.file
        name = obj.file.external_url or (
            obj.file.local_file.name if obj.file.local_file else ''
        )
        return {
            'id': file_obj.id,
            'title': file_obj.title,
            'description': file_obj.description,
            'storage': file_obj.storage,
            'external_url': file_obj.external_url,
            'filesize': file_obj.filesize,
            'mime_type': file_obj.mime_type,
            'preview_kind': preview_kind(name),
        }


# ─── Comment ────────────────────────────────────────────────

class CommentSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)

    class Meta:
        model = Comment
        fields = ('id', 'content_type', 'object_id', 'user',
                  'text', 'is_approved', 'created')

    def create(self, validated):
        validated['user'] = self.context['request'].user
        return super().create(validated)


# ─── Rating ─────────────────────────────────────────────────

class RatingSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)

    class Meta:
        model = Rating
        fields = ('id', 'content_type', 'object_id', 'user', 'value')
        validators = []  # custom upsert below

    def create(self, validated):
        request = self.context['request']
        target_model = validated['content_type'].model_class()
        if target_model is None:
            raise serializers.ValidationError('Invalid target object.')
        try:
            target = target_model.objects.get(pk=validated['object_id'])
        except target_model.DoesNotExist:
            raise serializers.ValidationError('Target object does not exist.')
        if hasattr(target, 'can_view') and not target.can_view(request.user):
            raise serializers.ValidationError('You cannot rate this object.')

        validated['user'] = request.user
        obj, _ = Rating.objects.update_or_create(
            content_type=validated['content_type'],
            object_id=validated['object_id'],
            user=request.user,
            defaults={'value': validated['value']},
        )
        return obj


# ─── Logs ───────────────────────────────────────────────────

class DownloadLogSerializer(serializers.ModelSerializer):
    file = serializers.StringRelatedField()
    user = UserSerializer(read_only=True)

    class Meta:
        model = DownloadLog
        fields = ('id', 'file', 'user', 'ip_address', 'downloaded_at')


class UploadLogSerializer(serializers.ModelSerializer):
    file = serializers.StringRelatedField()
    user = UserSerializer(read_only=True)

    class Meta:
        model = UploadLog
        fields = ('id', 'file', 'user', 'action', 'uploaded_at')
