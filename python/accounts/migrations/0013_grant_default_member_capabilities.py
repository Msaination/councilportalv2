"""Backfill ordinary-member capabilities for existing users.

Before the feature registry, every authenticated user could comment, rate,
view the calendar, and use the complaints and service-request gateways. The
new capability gates would otherwise lock existing councillors out, so this
migration grants those capabilities once. Module switches remain independent:
turning a feature off still hides it for everyone, superusers included.
"""

from django.conf import settings
from django.db import migrations


DEFAULT_PERMISSIONS = (
    ('documents', 'comment', 'Can comment on resources'),
    ('documents', 'rate', 'Can rate resources'),
    ('calendar_app', 'view_meetings', 'Can view the meeting calendar'),
    ('complaints', 'view_complaints', 'Can view ward complaints'),
    ('complaints', 'escalate_complaints', 'Can escalate ward complaints'),
    (
        'service_requests', 'use_service_requests',
        'Can create and follow councillor service requests',
    ),
)


def grant_defaults(apps, schema_editor):
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Permission = apps.get_model('auth', 'Permission')
    User = apps.get_model(*settings.AUTH_USER_MODEL.split('.'))

    permissions = []
    for app_label, codename, name in DEFAULT_PERMISSIONS:
        # Resolve the model that owns the permission, creating the content
        # type and permission rows when post_migrate has not run yet.
        model = {
            ('documents', 'comment'): 'comment',
            ('documents', 'rate'): 'rating',
            ('calendar_app', 'view_meetings'): 'meeting',
            ('complaints', 'view_complaints'): 'complaintcapability',
            ('complaints', 'escalate_complaints'): 'complaintcapability',
            ('service_requests', 'use_service_requests'):
                'servicerequestcapability',
        }[(app_label, codename)]
        content_type, _ = ContentType.objects.get_or_create(
            app_label=app_label, model=model,
        )
        permission, _ = Permission.objects.get_or_create(
            content_type=content_type, codename=codename,
            defaults={'name': name},
        )
        permissions.append(permission)

    for user in User.objects.all().iterator():
        user.user_permissions.add(*permissions)


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('accounts', '0012_alter_team_options_alter_userprofile_options'),
        ('documents', '0016_alter_comment_options_alter_rating_options_and_more'),
        ('calendar_app', '0004_alter_meeting_options'),
        ('complaints', '0001_initial'),
        ('service_requests', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(grant_defaults, noop),
    ]
