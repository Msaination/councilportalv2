from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0013_grant_default_member_capabilities'),
    ]

    operations = [
        migrations.AddField(
            model_name='userprofile',
            name='can_view_complaints',
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name='userprofile',
            name='can_escalate_complaints',
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name='userprofile',
            name='can_use_service_requests',
            field=models.BooleanField(default=True),
        ),
    ]
