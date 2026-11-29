"""Scope each committee's folder to that committee.

The folders were seeded with no team, so every category was visible to every
authenticated user — a councillor could open ETHICS or MAYORAL records just
by typing the URL. `_can_view` and `Category.team` existed all along; nothing
had been assigned.

LIBRARY and its "Councillor's Pack" child are deliberately left unscoped:
they are council-wide reference material, not committee business, and locking
them would hide 17 documents from everyone.
"""

from django.db import migrations

# Category slug -> committee slug. Kept as an explicit table rather than a
# name-matching heuristic: this is an access-control decision and should be
# readable and reviewable.
FOLDER_TO_COMMITTEE = {
    'council': 'council',
    'ethics': 'ethics',
    'mayoral': 'mayoral',
    'mpac': 'mpac',
    'llf': 'llf',
    'risk-management-anti-fraud-anti-corruption':
        'risk-management-anti-fraud-anti-corruption',
    'audit-and-performance': 'audit-and-performance',
    'section-79': 'section-79',
    'section-80': 'section-80',
}


def scope_folders(apps, schema_editor):
    Category = apps.get_model('documents', 'Category')
    Team = apps.get_model('accounts', 'Team')

    for category_slug, team_slug in FOLDER_TO_COMMITTEE.items():
        team = Team.objects.filter(slug=team_slug).first()
        if team is None:
            # A fresh install may not have the committees yet; skipping keeps
            # the migration safe and re-runnable via the admin.
            continue
        Category.objects.filter(slug=category_slug).update(team=team)


def unscope_folders(apps, schema_editor):
    Category = apps.get_model('documents', 'Category')
    Category.objects.filter(
        slug__in=list(FOLDER_TO_COMMITTEE),
    ).update(team=None)


class Migration(migrations.Migration):

    dependencies = [
        ('documents', '0010_fix_category_title_typo'),
        ('accounts', '0010_userprofile_capacity'),
    ]

    operations = [
        migrations.RunPython(scope_folders, unscope_folders),
    ]
