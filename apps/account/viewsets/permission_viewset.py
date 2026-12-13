from django.contrib.auth.models import Permission
from django.db.models import Q
from rest_framework import viewsets
from rest_framework.permissions import IsAdminUser
from rest_framework import mixins
from apps.account.serializers.permission_serializer import PermissionSerializer
from apps.global_config.pagination import CustomPagination
from apps.global_config.permissions import ReadRights, STAFF


class PermissionViewSet(ReadRights, mixins.ListModelMixin, viewsets.GenericViewSet):
    read_perm = STAFF
    # The rights the role screen offers. Roles themselves are admin-only, so
    # rights on roles and permissions would do nothing and are left out.
    # Of certificates only Issue early: giving and cancelling them use the enrollment rights.
    queryset = Permission.objects.select_related('content_type').filter(Q(content_type__model__in=[
        'user',
        'course',
        'leadsource', 'campaign', 'leadstatus', 'leadpriority',
        'leadtag', 'learningmode', 'institution',
        'province', 'city', 'lead', 'leadcourseinterest',
        'enrollment', 'payment', 'leadcall', 'leadactivity',
        'followup', 'leaddocument', 'notification',
        'student', 'studentdocument', 'attendance',
        'coursebatch', 'batch', 'batchcost', 'batchclosing',
        'installment', 'paymentplan', 'adjustment', 'invoice',
        'voicenote', 'teamslicence', 'teamsaccount', 'emailtemplate', 'leadaction', 'sector',
        'mentor', 'visit', 'training', 'expense',
    ]) | Q(content_type__app_label='course', codename='issue_early') | Q(
        # Bucket list: anyone works their own tasks; these see or change everyone's.
        content_type__app_label='tasks', codename__in=['view_all_tasks', 'change_all_tasks'],
    )).exclude(
        content_type__app_label='auth',
    ).exclude(codename='move_branch')
    serializer_class = PermissionSerializer
    permission_classes = [IsAdminUser]
    pagination_class = CustomPagination
