from django.contrib import admin

from .models import Meeting


@admin.register(Meeting)
class MeetingAdmin(admin.ModelAdmin):
    list_display = ('title', 'starts_at', 'ends_at', 'location', 'team',
                    'category', 'document_count', 'created_by')
    list_filter = ('team', 'starts_at')
    search_fields = ('title', 'description', 'location')
    # `files` is a many-to-many, so filter_horizontal gives the two-panel
    # picker that lets several documents be attached in one sitting.
    filter_horizontal = ('files', 'attendees', 'groups')
    raw_id_fields = ('created_by', 'category')
    date_hierarchy = 'starts_at'
    fieldsets = (
        (None, {
            'fields': ('title', 'description', 'location', 'starts_at',
                       'ends_at'),
        }),
        ('Scope', {
            'fields': ('team', 'category'),
        }),
        ('Documents', {
            'fields': ('files',),
        }),
        ('Attendance', {
            'fields': ('attendees', 'groups'),
        }),
        ('Record', {
            'fields': ('created_by',),
        }),
    )

    @admin.display(description='Documents')
    def document_count(self, obj):
        return obj.files.count()
