"""Mark the existing council-sitting folder as a gallery.

The folder holds 77 photographs and was only rendered as an album because
every file in it happened to be an image. Recording the intent means adding
one agenda PDF later will not silently turn it back into a wall of cards.
"""

from django.db import migrations

GALLERY_SLUGS = [
    '1st-council-sitting-26-november-2026',
]


def mark_galleries(apps, schema_editor):
    Category = apps.get_model('documents', 'Category')
    Category.objects.filter(slug__in=GALLERY_SLUGS).update(is_gallery=True)


def unmark_galleries(apps, schema_editor):
    """Leave the flag alone — an administrator may have set it by hand."""


class Migration(migrations.Migration):

    dependencies = [
        ('documents', '0014_gallery_fields'),
    ]

    operations = [
        migrations.RunPython(mark_galleries, unmark_galleries),
    ]
