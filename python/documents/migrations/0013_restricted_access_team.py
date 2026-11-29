"""Create the RESTRICTED ACCESS committee.

New folders with no obvious owner are parked here, which makes "nobody may
read this yet" an explicit, visible decision rather than a blank field. The
committee deliberately has no members: only superusers can open it.
"""

from django.db import migrations

SLUG = 'restricted-access'
NAME = 'RESTRICTED ACCESS'


def create_committee(apps, schema_editor):
    Team = apps.get_model('accounts', 'Team')
    Team.objects.get_or_create(slug=SLUG, defaults={'name': NAME})


def remove_committee(apps, schema_editor):
    """Only remove it if nothing was parked there."""
    Team = apps.get_model('accounts', 'Team')
    Category = apps.get_model('documents', 'Category')
    team = Team.objects.filter(slug=SLUG).first()
    if team is None:
        return
    if Category.objects.filter(team_id=team.pk).exists():
        return
    team.delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0011_team_parent'),
        ('documents', '0012_strip_titles'),
    ]

    operations = [
        migrations.RunPython(create_committee, remove_committee),
    ]
