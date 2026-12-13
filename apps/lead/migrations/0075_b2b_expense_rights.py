from django.contrib.auth.management import create_permissions
from django.db import migrations

# right -> the right a role must already hold to get it.
GRANTS = {
    # Expenses are money, like trainings: each right goes with the same training right.
    f'{action}_expense': f'{action}_training' for action in ('add', 'change', 'delete', 'view')
}


def give_rights(apps, schema_editor):
    lead_app = apps.get_app_config('lead')
    lead_app.models_module = True
    create_permissions(lead_app, apps=apps, verbosity=0)
    lead_app.models_module = None
    Group = apps.get_model('auth', 'Group')
    Permission = apps.get_model('auth', 'Permission')
    for codename, held in GRANTS.items():
        right = Permission.objects.filter(content_type__app_label='lead', codename=codename).first()
        if right is None:
            continue
        for group in Group.objects.filter(
            permissions__content_type__app_label='lead', permissions__codename=held,
        ).distinct():
            group.permissions.add(right)


class Migration(migrations.Migration):

    dependencies = [
        ('lead', '0074_b2b_expenses'),
        ('auth', '0012_alter_user_first_name_max_length'),
    ]

    operations = [
        migrations.RunPython(give_rights, migrations.RunPython.noop),
    ]
