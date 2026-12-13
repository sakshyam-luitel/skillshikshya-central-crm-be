"""Leads that are students. They are on the Students page, not on the Leads page.

A lead is a student once it is converted (an enrollment was confirmed), or
when its student is on the Students page (apps.student.views.on_the_list):
one with an enrollment that is not cancelled, or one added by hand with none
yet. A student whose enrollments were all cancelled is a lead again.
"""
from django.db.models import Exists, OuterRef, Q

# ?with_students=true keeps them in the lead list (the lead pickers, search).
WITH_STUDENTS = 'with_students'


def _listed_students():
    """The lead's students that the Students page shows (OuterRef: the lead)."""
    from apps.lead.models import Enrollment
    from apps.student.models import Student

    mine = Enrollment._base_manager.filter(student=OuterRef('pk'))
    live = mine.exclude(status=Enrollment.Status.CANCELLED)
    return Student._base_manager.filter(lead=OuterRef('pk')).filter(Exists(live) | ~Exists(mine))


def student_q():
    """Leads that are students."""
    return Q(is_converted=True) | Q(Exists(_listed_students()))


def is_student(lead):
    """True when this lead is a student."""
    from apps.lead.models import Lead

    if lead.is_converted:
        return True
    return Lead._base_manager.filter(pk=lead.pk).filter(Exists(_listed_students())).exists()


def wants_students(request):
    """True when the request asks for students too (?with_students=true)."""
    return request.query_params.get(WITH_STUDENTS, '').lower() in ('true', '1')
