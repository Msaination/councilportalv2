from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import User

from .models import Membership, Team, UserProfile

# User admin stays stock apart from the column order — surname reads before
# given name on the roster. The post_save signal in accounts.signals mirrors
# every user save (including the admin's "set password" view) to Authentik.
admin.site.unregister(User)


class ProfileInline(admin.StackedInline):
    """The roster fields, editable from the User page.

    Only the descriptive grouping and ward live here; the full profile
    (avatar, bio, gazette columns) stays on User profiles.
    """
    model = UserProfile
    can_delete = False
    verbose_name = 'Roster profile'
    verbose_name_plural = 'Roster profile'
    fk_name = 'user'
    max_num = 1
    fields = ('group_category', 'ward', 'active_ward', 'employee_number',
              'cell_number')


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    inlines = (ProfileInline,)
    list_display = ('username', 'last_name', 'first_name', 'email',
                    'group_category', 'ward', 'is_staff', 'is_active')
    list_filter = BaseUserAdmin.list_filter + ('profile__group_category',)
    # The roster fields live on the profile, so read them from the join
    # rather than one query per row.
    list_select_related = ('profile',)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('profile')

    @admin.display(description='Group', ordering='profile__group_category')
    def group_category(self, user):
        return user.profile.get_group_category_display() if hasattr(
            user, 'profile') else ''

    @admin.display(description='Ward', ordering='profile__ward')
    def ward(self, user):
        return user.profile.ward if hasattr(user, 'profile') else None


class MembershipInline(admin.TabularInline):
    """Assign committee members without leaving the committee page."""
    model = Membership
    extra = 1
    raw_id_fields = ('user',)
    fields = ('user', 'role')


@admin.register(Team)
class TeamAdmin(admin.ModelAdmin):
    verbose_name = 'Committee'
    list_display = ('name', 'parent', 'slug', 'created_by', 'member_count',
                    'is_active', 'created_at')
    list_filter = ('is_active', 'parent', 'created_at')
    search_fields = ('name', 'slug')
    list_select_related = ('parent',)
    autocomplete_fields = ('parent',)
    raw_id_fields = ('created_by',)
    prepopulated_fields = {'slug': ('name',)}
    inlines = (MembershipInline,)

    @admin.display(description='Members')
    def member_count(self, obj):
        return obj.memberships.count()

    def save_model(self, request, obj, form, change):
        """Make sure a new committee is never born without an owner.

        The API does this in TeamViewSet.perform_create; without the same
        step here, a committee added through the admin belonged to nobody
        and was invisible to every non-staff user.
        """
        super().save_model(request, obj, form, change)
        if change or obj.memberships.exists():
            return
        owner = obj.created_by or request.user
        obj.memberships.get_or_create(
            user=owner, defaults={'role': Membership.Role.OWNER},
        )


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    verbose_name = 'Committee membership'
    list_display = ('team', 'user', 'role', 'joined_at')
    list_filter = ('role', 'joined_at')
    search_fields = ('team__name', 'user__username')
    raw_id_fields = ('team', 'user')


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    verbose_name = 'User profile'
    list_display = ('user', 'group_category', 'representation', 'ward',
                    'employee_number', 'political_party', 'cell_number',
                    'must_change_password', 'active_team')
    # group_category first: refining the roster grouping is the most common
    # edit here, and ward/party are the next most useful slices.
    list_filter = ('group_category', 'representation', 'ward',
                   'political_party', 'must_change_password')
    list_editable = ('group_category',)
    search_fields = ('user__username', 'user__email', 'user__first_name',
                     'user__last_name', 'cell_number', 'employee_number',
                     'political_party', 'ward_code')
    list_select_related = ('user', 'active_team')
    raw_id_fields = ('user', 'active_team')
    fieldsets = (
        ('Committee', {
            'fields': ('user', 'active_team'),
        }),
        ('Identity', {
            'fields': ('employee_number', 'ward', 'active_ward',
                       'cell_number'),
        }),
        ('Roster grouping', {
            'fields': ('group_category',),
            'description': 'Administrative grouping (MMC, Manager, …). '
                           'Descriptive only — it grants no access.',
        }),
        ('Councillor (gazette)', {
            'fields': ('representation', 'political_party', 'pr_seat',
                       'ward_code'),
            'description': 'Sourced from the MP312 gazette. These describe '
                           'who the person is, not what they may access.',
        }),
        ('Profile', {
            'fields': ('bio', 'avatar', 'must_change_password'),
        }),
    )
