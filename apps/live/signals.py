"""Which saved records are announced to open browsers (see apps.live.events).

Each model has a kind, which tells the browser which lists to fetch again, and
the path from a row to its lead, so a page showing that lead updates too.
"""
from django.apps import apps
from django.core.exceptions import ObjectDoesNotExist
from django.db.models.signals import post_delete, post_save

from celery.signals import task_postrun, task_prerun

from apps.live.events import flush_batch, note_change, notify_user, start_batch
from apps.workspace.context import current_workspace_id

# 'app.Model': (kind, path to the lead's id or None)
TRACKED = {
    'lead.Lead': ('lead', 'pk'),
    'lead.LeadChange': ('lead', 'lead_id'),
    'lead.LeadActivity': ('lead', 'lead_id'),
    'lead.LeadSheetRow': ('lead', 'lead_id'),
    'lead.LeadDocument': ('lead', 'lead_id'),
    'lead.LeadContact': ('lead', 'lead_id'),
    'lead.Visit': ('lead', 'lead_id'),
    'lead.VoiceNote': ('lead', 'lead_id'),
    'orbitchat.OrbitChatContact': ('lead', 'lead_id'),
    'lead.LeadCall': ('call', 'lead_id'),
    'callminutes.CallMinutesTransaction': ('call', None),
    'callminutes.CallBalance': ('call', None),
    'lead.FollowUp': ('followup', 'lead_id'),
    'lead.LeadCourseInterest': ('enquiry', 'lead_id'),
    'lead.EnquiryStageChange': ('enquiry', 'enquiry.lead_id'),
    'lead.Enrollment': ('money', 'lead_id'),
    'lead.Payment': ('money', 'enrollment.lead_id'),
    'lead.Adjustment': ('money', 'enrollment.lead_id'),
    'lead.EnrollmentHistory': ('money', 'enrollment.lead_id'),
    'lead.Placement': ('money', 'enrollment.lead_id'),
    'lead.PaymentPlan': ('money', 'enrollment.lead_id'),
    'lead.Installment': ('money', 'plan.enrollment.lead_id'),
    'invoices.Invoice': ('money', 'enrollment.lead_id'),
    'lead.Training': ('money', 'lead_id'),
    'lead.TrainingPayment': ('money', 'training.lead_id'),
    'lead.MentorCost': ('money', 'training.lead_id'),
    'lead.Expense': ('money', 'lead_id'),
    'lead.TeamsLicence': ('teams', 'enrollment.lead_id'),
    'lead.TeamsAccount': ('teams', None),
    'global_config.EmailLog': ('email', 'lead_id'),
    'student.Student': ('student', 'lead_id'),
    'student.StudentDocument': ('student', 'student.lead_id'),
    'student.Attendance': ('student', 'student.lead_id'),
    'student.BranchMove': ('student', 'student.lead_id'),
    'course.Course': ('course', None),
    'course.CourseCategory': ('course', None),
    'course.Batch': ('course', None),
    'course.CourseBatch': ('course', None),
    'course.BatchCost': ('course', None),
    'course.BatchClosing': ('course', None),
    'lead.LeadSource': ('config', None),
    'lead.Campaign': ('config', None),
    'lead.LeadStatus': ('config', None),
    'lead.LeadAction': ('config', None),
    'lead.LeadPriority': ('config', None),
    'lead.LeadTag': ('config', None),
    'lead.Sector': ('config', None),
    'lead.Mentor': ('config', None),
    'lead.LearningMode': ('config', None),
    'lead.Institution': ('config', None),
    'lead.PaymentAccount': ('config', None),
    'lead.EmailTemplate': ('config', None),
    'branch.Branch': ('config', None),
    'account.User': ('user', None),
}


def _follow(instance, path):
    value = instance
    for part in path.split('.'):
        try:
            value = getattr(value, part)
        except ObjectDoesNotExist:
            return None
        if value is None:
            return None
    return value


def _workspace_of(instance, lead_id):
    """The workspace to tell; None tells every workspace (rows shared by all)."""
    workspace_id = getattr(instance, 'workspace_id', None)
    if workspace_id:
        return workspace_id
    # An API request only touches rows of its own workspace.
    workspace_id = current_workspace_id()
    if workspace_id:
        return workspace_id
    if lead_id:
        from apps.lead.models import Lead

        return Lead._base_manager.filter(pk=lead_id).values_list('workspace_id', flat=True).first()
    if instance._meta.label in ('course.CourseBatch', 'course.BatchCost', 'course.BatchClosing'):
        course = _follow(instance, 'course' if hasattr(instance, 'course_id') else 'course_batch.course')
        return getattr(course, 'workspace_id', None)
    return None


def _announce(sender, instance, action):
    kind, path = TRACKED[sender._meta.label]
    lead_id = _follow(instance, path) if path else None
    note_change(
        kind, instance.pk, lead_id=lead_id, action=action,
        workspace_id=_workspace_of(instance, lead_id),
    )


def _saved(sender, instance, created, raw=False, **kwargs):
    if raw:
        return  # Loading fixtures.
    _announce(sender, instance, 'created' if created else 'updated')


def _deleted(sender, instance, **kwargs):
    _announce(sender, instance, 'deleted')


def _notification_saved(sender, instance, created, raw=False, **kwargs):
    if raw or not created:
        return
    notify_user(instance.recipient_id, instance.workspace_id, {
        't': 'notify',
        'id': instance.pk,
        'kind': instance.kind,
        'title': instance.title,
        'message': instance.message,
        'link': instance.link,
    })


for label in TRACKED:
    model = apps.get_model(label)
    post_save.connect(_saved, sender=model, dispatch_uid=f'live_saved_{label}')
    post_delete.connect(_deleted, sender=model, dispatch_uid=f'live_deleted_{label}')

post_save.connect(
    _notification_saved, sender=apps.get_model('lead.Notification'), dispatch_uid='live_notification',
)


# A Celery task announces its changes once, when it ends, like an API request.
_task_batches = {}


@task_prerun.connect(weak=False, dispatch_uid='live_task_started')
def _task_started(task_id=None, **kwargs):
    _task_batches[task_id] = start_batch()


@task_postrun.connect(weak=False, dispatch_uid='live_task_done')
def _task_done(task_id=None, **kwargs):
    token = _task_batches.pop(task_id, None)
    if token is not None:
        flush_batch(token)
