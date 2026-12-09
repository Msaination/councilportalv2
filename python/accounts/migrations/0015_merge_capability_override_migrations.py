from django.db import migrations


OVERRIDE_FIELDS = {
    'can_view_complaints': 'complaints.view_complaints',
    'can_escalate_complaints': 'complaints.escalate_complaints',
    'can_use_service_requests': 'service_requests.use_service_requests',
}


def preserve_superuser_denials(apps, schema_editor):
    UserProfile = apps.get_model('accounts', 'UserProfile')
    for profile in UserProfile.objects.select_related('user').all():
        if not profile.user.is_superuser:
            continue
        overrides = dict(profile.capability_overrides or {})
        for field, capability in OVERRIDE_FIELDS.items():
            if not getattr(profile, field):
                overrides.setdefault(capability, False)
        if overrides != (profile.capability_overrides or {}):
            profile.capability_overrides = overrides
            profile.save(update_fields=['capability_overrides'])


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0014_capability_overrides'),
        ('accounts', '0014_superuser_ward_capability_controls'),
    ]

    operations = [
        migrations.RunPython(
            preserve_superuser_denials,
            migrations.RunPython.noop,
        ),
        migrations.RemoveField(
            model_name='userprofile',
            name='can_view_complaints',
        ),
        migrations.RemoveField(
            model_name='userprofile',
            name='can_escalate_complaints',
        ),
        migrations.RemoveField(
            model_name='userprofile',
            name='can_use_service_requests',
        ),
    ]
