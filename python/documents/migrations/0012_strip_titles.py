"""Strip file extensions from existing titles.

Titles are document names; the type is shown as an icon and a badge. Files
imported before that rule kept the extension in the title (``MP312.xlsm``),
so they are cleaned up here. Only a trailing extension that is itself a
known upload format is removed, and only when something remains — a file
literally named ``.pdf`` keeps its title rather than becoming blank.
"""

from django.db import migrations

# Mirrors StoredFileViewSet.ALLOWED_EXTENSIONS. Duplicated on purpose: a
# migration must not import live code, which may change under it.
KNOWN_EXTENSIONS = {
    'doc', 'docx', 'docm', 'dot', 'dotx', 'dotm',
    'xls', 'xlsx', 'xlsm', 'xlsb', 'xlt', 'xltx', 'xltm',
    'ppt', 'pptx', 'pptm', 'pot', 'potx', 'potm', 'pps', 'ppsx', 'ppsm',
    'xml', 'pdf', 'txt', 'csv', 'zip', 'rar', '7z',
    'png', 'jpg', 'jpeg', 'gif', 'webp',
    'mp3', 'wav', 'ogg', 'mp4', 'webm', 'svg', 'm4a', 'mov', 'avi',
}


def strip_extensions(apps, schema_editor):
    StoredFile = apps.get_model('documents', 'StoredFile')
    for file_obj in StoredFile.objects.all().only('id', 'title'):
        stem, dot, ext = file_obj.title.rpartition('.')
        if not dot or ext.lower() not in KNOWN_EXTENSIONS:
            continue
        cleaned = stem.strip()
        if not cleaned:
            continue
        file_obj.title = cleaned
        file_obj.save(update_fields=['title'])


def restore(apps, schema_editor):
    """Not reversible — the original titles are not recorded anywhere."""


class Migration(migrations.Migration):

    dependencies = [
        ('documents', '0011_scope_committee_folders'),
    ]

    operations = [
        migrations.RunPython(strip_extensions, restore),
    ]
