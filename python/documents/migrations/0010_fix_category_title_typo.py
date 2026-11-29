"""Fix a typo in a seeded category title.

`Environmental & Waste Wanagement` was imported under SECTION 79 with a
misspelt title. It is an empty leaf, so only the title is touched — the slug
is left alone because it is a stable identifier that may appear in URLs.
"""

from django.db import migrations

WRONG = 'Environmental & Waste Wanagement'
RIGHT = 'Environmental & Waste Management'


def fix_title(apps, schema_editor):
    Category = apps.get_model('documents', 'Category')
    Category.objects.filter(title=WRONG).update(title=RIGHT)


def restore_title(apps, schema_editor):
    Category = apps.get_model('documents', 'Category')
    Category.objects.filter(title=RIGHT).update(title=WRONG)


class Migration(migrations.Migration):

    dependencies = [
        ('documents', '0009_storedfile_slug_unique'),
    ]

    operations = [
        migrations.RunPython(fix_title, restore_title),
    ]
