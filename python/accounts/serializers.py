"""Serializers for committees, memberships, and the active workspace."""

import re

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

from .capabilities import (
    SUPERUSER_CAPABILITY_PROFILE_FIELDS, user_has_capability,
)
from .models import (
    Team, Membership, UserProfile, CELL_NUMBER_VALIDATOR,
    EMPLOYEE_NUMBER_VALIDATOR,
)
from .features import (
    WARD_REQUIRED_CAPABILITIES, capability_scope_allows,
    user_has_assigned_ward,
)

User = get_user_model()

CAPABILITY_PERMISSIONS = {
    'view_teams': 'accounts.view_teams',
    'manage_teams': 'accounts.manage_teams',
    'share_files': 'documents.share_files',
    'comment_on_files': 'documents.comment',
    'rate_files': 'documents.rate',
    'edit_employee_numbers': 'accounts.edit_employee_numbers',
    'manage_access': 'accounts.manage_access',
    'manage_content': 'documents.manage_content',
    'view_meetings': 'calendar_app.view_meetings',
    'manage_meetings': 'calendar_app.manage_meetings',
    'archive_meetings': 'calendar_app.archive_meetings',
    'view_platform_stats': 'documents.view_platform_stats',
    'view_document_health': 'documents.view_document_health',
    'view_complaints': 'complaints.view_complaints',
    'escalate_complaints': 'complaints.escalate_complaints',
    'use_service_requests': 'service_requests.use_service_requests',
}


class MembershipSerializer(serializers.ModelSerializer):
    """A committee member as shown on the members table.

    Councillors are identified by name, party, and ward rather than by
    username — usernames are login handles (britsajj), not identities.
    """
    user_id = serializers.IntegerField(source='user.id', read_only=True)
    username = serializers.CharField(source='user.username', read_only=True)
    last_name = serializers.CharField(source='user.last_name', read_only=True)
    initials = serializers.SerializerMethodField()
    display_name = serializers.SerializerMethodField()
    party = serializers.SerializerMethodField()
    party_abbreviation = serializers.SerializerMethodField()
    capacity = serializers.SerializerMethodField()
    ward = serializers.SerializerMethodField()
    ward_code = serializers.SerializerMethodField()
    cell_number = serializers.SerializerMethodField()

    class Meta:
        model = Membership
        fields = ('user_id', 'username', 'last_name', 'initials',
                  'display_name', 'party', 'party_abbreviation', 'capacity',
                  'ward', 'ward_code', 'cell_number', 'role', 'joined_at')

    def _profile(self, obj):
        return getattr(obj.user, 'profile', None)

    def get_initials(self, obj):
        """First letters of each given name: 'ANTHONIE JOHANNES JACOB' -> AJJ."""
        words = re.findall(r'[A-Za-z]+', obj.user.first_name or '')
        return ''.join(word[0].upper() for word in words)

    def get_display_name(self, obj):
        """'Brits, A.J.J.' — surname first, per the councillor roster."""
        surname = (obj.user.last_name or '').strip()
        initials = self.get_initials(obj)
        if surname and initials:
            return f'{surname}, {".".join(initials)}.'
        return surname or obj.user.username

    def get_party(self, obj):
        profile = self._profile(obj)
        return (profile.political_party if profile else '') or ''

    def get_party_abbreviation(self, obj):
        profile = self._profile(obj)
        return profile.party_abbreviation if profile else ''

    def get_capacity(self, obj):
        profile = self._profile(obj)
        return (profile.capacity if profile else '') or ''

    def get_ward(self, obj):
        profile = self._profile(obj)
        return profile.ward if profile else None

    def get_ward_code(self, obj):
        profile = self._profile(obj)
        return (profile.ward_code if profile else '') or ''

    def get_cell_number(self, obj):
        profile = self._profile(obj)
        return (profile.cell_number if profile else '') or ''


class TeamSerializer(serializers.ModelSerializer):
    """Committee representation exposed to the frontend."""
    role = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()
    member_count = serializers.SerializerMethodField()
    members = MembershipSerializer(source='memberships', many=True,
                                   read_only=True)
    parent_name = serializers.CharField(source='parent.name', read_only=True,
                                        default=None)
    children = serializers.SerializerMethodField()

    class Meta:
        model = Team
        fields = ('id', 'name', 'slug', 'created_at', 'parent', 'parent_name',
                  'children', 'role', 'can_manage', 'member_count', 'members')
        read_only_fields = ('slug', 'created_at')

    def get_role(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return None
        membership = obj.memberships.filter(user=user).first()
        return membership.role if membership else None

    def get_can_manage(self, obj):
        """Mirror TeamViewSet._can_manage so the client never re-derives it."""
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return False
        if user.is_staff:
            return True
        membership = obj.memberships.filter(user=user).first()
        return bool(membership and membership.can_manage)

    def get_member_count(self, obj):
        return obj.memberships.count()

    def get_children(self, obj):
        """Direct sub-committees, one level deep.

        Deliberately shallow: the reply nests, so a deep tree would multiply
        the committee list for every parent. Clients that need the whole tree
        follow `children` one level at a time.
        """
        kids = obj.children.all()
        return [{'id': child.id, 'name': child.name, 'slug': child.slug}
                for child in kids]

    def validate_parent(self, parent):
        """A committee cannot be nested inside its own descendant."""
        if parent is None or self.instance is None:
            return parent
        if parent.pk == self.instance.pk or parent.is_descendant_of(
                self.instance):
            raise serializers.ValidationError(
                'A committee cannot be nested inside itself.'
            )
        return parent


class UserAccessSerializer(serializers.ModelSerializer):
    """Superadmin/editor view of users, capabilities, and employee numbers."""
    capabilities = serializers.SerializerMethodField()
    employee_number = serializers.CharField(
        source='profile.employee_number', required=False, allow_blank=True,
        allow_null=True, validators=[EMPLOYEE_NUMBER_VALIDATOR],
    )
    cell_number = serializers.CharField(
        source='profile.cell_number', required=False, allow_blank=True,
        allow_null=True, validators=[CELL_NUMBER_VALIDATOR],
    )
    ward = serializers.IntegerField(
        source='profile.ward', required=False, allow_null=True,
        min_value=1, max_value=999,
    )
    must_change_password = serializers.BooleanField(
        source='profile.must_change_password', read_only=True,
    )
    view_teams = serializers.BooleanField(write_only=True, required=False)
    manage_teams = serializers.BooleanField(write_only=True, required=False)
    share_files = serializers.BooleanField(write_only=True, required=False)
    comment_on_files = serializers.BooleanField(
        write_only=True, required=False,
    )
    rate_files = serializers.BooleanField(write_only=True, required=False)
    edit_employee_numbers = serializers.BooleanField(
        write_only=True, required=False,
    )
    manage_access = serializers.BooleanField(write_only=True, required=False)
    manage_content = serializers.BooleanField(write_only=True, required=False)
    view_meetings = serializers.BooleanField(write_only=True, required=False)
    manage_meetings = serializers.BooleanField(
        write_only=True, required=False,
    )
    archive_meetings = serializers.BooleanField(
        write_only=True, required=False,
    )
    view_platform_stats = serializers.BooleanField(
        write_only=True, required=False,
    )
    view_document_health = serializers.BooleanField(
        write_only=True, required=False,
    )
    view_complaints = serializers.BooleanField(write_only=True, required=False)
    escalate_complaints = serializers.BooleanField(
        write_only=True, required=False,
    )
    use_service_requests = serializers.BooleanField(
        write_only=True, required=False,
    )

    class Meta:
        model = User
        fields = (
            'id', 'username', 'first_name', 'last_name',
            'email', 'employee_number', 'cell_number', 'ward',
            'must_change_password', 'is_superuser', 'capabilities',
            'view_teams', 'manage_teams', 'share_files',
            'comment_on_files', 'rate_files', 'edit_employee_numbers',
            'manage_access', 'manage_content', 'view_meetings',
            'manage_meetings', 'archive_meetings', 'view_platform_stats',
            'view_document_health', 'view_complaints',
            'escalate_complaints', 'use_service_requests',
        )
        read_only_fields = ('username', 'is_superuser')

    def get_capabilities(self, obj):
        return {
            name: (
                capability_scope_allows(obj, permission) and
                user_has_capability(obj, permission)
            )
            for name, permission in CAPABILITY_PERMISSIONS.items()
        }

    def validate_employee_number(self, value):
        if not value:
            return None
        qs = UserProfile.objects.filter(employee_number=value)
        if self.instance is not None:
            qs = qs.exclude(user=self.instance)
        if qs.exists():
            raise serializers.ValidationError(
                'This employee number is already in use.')
        return value

    def validate_cell_number(self, value):
        if not value:
            return None
        qs = UserProfile.objects.filter(cell_number=value)
        if self.instance is not None:
            qs = qs.exclude(user=self.instance)
        if qs.exists():
            raise serializers.ValidationError(
                'This cell number is already in use.')
        return value

    def validate_email(self, value):
        value = (value or '').strip()
        if not value:
            return value
        qs = User.objects.filter(email__iexact=value)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(
                'This email address is already registered.')
        return value

    def update(self, instance, validated_data):
        request = self.context['request']
        profile_data = validated_data.pop('profile', {})
        profile = instance.profile
        requested_ward = profile_data.get('ward', profile.ward)
        invalid_ward_grants = [
            name for name, permission in CAPABILITY_PERMISSIONS.items()
            if permission in WARD_REQUIRED_CAPABILITIES
            and validated_data.get(name) is True
            and requested_ward is None
        ]
        if invalid_ward_grants:
            raise serializers.ValidationError({
                name: 'Assign a ward before granting this capability.'
                for name in invalid_ward_grants
            })

        # Employee details are restricted to assigned editors; ward assignment
        # also belongs to access managers because it scopes ward-based access.
        employee_fields = ('employee_number', 'cell_number')
        if any(f in profile_data for f in employee_fields):
            can_edit = (request.user.is_superuser or
                        request.user.has_perm('accounts.edit_employee_numbers'))
            if not can_edit:
                denied = next(f for f in employee_fields if f in profile_data)
                raise serializers.ValidationError({
                    denied: 'You cannot edit employee numbers.',
                })
        if 'ward' in profile_data:
            can_edit_ward = (
                request.user.is_superuser or
                request.user.has_perm('accounts.manage_access') or
                request.user.has_perm('accounts.edit_employee_numbers')
            )
            if not can_edit_ward:
                raise serializers.ValidationError({
                    'ward': 'You cannot assign wards.',
                })

        identity_fields = (*employee_fields, 'ward')
        if any(f in profile_data for f in identity_fields):
            updated = []
            for field in identity_fields:
                if field not in profile_data:
                    continue
                value = profile_data[field]
                # Unique fields store absence as NULL, never ''.
                if field in ('employee_number', 'cell_number'):
                    value = (value or '').strip() or None
                setattr(profile, field, value)
                updated.append(field)
            if updated:
                profile.save(update_fields=updated)
            instance.profile = profile

        has_ward = user_has_assigned_ward(instance)
        for name, permission in CAPABILITY_PERMISSIONS.items():
            requires_ward = permission in WARD_REQUIRED_CAPABILITIES
            if name not in validated_data and (not requires_ward or has_ward):
                continue
            profile_field = SUPERUSER_CAPABILITY_PROFILE_FIELDS.get(permission)
            if instance.is_superuser and profile_field:
                profile = instance.profile
                allowed = validated_data.get(name, False)
                setattr(
                    profile, profile_field,
                    allowed and (not requires_ward or has_ward),
                )
                profile.save(update_fields=[profile_field])
                continue
            app_label, codename = permission.split('.')
            perm = Permission.objects.get(
                content_type__app_label=app_label, codename=codename,
            )
            if requires_ward and not has_ward:
                instance.user_permissions.remove(perm)
            elif validated_data.get(name):
                instance.user_permissions.add(perm)
            else:
                instance.user_permissions.remove(perm)
        return instance


class UserCreateSerializer(serializers.Serializer):
    """Superadmin creates a user.

    `email`, `cell_number` and `employee_number` are optional: the gazetted
    councillor roster carries none of them (PORTAL_PLAN.md §7). Each is unique
    when supplied — enforced here for a friendly error and in the database
    (partial unique index / unique column) as the real guarantee.
    """
    username = serializers.CharField(min_length=3, max_length=150)
    email = serializers.EmailField(required=False, allow_blank=True,
                                   default='')
    employee_number = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=7,
        validators=[EMPLOYEE_NUMBER_VALIDATOR],
    )
    cell_number = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=10,
        validators=[CELL_NUMBER_VALIDATOR],
    )
    first_name = serializers.CharField(
        required=False, allow_blank=True, max_length=150, default='',
    )
    last_name = serializers.CharField(
        required=False, allow_blank=True, max_length=150, default='',
    )

    def validate_username(self, value):
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError('This username is already taken.')
        return value

    def validate_email(self, value):
        value = (value or '').strip()
        if not value:
            return ''
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError(
                'This email address is already registered.')
        return value

    def validate_employee_number(self, value):
        if not value:
            return None
        if UserProfile.objects.filter(employee_number=value).exists():
            raise serializers.ValidationError(
                'This employee number is already in use.')
        return value

    def validate_cell_number(self, value):
        if not value:
            return None
        if UserProfile.objects.filter(cell_number=value).exists():
            raise serializers.ValidationError(
                'This cell number is already in use.')
        return value


class ProfileSerializer(serializers.ModelSerializer):
    """A user's own profile: identity fields plus bio, cell, and avatar."""

    cell_number = serializers.CharField(
        source='profile.cell_number', required=False, allow_blank=True,
        validators=[CELL_NUMBER_VALIDATOR],
    )
    bio = serializers.CharField(
        source='profile.bio', required=False, allow_blank=True,
        max_length=500,
    )
    avatar = serializers.ImageField(
        source='profile.avatar', required=False, allow_null=True,
    )
    employee_number = serializers.CharField(
        source='profile.employee_number', read_only=True,
    )
    ward = serializers.IntegerField(source='profile.ward', read_only=True)
    email = serializers.EmailField()

    class Meta:
        model = User
        fields = ('id', 'username', 'email', 'employee_number', 'ward',
                  'cell_number', 'bio', 'avatar')
        extra_kwargs = {
            'username': {'min_length': 3, 'max_length': 150},
        }

    def to_representation(self, instance):
        """Return '' rather than null for a blank cell number.

        The column is stored as NULL so blanks don't collide with the unique
        constraint, but `null` in JSON reaches the client as
        `value={null}` on a controlled input, which React rejects.
        """
        data = super().to_representation(instance)
        if data.get('cell_number') is None:
            data['cell_number'] = ''
        return data

    def validate_username(self, value):
        if User.objects.filter(username__iexact=value).exclude(
                pk=self.instance.pk).exists():
            raise serializers.ValidationError('This username is already taken.')
        return value

    def validate_email(self, value):
        value = (value or '').strip()
        if not value:
            return value
        if User.objects.filter(email__iexact=value).exclude(
                pk=self.instance.pk).exists():
            raise serializers.ValidationError(
                'This email address is already registered.')
        return value

    def validate_cell_number(self, value):
        value = (value or '').strip()
        if not value:
            return value
        if UserProfile.objects.filter(cell_number=value).exclude(
                user=self.instance).exists():
            raise serializers.ValidationError(
                'This cell number is already in use.')
        return value

    def validate_avatar(self, value):
        if value and value.size > 2 * 1024 * 1024:
            raise serializers.ValidationError('Avatar must be 2 MB or smaller.')
        return value

    def update(self, instance, validated_data):
        profile_data = validated_data.pop('profile', {})
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        profile = instance.profile
        old_avatar = profile.avatar if 'avatar' in profile_data else None
        for attr, value in profile_data.items():
            setattr(profile, attr, value)
        profile.save()

        if old_avatar and old_avatar.name != profile.avatar.name:
            old_avatar.delete(save=False)
        return instance


class ChangePasswordSerializer(serializers.Serializer):
    """Self-service password change — requires the current password."""
    current_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_current_password(self, value):
        if not self.context['request'].user.check_password(value):
            raise serializers.ValidationError('Current password is incorrect.')
        return value

    def validate_new_password(self, value):
        validate_password(value, self.context['request'].user)
        return value

    def validate(self, attrs):
        if attrs['current_password'] == attrs['new_password']:
            raise serializers.ValidationError({
                'new_password': 'Choose a password different from the current one.',
            })
        return attrs
