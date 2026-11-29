"""Replace Meeting.file (single FK) with Meeting.files (many).

A meeting routinely has an agenda *and* minutes *and* annexures, so one
attachment was the wrong shape. Existing attachments are carried over before
the old column is dropped, so no link is lost.
"""

from django.db import migrations, models


def copy_file_to_files(apps, schema_editor):
    Meeting = apps.get_model('calendar_app', 'Meeting')
    for meeting in Meeting.objects.exclude(file__isnull=True):
        meeting.files.add(meeting.file_id)


def copy_files_to_file(apps, schema_editor):
    """Reverse: keep the first attachment as the single file."""
    Meeting = apps.get_model('calendar_app', 'Meeting')
    for meeting in Meeting.objects.all():
        first = meeting.files.order_by('id').first()
        if first is not None:
            meeting.file_id = first.id
            meeting.save(update_fields=['file'])


class Migration(migrations.Migration):

    dependencies = [
        ('calendar_app', '0002_meeting_category_meeting_file'),
        ('documents', '0010_fix_category_title_typo'),
    ]

    operations = [
        # Add the new relation first so the copy below has a target.
        migrations.AddField(
            model_name='meeting',
            name='files',
            field=models.ManyToManyField(
                blank=True, related_name='meetings',
                to='documents.storedfile', verbose_name='Files',
                help_text='Documents this meeting links to — agenda, minutes, '
                          'annexures. Any number may be attached.',
            ),
        ),
        migrations.RunPython(copy_file_to_files, copy_files_to_file),
        migrations.RemoveField(
            model_name='meeting',
            name='file',
        ),
    ]
