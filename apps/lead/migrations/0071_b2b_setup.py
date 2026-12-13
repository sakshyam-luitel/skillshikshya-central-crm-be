from django.contrib.auth.management import create_permissions
from django.db import migrations
from django.db.models import Max

# A copy of apps/lead/b2b.py as it was, so this migration keeps working when that file changes.
SECTORS = [
    'College', '+2 College', 'Technical college', 'Tech company', 'Company', 'Corporate house',
    'Bank', 'Insurance', 'Microfinance', 'INGO / NGO', 'Government', 'Consultancy', 'Hotel',
    'Media', 'Internet provider', 'Salon & beauty',
]
STAGES = [
    ('New', '#64748b', False),
    ('Called', '#0ea5e9', False),
    ('Proposal sent', '#6366f1', False),
    ('Meeting', '#a855f7', False),
    ('MOU signed', '#f59e0b', False),
    ('Training running', '#1da077', False),
    ('Completed', '#15803d', True),
    ('Not interested', '#ef4444', True),
]
OUTCOMES = [
    'Call not received', 'Busy', 'Switched off', 'Number not registered', 'Call later',
    'Wants proposal', 'Meeting fixed', 'Not interested',
]


def give_rights(apps, schema_editor):
    """Each sector right goes to the roles holding the same lead source right."""
    lead_app = apps.get_app_config('lead')
    lead_app.models_module = True
    create_permissions(lead_app, apps=apps, verbosity=0)
    lead_app.models_module = None
    Group = apps.get_model('auth', 'Group')
    Permission = apps.get_model('auth', 'Permission')
    for action in ('add', 'change', 'delete', 'view'):
        right = Permission.objects.filter(content_type__app_label='lead', codename=f'{action}_sector').first()
        if right is None:
            continue
        for group in Group.objects.filter(
            permissions__content_type__app_label='lead', permissions__codename=f'{action}_leadsource',
        ).distinct():
            group.permissions.add(right)


def _missing(model, workspace, names):
    have = {n.casefold() for n in model._base_manager.filter(workspace=workspace).values_list('name', flat=True)}
    return [n for n in names if n.casefold() not in have]


def _next_position(model, workspace):
    last = model._base_manager.filter(workspace=workspace).aggregate(last=Max('position'))['last']
    return 0 if last is None else last + 1


def b2b_setup(apps, schema_editor):
    """The B2B workspace's sectors, stages and call outcomes, where missing."""
    Workspace = apps.get_model('workspace', 'Workspace')
    Sector = apps.get_model('lead', 'Sector')
    LeadStatus = apps.get_model('lead', 'LeadStatus')
    LeadAction = apps.get_model('lead', 'LeadAction')
    workspace = Workspace.objects.filter(slug='b2b').first()
    if workspace is None:
        return
    position = _next_position(Sector, workspace)
    for name in _missing(Sector, workspace, SECTORS):
        Sector._base_manager.create(workspace=workspace, name=name, position=position)
        position += 1
    missing = set(_missing(LeadStatus, workspace, [name for name, _, _ in STAGES]))
    for order, (name, color, final) in enumerate(STAGES, start=1):
        if name in missing:
            LeadStatus._base_manager.create(
                workspace=workspace, name=name, color=color, sort_order=order, is_final=final,
            )
    position = _next_position(LeadAction, workspace)
    for name in _missing(LeadAction, workspace, OUTCOMES):
        LeadAction._base_manager.create(
            workspace=workspace, name=name, kind='', show_on_leads=False, position=position,
        )
        position += 1


class Migration(migrations.Migration):

    dependencies = [
        ('lead', '0070_b2b_organizations'),
        ('workspace', '0002_everyone_opens_every_workspace'),
        ('auth', '0012_alter_user_first_name_max_length'),
    ]

    operations = [
        migrations.RunPython(give_rights, migrations.RunPython.noop),
        migrations.RunPython(b2b_setup, migrations.RunPython.noop),
    ]
