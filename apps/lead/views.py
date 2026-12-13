from datetime import datetime, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, F, Max, OuterRef, Prefetch, Q, Subquery, Sum
from django.db.models.functions import Coalesce, Greatest
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone

from rest_framework import mixins, viewsets, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.filters import OrderingFilter
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import SAFE_METHODS, IsAuthenticated
from rest_framework.response import Response

from django_filters.rest_framework import DjangoFilterBackend

from apps.global_config.search import SearchFilter
from apps.lead import dead, services
from apps.lead.students import student_q, wants_students
from apps.lead.models import (
    LearningMode, Institution, Province, City, LeadSource, Campaign, LeadStatus, LeadPriority,
    LeadTag, Lead, LeadCourseInterest, Enrollment, Payment, EnrollmentHistory,
    Adjustment, ReminderLog, TeamsLicence,
    LeadCall, LeadActivity, LeadChange, FollowUp, LeadDocument, Notification, VoiceNote,
    PaymentAccount, EnquiryStageChange, EmailTemplate, LeadAction, LeadSheetRow, Sector, LeadContact,
    Expense, Training, Visit,
)
from apps.lead.serializers import (
    LeadImportSerializer,
    LearningModeSerializer, InstitutionSerializer,
    ProvinceSerializer, CitySerializer,
    LeadSourceSerializer, CampaignSerializer, LeadStatusSerializer,
    LeadPrioritySerializer, LeadTagSerializer, LeadSerializer, LeadActionSerializer,
    LeadCourseInterestSerializer, EnrollmentSerializer, PaymentSerializer, PaymentAccountSerializer,
    EnrollmentHistorySerializer, ReasonSerializer, AgentChangeSerializer, AdjustmentSerializer,
    ChangeAccountSerializer, MovePaymentsSerializer, MarkDeadSerializer, EnquiredAgainSerializer,
    SeatActionSerializer,
    StatusChangeSerializer,
    DueDatesSerializer, ReminderLogSerializer, GiveLicenceSerializer, TeamsLicenceSerializer,
    SendTeamsDetailsSerializer, AddTeamsAccountsSerializer, EditLicenceSerializer,
    EnquiryStageChangeSerializer, EnquiryStageSerializer, EnquiryLostSerializer,
    PhoneMatchSerializer,
    LeadCallSerializer, LeadActivitySerializer, FollowUpSerializer, CompleteFollowUpSerializer,
    LeadDocumentSerializer, NotificationSerializer, VoiceNoteSerializer, CallRecordingSerializer,
    LeadListSerializer, LeadMinSerializer,
    GlobalFollowUpSerializer, GlobalEnrollmentSerializer, GlobalPaymentSerializer,
    GlobalCallSerializer, check_assignee,
    EmailTemplateSerializer, EmailPreviewSerializer, SendEmailSerializer, BulkEmailSerializer,
    SentEmailSerializer, TransferSerializer, SectorSerializer, LeadContactSerializer,
)
from apps.lead.filters import (
    LearningModeFilter, InstitutionFilter,
    ProvinceFilter, CityFilter,
    LeadSourceFilter, CampaignFilter, LeadStatusFilter,
    LeadPriorityFilter, LeadTagFilter, LeadFilter,
    LeadCourseInterestFilter, EnrollmentFilter, PaymentFilter,
    LeadCallFilter, LeadActivityFilter, FollowUpFilter, LeadDocumentFilter,
    NotificationFilter,
    GlobalEnrollmentFilter, GlobalPaymentFilter, GlobalCallFilter, TeamsLicenceFilter,
)
from apps.global_config.pagination import CustomPagination
from apps.workspace.context import current_workspace_id
from apps.global_config.permissions import IsStaffOrHasPermission, OPEN, ReadRights, can, needs, needs_any
from apps.lead.followup_owner import check_owner, record, snapshot
from apps.lead.followup_time import reminder_for

# Left out of a lead row's last activity: calls have their own column, the rest are the system's.


class ConfigViewSet(ReadRights, viewsets.ModelViewSet):
    read_perm = OPEN
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]

    def get_permissions(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            permission_classes = [IsAuthenticated, IsStaffOrHasPermission]
        else:
            permission_classes = [IsAuthenticated]
        return [p() for p in permission_classes]


class LearningModeViewSet(ConfigViewSet):
    queryset = LearningMode.objects.all()
    serializer_class = LearningModeSerializer
    filterset_class = LearningModeFilter
    search_fields = ['name', 'code']
    ordering_fields = ['id', 'name', 'code', 'is_active']
    ordering = ['name']


class PaymentAccountViewSet(ConfigViewSet):
    """Where money is received. One with payments can be switched off, not deleted."""
    queryset = PaymentAccount.objects.all()
    serializer_class = PaymentAccountSerializer
    filterset_fields = ['is_active']
    search_fields = ['name']
    ordering_fields = ['id', 'name', 'is_active']
    ordering = ['name']

    def get_permissions(self):
        if self.action == 'move_and_delete':
            return [IsAuthenticated(), needs('lead.delete_paymentaccount')(), needs('lead.change_payment')()]
        return super().get_permissions()

    def perform_destroy(self, instance):
        spent = Expense._base_manager.filter(account=instance).exists()
        if instance.payments.exists() or instance.training_payments.exists() or spent:
            raise ValidationError({'detail': 'This account has payments. Move them to another account first.'})
        instance.delete()

    @action(detail=True, methods=['post'], url_path='move-and-delete')
    @transaction.atomic
    def move_and_delete(self, request, *args, **kwargs):
        """Move every payment to another account (each one logged), then delete this one."""
        body = MovePaymentsSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        moved = services.remove_payment_account(
            self.get_object(), move_to=body.validated_data['move_to'], user=request.user,
        )
        return Response({'moved': moved})


class InstitutionViewSet(ConfigViewSet):
    queryset = Institution.objects.all()
    serializer_class = InstitutionSerializer
    filterset_class = InstitutionFilter
    search_fields = ['name', 'code', 'phone']
    ordering_fields = ['id', 'name', 'is_active']
    ordering = ['name']


class ProvinceViewSet(ConfigViewSet):
    queryset = Province.objects.all()
    serializer_class = ProvinceSerializer
    filterset_class = ProvinceFilter
    search_fields = ['name', 'code']
    ordering_fields = ['id', 'name', 'code', 'is_active']
    ordering = ['name']


class CityViewSet(ConfigViewSet):
    queryset = City.objects.select_related('province')
    serializer_class = CitySerializer
    filterset_class = CityFilter
    search_fields = ['name']
    ordering_fields = ['id', 'name', 'is_active']
    ordering = ['name']


class LeadSourceViewSet(ConfigViewSet):
    queryset = LeadSource.objects.all()
    serializer_class = LeadSourceSerializer
    filterset_class = LeadSourceFilter
    search_fields = ['name']
    ordering_fields = ['id', 'name', 'is_active']
    ordering = ['name']

    def get_permissions(self):
        # Reassign moves leads, so it asks for the lead right, not the source one.
        if self.action == 'reassign':
            return [IsAuthenticated(), needs('lead.change_lead')()]
        return super().get_permissions()

    # Seeing which leads hold a source needs the lead read right, not the OPEN
    # one the pick list itself has.
    read_perms = {'leads': 'lead.view_lead'}

    @action(detail=True, methods=['get'])
    def leads(self, request, pk=None):
        """The leads holding this source — exactly the ones that block deleting it.

        Archived and recycled leads are in here too, because they keep the
        source and so keep the delete blocked.
        """
        source = self.get_object()
        rows = (
            Lead.objects.filter(source=source)
            .select_related('status', 'assigned_counselor')
            .order_by('-created_at')
        )
        page = self.paginate_queryset(rows)
        data = [
            {
                'id': lead.pk,
                'reference_number': lead.reference_number,
                'full_name': lead.full_name,
                'username': lead.username,
                'phone': lead.phone,
                'status_name': lead.status.name if lead.status else None,
                'status_color': lead.status.color if lead.status else None,
                'assigned_counselor_name': (
                    lead.assigned_counselor.name if lead.assigned_counselor else None
                ),
                'created_at': lead.created_at,
                'is_archived': lead.is_archived,
                'is_deleted': lead.is_deleted,
            }
            for lead in (page if page is not None else rows)
        ]
        if page is not None:
            return self.get_paginated_response(data)
        return Response({'count': len(data), 'results': data})

    def destroy(self, request, *args, **kwargs):
        source = self.get_object()
        if source.is_protected:
            return Response(
                {
                    'detail': 'This lead source is protected and cannot be deleted.',
                    'reason': 'protected',
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        in_use = Lead.objects.filter(source=source).count()
        if in_use:
            return Response(
                {
                    'detail': f"This source is used in leads ({in_use}) so it cannot be deleted. "
                              'Move those leads to another source first.',
                    'reason': 'in_use',
                    'lead_count': in_use,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=['post'])
    def reassign(self, request, pk=None):
        """Move this source's leads onto other sources, so the source can be deleted.

        Body:
            {"to": <source id or null>}            every lead on this source
            {"moves": [{"lead": 1, "to": 5}, ...]} one target per lead
        Both may be given: `moves` wins per lead, `to` takes the rest. A null
        target leaves the lead with no source.
        """
        source = self.get_object()
        mine = Lead.objects.filter(source=source)

        moves = request.data.get('moves') or []
        if not isinstance(moves, list):
            return Response(
                {'detail': '`moves` must be a list of {lead, to} objects.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        has_default = 'to' in request.data
        if not moves and not has_default:
            return Response(
                {'detail': 'Give a target source as `to`, or a list of `moves`.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Targets must be real sources of this workspace, and never this one.
        wanted, by_lead = set(), {}
        for move in moves:
            if not isinstance(move, dict) or 'lead' not in move:
                return Response(
                    {'detail': 'Each move needs a `lead` id and a `to` source id.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            by_lead[move['lead']] = move.get('to')
            if move.get('to') is not None:
                wanted.add(move['to'])
        default_to = request.data.get('to') if has_default else None
        if default_to is not None:
            wanted.add(default_to)

        if source.pk in wanted:
            return Response(
                {'detail': 'Leads cannot be moved to the source being deleted.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        found = set(LeadSource.objects.filter(pk__in=wanted).values_list('pk', flat=True))
        missing = wanted - found
        if missing:
            return Response(
                {'detail': f'Unknown lead source: {sorted(missing)[0]}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Only this source's leads move, whatever the body asks for.
        named = set(mine.filter(pk__in=by_lead).values_list('pk', flat=True))

        moved = 0
        with transaction.atomic():
            for lead_id in named:
                moved += mine.filter(pk=lead_id).update(
                    source_id=by_lead[lead_id], updated_at=timezone.now(),
                )
            if has_default:
                moved += mine.exclude(pk__in=named).update(
                    source_id=default_to, updated_at=timezone.now(),
                )

        remaining = Lead.objects.filter(source=source).count()
        return Response({'moved': moved, 'remaining': remaining})


class CampaignViewSet(ConfigViewSet):
    queryset = Campaign.objects.all()
    serializer_class = CampaignSerializer
    filterset_class = CampaignFilter
    search_fields = ['name']
    ordering_fields = ['id', 'name', 'start_date', 'end_date']
    ordering = ['name']


class LeadStatusViewSet(ConfigViewSet):
    queryset = LeadStatus.objects.all()
    serializer_class = LeadStatusSerializer
    filterset_class = LeadStatusFilter
    search_fields = ['name']
    ordering_fields = ['id', 'name', 'sort_order', 'is_final']
    ordering = ['sort_order', 'name']


class LeadPriorityViewSet(ConfigViewSet):
    queryset = LeadPriority.objects.all()
    serializer_class = LeadPrioritySerializer
    filterset_class = LeadPriorityFilter
    search_fields = ['name']
    ordering_fields = ['id', 'name', 'sort_order']
    ordering = ['sort_order', 'name']


class LeadActionViewSet(ConfigViewSet):
    """Settings › Actions: what a call or follow-up ended with. All of them, in order (no pages).

    Deleting one takes it off its leads; those it set aside go back to Responded.
    POST reorder {"ids": [...]} saves the order.
    """
    queryset = LeadAction.objects.all()
    serializer_class = LeadActionSerializer
    pagination_class = None
    filter_backends = []

    def get_queryset(self):
        return LeadAction.objects.annotate(
            leads_count=Count('leads', filter=Q(leads__is_deleted=False)),
        ).order_by('position', 'id')

    def get_permissions(self):
        if self.action == 'reorder':
            return [IsAuthenticated(), needs('lead.change_leadaction')()]
        return super().get_permissions()

    def perform_create(self, serializer):
        last = LeadAction.objects.aggregate(last=Max('position'))['last']
        serializer.save(position=(last + 1) if last is not None else 0)

    @transaction.atomic
    def perform_destroy(self, instance):
        from apps.lead import actions

        actions.remove(instance)

    @action(detail=False, methods=['post'])
    def reorder(self, request):
        ids = request.data.get('ids')
        if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
            raise ValidationError({'ids': 'Send the action ids in their new order.'})
        mine = dict(LeadAction.objects.filter(pk__in=ids).values_list('pk', 'position'))
        with transaction.atomic():
            for position, pk in enumerate(i for i in ids if i in mine):
                if mine[pk] != position:
                    LeadAction.objects.filter(pk=pk).update(position=position)
        return Response(LeadActionSerializer(self.get_queryset(), many=True).data)


class LeadTagViewSet(ConfigViewSet):
    queryset = LeadTag.objects.all()
    serializer_class = LeadTagSerializer
    filterset_class = LeadTagFilter
    search_fields = ['name']
    ordering_fields = ['id', 'name', 'is_active']
    ordering = ['name']


# Sort keys the lead list annotates (LeadViewSet.get_queryset): the last call,
# the last change other than a call, and the newer of the two. Leads with none go last.
ACTIVITY_SORTS = {'last_call_at', 'last_other_at', 'last_any_at'}


class EmailTemplateViewSet(ReadRights, viewsets.ModelViewSet):
    """Saved emails anyone who works leads can use and change.
    Most used first; ?search= finds a name or subject."""

    read_perm = 'lead.view_emailtemplate'
    read_perms = {'variables': OPEN}
    queryset = EmailTemplate.objects.select_related('created_by', 'updated_by')
    serializer_class = EmailTemplateSerializer
    pagination_class = None
    filter_backends = [SearchFilter]
    search_fields = ['name', 'subject']

    def get_permissions(self):
        if self.action == 'preview':
            return [IsAuthenticated(), needs_any(
                'lead.send_email', 'lead.add_emailtemplate', 'lead.change_emailtemplate',
            )()]
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return [IsAuthenticated(), IsStaffOrHasPermission()]
        return [IsAuthenticated()]

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user, updated_by=self.request.user)

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

    @action(detail=False, methods=['get'])
    def variables(self, request):
        """The {{variables}} an email can use, with an example of each."""
        from apps.lead.lead_mail import variables_list

        return Response(variables_list())

    @action(detail=False, methods=['post'])
    def preview(self, request):
        """The email as it would go out: filled for `lead`, else with example values.
        `missing` are variables used that this lead has no value for; `unknown` are
        not variables; `values` has every variable's value."""
        from apps.lead import lead_mail

        body = EmailPreviewSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        lead = lead_or_404(data['lead']) if data.get('lead') else None
        composed, values = lead_mail.preview(data['subject'], data['body'], lead=lead, me=request.user)
        return Response({
            'subject': composed.subject, 'html': composed.html,
            'missing': composed.missing, 'unknown': composed.unknown,
            'values': values, 'to': (lead.email or '') if lead else '',
        })


class SectorViewSet(ConfigViewSet):
    """Settings › Sectors (B2B): what kind of organization a lead is, in order.
    `lead_count` counts the organizations not in the recycle bin.

    A sector in use can be switched off but not deleted.
    """
    queryset = Sector.objects.all()
    serializer_class = SectorSerializer
    filterset_fields = ['is_active']
    search_fields = ['name']
    ordering_fields = ['position', 'name']
    ordering = ['position', 'name']

    def get_queryset(self):
        return Sector.objects.annotate(lead_count=Count('leads', filter=Q(leads__is_deleted=False)))

    def perform_create(self, serializer):
        if 'position' in serializer.validated_data:
            serializer.save()
            return
        last = Sector.objects.aggregate(last=Max('position'))['last']
        serializer.save(position=(last + 1) if last is not None else 0)

    def perform_destroy(self, instance):
        # Leads in the recycle bin hold it too.
        used = Lead._base_manager.filter(sector=instance).count()
        if used:
            what = '1 organization. Move it first.' if used == 1 else f'{used} organizations. Move them first.'
            raise ValidationError({'detail': f'This sector is used by {what}'})
        instance.delete()


class LeadOrdering(OrderingFilter):
    """The usual ?ordering=, with the activity sorts on the list only, nulls last."""

    def get_ordering(self, request, queryset, view):
        ordering = super().get_ordering(request, queryset, view)
        if ordering and view.action != 'list':
            ordering = [o for o in ordering if o.lstrip('-') not in ACTIVITY_SORTS] or self.get_default_ordering(view)
        return ordering

    def filter_queryset(self, request, queryset, view):
        ordering = self.get_ordering(request, queryset, view)
        if not ordering:
            return queryset
        terms = []
        for term in ordering:
            name = term.lstrip('-')
            if name not in ACTIVITY_SORTS:
                terms.append(term)
            elif term.startswith('-'):
                terms.append(F(name).desc(nulls_last=True))
            else:
                terms.append(F(name).asc(nulls_last=True))
        return queryset.order_by(*terms, '-id')


# The lists of leads. A student is left out of them (apps.lead.students).
LEAD_LISTS = ('list', 'stage_counts', 'export_csv', 'ledger', 'ledger_export')


class LeadViewSet(ReadRights, viewsets.ModelViewSet):
    read_perm = 'lead.view_lead'
    read_perms = {
        'recycle_bin': 'lead.delete_lead',
        'export_csv': 'lead.export_lead',
        'ledger_export': 'lead.export_lead',
    }
    queryset = Lead.objects.select_related(
        'source', 'campaign', 'priority', 'status',
        'assigned_counselor', 'primary_course', 'created_by', 'updated_by',
        'province', 'city', 'action', 'sector',
    ).prefetch_related('tags')
    pagination_class = CustomPagination
    filterset_class = LeadFilter
    filter_backends = [DjangoFilterBackend, SearchFilter, LeadOrdering]
    # B2B: an organization is found by its contact people too.
    search_fields = [
        'full_name', 'username', 'phone', 'secondary_phone', 'email', 'notes', 'reference_number',
        'contacts__name', 'contacts__phone', 'contacts__email',
    ]
    ordering_fields = [
        'id', 'reference_number', 'full_name', 'lead_score', 'expected_revenue',
        'created_at', 'updated_at', 'last_contact_at', 'next_followup_at', 'responded_at', 'dead_at', 'parked_at',
        'action_at', 'ledger_at', 'address', 'landmark', *ACTIVITY_SORTS,
    ]
    ordering = ['-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return LeadListSerializer
        if self.action in ['create', 'update', 'partial_update']:
            return LeadSerializer
        if self.action == 'export_csv':
            return LeadMinSerializer
        return LeadSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action == 'recycle_bin':
            return qs.filter(is_deleted=True).prefetch_related('contacts')
        if self.action == 'restore':
            # Restore has to find the deleted or archived lead it brings back.
            return qs
        qs = qs.filter(is_deleted=False)
        include_archived = self.request.query_params.get('include_archived', '').lower() in ('true', '1')
        # The New lead form finds archived leads by phone too, and brings them back.
        include_archived = include_archived or self.action == 'enquired_again'
        if not include_archived:
            qs = qs.filter(is_archived=False)
        # A lead that became a student is on the Students page only (apps.lead.students).
        if self.action in LEAD_LISTS and not wants_students(self.request):
            qs = qs.exclude(student_q())
        if self.action == 'list':
            from apps.global_config.models import EmailLog

            # The newest call and how many there are, for the list rows.
            calls = LeadCall.objects.filter(lead=OuterRef('pk'))
            newest = calls.order_by('-call_timestamp')
            # The newest change other than a call: an activity (a payment, an
            # enrollment...), a status or counselor change, or a follow-up added
            # or done. The serializer shows whichever is newest.
            other = LeadActivity.objects.filter(lead=OuterRef('pk')).exclude(
                activity_type=LeadActivity.ActivityType.CALL,
            ).order_by('-activity_at', '-id')
            # Editing the lead's or the student's details counts; the recycle bin doesn't.
            change = LeadChange.objects.filter(lead=OuterRef('pk')).exclude(
                field=LeadChange.Field.BIN,
            ).order_by('-created_at', '-id')
            followups = FollowUp.objects.filter(lead=OuterRef('pk'))
            added = followups.order_by('-created_at', '-id')
            done = followups.filter(
                status=FollowUp.Status.COMPLETED, completed_at__isnull=False,
            ).order_by('-completed_at', '-id')
            enquiries = LeadCourseInterest.objects.filter(lead=OuterRef('pk')).order_by('-created_at', '-id')
            stages = EnquiryStageChange.objects.filter(enquiry__lead=OuterRef('pk')).order_by('-created_at', '-id')
            visits = Visit.objects.filter(lead=OuterRef('pk'))
            trainings = Training.objects.filter(lead=OuterRef('pk')).exclude(status=Training.Status.CANCELLED)
            # B2B: the newest email written to the organization from the CRM.
            emailed = EmailLog.objects.filter(
                lead=OuterRef('pk'), kind=EmailLog.Kind.LEAD_EMAIL,
                status__in=[EmailLog.Status.QUEUED, EmailLog.Status.SENT],
            ).order_by('-created_at', '-id')
            qs = qs.prefetch_related('contacts').annotate(
                last_call_at=Subquery(newest.values('call_timestamp')[:1]),
                last_call_outcome=Subquery(newest.values('outcome')[:1]),
                other_activity_at=Subquery(other.values('activity_at')[:1]),
                other_activity_type=Subquery(other.values('activity_type')[:1]),
                last_change_at=Subquery(change.values('created_at')[:1]),
                last_change_field=Subquery(change.values('field')[:1]),
                last_change_to=Subquery(change.values('to_value')[:1]),
                followup_added_at=Subquery(added.values('created_at')[:1]),
                followup_done_at=Subquery(done.values('completed_at')[:1]),
                enquiry_added_at=Subquery(enquiries.values('created_at')[:1]),
                enquiry_stage_at=Subquery(stages.values('created_at')[:1]),
                last_emailed_at=Subquery(emailed.values('created_at')[:1]),
                calls_count=Coalesce(Subquery(
                    calls.order_by().values('lead').annotate(n=Count('id')).values('n')[:1]
                ), 0),
                # B2B: visits and trainings (cancelled ones left out).
                visits_count=Coalesce(Subquery(
                    visits.order_by().values('lead').annotate(n=Count('id')).values('n')[:1]
                ), 0),
                last_visit_at=Subquery(visits.order_by('-date', '-id').values('date')[:1]),
                trainings_count=Coalesce(Subquery(
                    trainings.order_by().values('lead').annotate(n=Count('id')).values('n')[:1]
                ), 0),
            ).annotate(
                # The newest of the changes above other than a call (the
                # Responded tab's "Other" sort). Greatest skips the blanks.
                last_other_at=Greatest(
                    F('other_activity_at'), F('last_change_at'), F('followup_added_at'),
                    F('followup_done_at'), F('enquiry_added_at'), F('enquiry_stage_at'),
                ),
            ).annotate(
                # The newest of anything, a call included (the "Last activity" sort).
                last_any_at=Greatest(F('last_call_at'), F('last_other_at')),
            )
        return qs

    def create(self, request, *args, **kwargs):
        """A new lead whose phone matches an existing lead is refused with the
        matches, unless allow_duplicate_phone is sent."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        allow = str(request.data.get('allow_duplicate_phone', '')).lower() in ('true', '1')
        if not allow:
            matches = self._phone_matches(
                serializer.validated_data.get('phone'),
                serializer.validated_data.get('secondary_phone'),
            )
            if matches:
                return Response({
                    'phone': ['A lead with this phone number already exists.'],
                    'phone_match': PhoneMatchSerializer(matches, many=True).data,
                }, status=status.HTTP_400_BAD_REQUEST)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    @staticmethod
    def _phone_matches(*phones, exclude=None):
        from apps.lead.phones import phone_matches

        leads = phone_matches(*phones, exclude=exclude).select_related(
            'assigned_counselor', 'status',
        ).prefetch_related('course_interests__course')
        return list(leads[:5])

    @action(detail=False, methods=['get'], url_path='name-match')
    def name_match(self, request):
        """Leads (B2B organizations) with a name like ?name=, at most 5, newest first:
        the same once Pvt, Ltd, The and the like are left out, or one inside the
        other (apps.lead.b2b). ?exclude= leaves out the lead being edited."""
        from apps.lead.b2b import name_matches

        exclude = request.query_params.get('exclude')
        leads = name_matches(
            request.query_params.get('name', ''),
            exclude=int(exclude) if exclude and exclude.isdigit() else None,
        ).select_related('assigned_counselor', 'status').prefetch_related('course_interests__course')
        return Response(PhoneMatchSerializer(leads, many=True).data)

    @action(detail=False, methods=['get'], url_path='stage-counts')
    def stage_counts(self, request):
        """How many leads are at each stage (status), with the list's filters:
        every active stage in order, zeros too, then status null (no stage)."""
        leads = self.filter_queryset(self.get_queryset()).prefetch_related(None).order_by()
        counts = dict(leads.values_list('status').annotate(n=Count('id')))
        rows = [
            {'status': pk, 'count': counts.get(pk, 0)}
            for pk in LeadStatus.objects.filter(is_active=True).order_by('sort_order', 'name').values_list('pk', flat=True)
        ]
        rows.append({'status': None, 'count': counts.get(None, 0)})
        return Response(rows)

    @action(detail=False, methods=['get'], url_path='phone-match')
    def phone_match(self, request):
        """Leads with this phone number. ?exclude= leaves out the lead being edited."""
        exclude = request.query_params.get('exclude')
        matches = self._phone_matches(
            request.query_params.get('phone', ''),
            exclude=int(exclude) if exclude and exclude.isdigit() else None,
        )
        return Response(PhoneMatchSerializer(matches, many=True).data)

    def perform_create(self, serializer):
        from apps.lead.enquiries import ensure_primary_enquiry

        from apps.lead.emails import enquiry_received

        lead = serializer.save(created_by=self.request.user)
        ensure_primary_enquiry(lead, user=self.request.user)
        enquiry_received(lead, user=self.request.user)

    def perform_update(self, serializer):
        from apps.lead.edit_history import LEAD_FIELDS, record_edits, snapshot
        from apps.lead.enquiries import ensure_primary_enquiry

        serializer.instance._changed_by = self.request.user
        before = snapshot(serializer.instance, LEAD_FIELDS)
        lead = serializer.save(updated_by=self.request.user)
        record_edits(lead, before, snapshot(lead, LEAD_FIELDS), fields=LEAD_FIELDS, user=self.request.user)
        ensure_primary_enquiry(lead, user=self.request.user)

    def perform_destroy(self, instance):
        from apps.lead.services import ActionRefused, has_money

        # Its fee page and money must stay reachable.
        if has_money(instance):
            raise ActionRefused(
                "This lead has a confirmed enrollment or payments, so it can't go to the recycle bin."
            )
        instance.is_deleted = True
        instance.deleted_at = timezone.now()
        instance.deleted_by = self.request.user
        instance.save(update_fields=['is_deleted', 'deleted_at', 'deleted_by'])
        LeadChange.objects.create(
            lead=instance, field=LeadChange.Field.BIN, to_value='Recycle bin', changed_by=self.request.user,
        )

    def get_permissions(self):
        if self.action in ['archive', 'restore', 'mark_dead', 'bring_back']:
            return [IsAuthenticated(), needs('lead.change_lead')()]
        if self.action == 'assign_me':
            return [IsAuthenticated(), needs('lead.assign_self')()]
        if self.action == 'transfer':
            return [IsAuthenticated(), needs('lead.transfer_lead')()]
        if self.action in ['send_email', 'bulk_email', 'send_syllabus']:
            return [IsAuthenticated(), needs('lead.send_email')()]
        if self.action in [
            'create', 'update', 'partial_update', 'destroy', 'import_preview', 'import_leads',
        ]:
            permission_classes = [IsAuthenticated, IsStaffOrHasPermission]
        else:
            permission_classes = [IsAuthenticated]
        return [p() for p in permission_classes]

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """Counts for the cards on the lead list, over every lead the user can see.

        Days and months are Nepal days and months. A follow-up is the lead's
        next pending one.
        """
        from apps.lead.filters import has_enrollment_in, nepal_today_bounds
        from apps.lead.ledger import ON_LEDGER

        # Leads still on Ledger (the old sheet) aren't counted until someone answers them.
        leads = self.get_queryset().exclude(ON_LEDGER)
        pending = leads.filter(has_enrollment_in(Enrollment.Status.PENDING))
        today, tomorrow = nepal_today_bounds()
        month = today.replace(day=1)
        last_month = (month - timedelta(days=1)).replace(day=1)
        week_ago = timezone.now() - timedelta(days=7)
        counts = leads.aggregate(
            new_this_week=Count('id', filter=Q(created_at__gte=week_ago)),
            new_last_week=Count('id', filter=Q(
                created_at__gte=week_ago - timedelta(days=7), created_at__lt=week_ago,
            )),
            followups_today=Count('id', filter=Q(next_followup_at__gte=today, next_followup_at__lt=tomorrow)),
            followups_overdue=Count('id', filter=Q(next_followup_at__lt=today, is_converted=False)),
            enrolled_this_month=Count('id', filter=Q(is_converted=True, converted_at__gte=month)),
            enrolled_last_month=Count('id', filter=Q(
                is_converted=True, converted_at__gte=last_month, converted_at__lt=month,
            )),
        )
        from apps.lead import business_day

        # "Today" for new leads is the working day: one after 6 PM is the next day's.
        return Response({
            'pending_enrollment': pending.count(), **counts,
            'by_origin': self._by_origin(leads, business_day.today_bounds()[0], week_ago, month),
        })

    @staticmethod
    def _by_origin(leads, today, week_ago, month):
        """Leads that arrived today, in 7 days and this month, and those still on New, per origin."""
        from apps.lead.origin import ORIGINS, origin_case

        counts = {origin: {'today': 0, 'week': 0, 'month': 0, 'new': 0} for origin in ORIGINS}
        rows = (
            leads.prefetch_related(None).order_by()
            .annotate(origin_code=origin_case())
            .values('origin_code')
            .annotate(
                today=Count('id', filter=Q(created_at__gte=today)),
                week=Count('id', filter=Q(created_at__gte=week_ago)),
                month=Count('id', filter=Q(created_at__gte=month)),
                new=Count('id', filter=Q(
                    responded_at__isnull=True, dead_at__isnull=True, parked_as='', is_converted=False,
                ) & ~student_q()),
            )
        )
        for row in rows:
            counts[row.pop('origin_code')] = row
        return counts

    @action(detail=False, methods=['get'])
    def ledger(self, request):
        """Leads on Ledger (apps/lead/ledger.py), with the list's filters and search,
        newest sheet date first, each with its newest sheet row."""
        from apps.lead.ledger import ON_LEDGER
        from apps.lead.serializers import LedgerLeadSerializer

        leads = self.filter_queryset(self.get_queryset()).filter(ON_LEDGER)
        if not request.query_params.get('ordering'):
            leads = leads.order_by('-ledger_at', '-id')
        leads = leads.prefetch_related(
            Prefetch('sheet_rows', queryset=LeadSheetRow.objects.order_by('-submitted_at', '-id')),
        )
        page = self.paginate_queryset(leads)
        return self.get_paginated_response(LedgerLeadSerializer(page, many=True).data)

    @action(detail=False, methods=['get'], url_path='ledger/export')
    def ledger_export(self, request):
        """The leads Ledger shows (same filters and search), as Excel. Needs the
        export right; each export is recorded (apps.lead.exports)."""
        from apps.lead.exports import record
        from apps.lead.ledger import ON_LEDGER, export_xlsx

        leads = self.filter_queryset(self.get_queryset()).filter(ON_LEDGER).order_by('-ledger_at', '-id')
        record(request, rows=leads.count(), file_type='xlsx', ids=None, extra={'ledger': 'true'})
        leads = leads.select_related('primary_course', 'assigned_counselor').prefetch_related(
            Prefetch('sheet_rows', queryset=LeadSheetRow.objects.order_by('-submitted_at', '-id')),
        )
        return export_xlsx(leads.iterator(chunk_size=500))

    @action(detail=False, methods=['get'], url_path='ledger-options')
    def ledger_options(self, request):
        """What the Ledger filters offer, with how many leads on Ledger have each."""
        from apps.lead.ledger import ON_LEDGER

        leads = self.get_queryset().filter(ON_LEDGER)
        rows = LeadSheetRow.objects.filter(lead__in=leads.values('pk'))

        def values(field):
            # One choice per value whatever its case; named the way most rows write it.
            groups = {}
            for value, n in rows.exclude(**{field: ''}).values_list(field).annotate(n=Count('lead', distinct=True)):
                group = groups.setdefault(value.strip().lower(), {'value': value.strip(), 'leads': 0, 'top': 0})
                group['leads'] += n
                if n > group['top']:
                    group['value'], group['top'] = value.strip(), n
            return sorted(
                ({'value': g['value'], 'leads': g['leads']} for g in groups.values()),
                key=lambda g: -g['leads'],
            )

        return Response({
            'total': leads.count(),
            'enrolled': rows.filter(enrollment_status__iexact='enrolled').values('lead').distinct().count(),
            'highlight': values('highlight'),
            'call_status': values('call_status'),
            'course': values('course_name'),
            'years': [d.year for d in leads.dates('ledger_at', 'year', order='DESC')],
        })

    @action(detail=True, methods=['get'], url_path='sheet-rows')
    def sheet_rows(self, request, pk=None):
        """The lead's rows from the old sheet, newest first, every column."""
        from apps.lead.serializers import LeadSheetRowSerializer

        lead = self.get_object()
        rows = lead.sheet_rows.order_by('-submitted_at', '-id')
        return Response(LeadSheetRowSerializer(rows, many=True).data)

    @action(detail=False, methods=['get'])
    def export_csv(self, request):
        """The leads the list shows (same filters), as CSV, or Excel with
        ?file_type=xlsx. ?ids=1,2,3 exports only those leads. Needs the export
        right; each export is recorded (apps.lead.exports)."""
        from apps.lead.imports import export_response

        queryset = self.filter_queryset(self.get_queryset())
        ids = [int(i) for i in request.query_params.get('ids', '').split(',') if i.strip().isdigit()]
        if ids:
            queryset = queryset.filter(pk__in=ids)
        from apps.lead.exports import record

        file_type = request.query_params.get('file_type', 'csv')
        record(request, rows=queryset.count(), file_type=file_type, ids=ids)
        queryset = queryset.prefetch_related(
            'tags', 'course_interests__course', 'enrollments__course', 'followups',
        )
        return export_response(queryset.iterator(chunk_size=500), file_type=file_type)

    @action(detail=False, methods=['get'], url_path='import-template')
    def import_template(self, request):
        """The columns an import reads, as CSV, or Excel with ?file_type=xlsx
        (with dropdowns of the CRM's lists)."""
        from apps.lead.imports import template_response

        return template_response(request.query_params.get('file_type', 'csv'))

    def _checked_import(self, request):
        from apps.lead.imports import check_file

        serializer = LeadImportSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        upload = serializer.validated_data['file']
        rows, columns, ignored = check_file(upload, defaults=serializer.defaults())
        return serializer, upload, rows, columns, ignored

    @action(
        detail=False, methods=['post'], url_path='import/preview',
        parser_classes=[MultiPartParser, FormParser],
    )
    def import_preview(self, request):
        """Check a file and show what an import would do. Nothing is saved."""
        from apps.lead.imports import ImportFileError, preview

        try:
            _, upload, rows, columns, ignored = self._checked_import(request)
        except ImportFileError as exc:
            return Response({'file': [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)
        return Response(preview(rows, columns, ignored, upload.name))

    @action(
        detail=False, methods=['post'], url_path='import',
        parser_classes=[MultiPartParser, FormParser],
    )
    def import_leads(self, request):
        """Check the file again and save the rows that pass. Duplicates are
        skipped unless duplicates=import."""
        from apps.lead.imports import ImportFileError, import_rows

        try:
            serializer, upload, rows, _, _ = self._checked_import(request)
        except ImportFileError as exc:
            return Response({'file': [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)
        result = import_rows(
            rows, user=request.user, file_name=upload.name,
            include_duplicates=serializer.validated_data['duplicates'] == 'import',
        )
        return Response(result)

    @action(detail=True, methods=['post'])
    def archive(self, request, pk=None):
        lead = self.get_object()
        lead.is_archived = True
        lead.save(update_fields=['is_archived'])
        return Response({'detail': 'Lead archived.'})

    @action(detail=True, methods=['post'], url_path='mark-dead')
    @transaction.atomic
    def mark_dead(self, request, pk=None):
        """Move the lead to the Dead tab with a reason. Pending follow-ups are cancelled."""
        body = MarkDeadSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        lead = dead.mark_dead(self.get_object(), reason=body.validated_data['reason'].strip(), user=request.user)
        return Response(LeadSerializer(lead, context=self.get_serializer_context()).data)

    @action(detail=True, methods=['post'], url_path='bring-back')
    @transaction.atomic
    def bring_back(self, request, pk=None):
        """Take a dead, not interested or next-batch lead back to Responded."""
        from apps.lead import actions, parked

        lead = self.get_object()
        if lead.dead_at is None and lead.parked_as:
            lead = parked.unpark(lead, user=request.user)
        else:
            lead = dead.bring_back(lead, user=request.user)
        # Off its action's tab too (Not interested, Interested in next batch);
        # "Brought back" is its history row.
        if lead.action_id and lead.action.kind in actions.SETS_ASIDE:
            lead = actions.clear(lead, user=request.user, record=False)
        return Response(LeadSerializer(lead, context=self.get_serializer_context()).data)

    @action(detail=True, methods=['post'], url_path='enquired-again')
    def enquired_again(self, request, pk=None):
        """The New lead form found this lead by phone: put the form on it (apps.lead.again).

        Body: `updates` (lead fields, saved as an edit), `courses` with `source`
        and `note` (a new enquiry each), `bring_back`. All of it is saved, or none.
        """
        from apps.lead import again

        body = EnquiredAgainSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        user = request.user
        if (data['updates'] or data['bring_back']) and not can(user, 'lead.change_lead'):
            raise PermissionDenied("You don't have permission to change leads.")
        if data['courses'] and not can(user, 'lead.add_leadcourseinterest'):
            raise PermissionDenied("You don't have permission to add enquiries.")
        lead = self.get_object()
        with transaction.atomic():
            if data['updates']:
                edit = LeadSerializer(lead, data=data['updates'], partial=True, context=self.get_serializer_context())
                edit.is_valid(raise_exception=True)
                self.perform_update(edit)
                lead = edit.instance
            again.enquired_again(
                lead, user=user, courses=data['courses'], source=data.get('source'),
                note=data['note'], come_back=data['bring_back'],
            )
        lead = self.get_queryset().get(pk=lead.pk)
        return Response(LeadSerializer(lead, context=self.get_serializer_context()).data)

    @action(detail=True, methods=['post'], url_path='assign-me')
    def assign_me(self, request, pk=None):
        """Make the signed-in user the lead's counselor, so they can log its calls."""
        lead = lead_or_404(pk)
        if lead.assigned_counselor_id != request.user.pk:
            lead.assigned_counselor = request.user
            lead.updated_by = request.user
            lead._changed_by = request.user
            lead.save(update_fields=['assigned_counselor', 'updated_by', 'updated_at', 'lead_score'])
        return Response(LeadSerializer(lead, context=self.get_serializer_context()).data)

    @action(detail=True, methods=['post'])
    def restore(self, request, pk=None):
        """Bring a lead back to the active list, from the recycle bin or from archive."""
        lead = self.get_object()
        was = 'Recycle bin' if lead.is_deleted else 'Archive' if lead.is_archived else ''
        lead.is_archived = False
        lead.is_deleted = False
        lead.deleted_at = None
        lead.deleted_by = None
        lead.save(update_fields=['is_archived', 'is_deleted', 'deleted_at', 'deleted_by'])
        if was:
            LeadChange.objects.create(
                lead=lead, field=LeadChange.Field.BIN, from_value=was, changed_by=request.user,
            )
        return Response({'detail': 'Lead restored.'})

    @action(detail=True, methods=['get'])
    def timeline(self, request, pk=None):
        """Everything about the person, newest first. ?kind= shows one kind."""
        from apps.lead.timeline import lead_timeline, visible_kinds

        items = lead_timeline(self.get_object(), request.user)
        kinds = visible_kinds(request.user)
        items = [i for i in items if i['kind'] in kinds]
        kind = request.query_params.get('kind')
        if kind:
            items = [i for i in items if i['kind'] == kind]
        return Response({'count': len(items), 'results': items})

    @action(detail=True, methods=['post'], url_path='send-email')
    def send_email(self, request, pk=None):
        """Email the lead, or `to` (any address: a contact person's on a B2B organization).
        `to` is needed only when the lead has no email; it is then saved on the
        lead, unless it is one of the lead's contact people's."""
        from apps.lead import lead_mail

        lead = self.get_object()
        body = SendEmailSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        if not (data.get('to') or lead.email):
            raise ValidationError({'to': ['This lead has no email address. Type one in.']})
        log = lead_mail.send_to_lead(
            lead, request.user, subject=data['subject'], body=data['body'],
            template=data.get('template'), to=data.get('to'),
        )
        return Response({'id': log.id, 'to': log.to_email, 'status': log.status}, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='send-syllabus')
    def send_syllabus(self, request, pk=None):
        """Email the lead the syllabus of their course (Email templates › Automatic › Course syllabus)."""
        from apps.lead.emails import course_syllabus
        from apps.lead.lead_mail import _course

        lead = self.get_object()
        if not lead.email:
            raise ValidationError({'detail': 'This lead has no email address.'})
        course = _course(lead)
        if course is None:
            raise ValidationError({'detail': 'This lead has no course.'})
        if not course.syllabus:
            raise ValidationError({'detail': f'{course.name} has no syllabus link. Add it on the course.'})
        log = course_syllabus(lead, user=request.user)
        return Response({'id': log.id, 'to': log.to_email, 'status': log.status}, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['post'])
    def transfer(self, request):
        """Move leads (at most 200) to another workspace, with a note (apps.lead.transfer).

        dry_run=true says, for each lead, whether it can move, the counselor it
        would keep, and a lead of the same phone already in that workspace.
        Otherwise the leads that can move do, together, and the others are
        listed with the reason.
        """
        from apps.lead import transfer as moving

        body = TransferSerializer(data=request.data, context={'request': request})
        body.is_valid(raise_exception=True)
        data = body.validated_data
        workspace = data['workspace']
        order = {pk: i for i, pk in enumerate(data['leads'])}
        leads = sorted(
            self.get_queryset().filter(pk__in=data['leads']), key=lambda lead: order[lead.pk],
        )
        if not leads:
            raise ValidationError({'leads': ['None of these leads is here.']})
        counselor = data['counselor'] if 'counselor' in data else moving.KEEP

        def who(user):
            return {'id': user.pk, 'name': user.name} if user else None

        if data['dry_run']:
            rows = []
            for lead in leads:
                match = moving.same_phone(lead, workspace)
                keeps = lead.assigned_counselor if moving.can_open(lead.assigned_counselor, workspace) else None
                rows.append({
                    'id': lead.pk, 'name': lead.display_name, 'reference_number': lead.reference_number,
                    'reason': moving.why_not(lead),
                    'counselor': who(lead.assigned_counselor),
                    'counselor_stays': lead.assigned_counselor_id is None or keeps is not None,
                    'same_phone': {'id': match.pk, 'name': match.display_name} if match else None,
                })
            return Response({'workspace': {'slug': workspace.slug, 'name': workspace.name}, 'leads': rows})

        moved, skipped = [], []
        twins = moving._Twins(workspace)
        with transaction.atomic():
            for lead in leads:
                reason = moving.why_not(lead)
                if reason:
                    skipped.append({'id': lead.pk, 'name': lead.display_name, 'reason': reason})
                    continue
                moving.transfer(lead, workspace, user=request.user, note=data['note'], counselor=counselor, twins=twins)
                moved.append(lead.pk)
        return Response({
            'workspace': {'slug': workspace.slug, 'name': workspace.name}, 'moved': moved, 'skipped': skipped,
        })

    @action(detail=False, methods=['post'], url_path='bulk-email')
    def bulk_email(self, request):
        """One email to each picked lead (at most 200), filled with its own details.
        dry_run=true only says who would get it and what is missing."""
        from apps.lead import lead_mail

        body = BulkEmailSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        order = {pk: i for i, pk in enumerate(data['leads'])}
        leads = sorted(
            self.get_queryset().filter(pk__in=data['leads']).select_related('branch').prefetch_related('contacts'),
            key=lambda lead: order[lead.pk],
        )
        if data['dry_run']:
            return Response(lead_mail.check_bulk(
                leads, request.user, subject=data.get('subject', ''), body=data.get('body', ''),
            ))
        result = lead_mail.send_to_leads(
            leads, request.user, subject=data['subject'], body=data['body'], template=data.get('template'),
        )
        return Response(result, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'], url_path=r'emails/(?P<email_id>\d+)')
    def sent_email(self, request, pk=None, email_id=None):
        """An email written to this lead, as it went out."""
        from apps.global_config.models import EmailLog

        lead = self.get_object()
        log = get_object_or_404(
            EmailLog.objects.select_related('created_by'),
            pk=email_id, lead=lead, kind=EmailLog.Kind.LEAD_EMAIL,
        )
        return Response(SentEmailSerializer(log).data)

    @action(detail=True, methods=['post'])
    def purge(self, request, pk=None):
        if not request.user.is_staff:
            return Response(
                {'detail': 'Only staff members can permanently delete leads.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        from apps.lead.purge import purge_refusal, purge_lead

        lead = Lead._base_manager.filter(pk=pk).first()
        if not lead:
            return Response({'detail': 'Lead not found.'}, status=status.HTTP_404_NOT_FOUND)
        refusal = purge_refusal(lead)
        if refusal:
            return Response({'detail': refusal}, status=status.HTTP_400_BAD_REQUEST)
        purge_lead(lead)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=['get'])
    def recycle_bin(self, request):
        self.action = 'recycle_bin'
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = LeadListSerializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = LeadListSerializer(queryset, many=True)
        return Response(serializer.data)


class GlobalFollowUpViewSet(ReadRights, viewsets.ReadOnlyModelViewSet):
    read_perm = 'lead.view_followup'
    queryset = FollowUp.objects.none()
    serializer_class = GlobalFollowUpSerializer
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = FollowUpFilter
    search_fields = ['lead__full_name', 'lead__phone', 'purpose', 'assigned_to__name']
    ordering_fields = ['scheduled_at', 'created_at']
    ordering = ['-scheduled_at']

    def get_queryset(self):
        return FollowUp.objects.select_related(
            'lead', 'lead__primary_course', 'lead__source', 'assigned_to', 'enrollment__course',
        )

    def get_permissions(self):
        if self.action in ['list', 'retrieve', 'summary']:
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsStaffOrHasPermission()]

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """How many follow-ups are overdue, due today and upcoming, with the list's filters."""
        from apps.lead.filters import DUE_BUCKETS, OPEN_FOLLOWUP, due_q, nepal_today_bounds

        bounds = nepal_today_bounds()
        counts = self.filter_queryset(self.get_queryset()).aggregate(
            **{bucket: Count('id', filter=due_q(bucket, bounds)) for bucket in (*DUE_BUCKETS, 'tomorrow')},
            # Still open and missed at least once.
            missed=Count('id', filter=Q(missed_count__gt=0) & OPEN_FOLLOWUP),
        )
        # Tomorrow is part of upcoming; missed ones are in their new day too.
        total = sum(counts[bucket] for bucket in DUE_BUCKETS)
        return Response({**counts, 'total': total})


class GlobalEnrollmentViewSet(ReadRights, viewsets.ReadOnlyModelViewSet):
    read_perm = 'lead.view_enrollment'
    queryset = Enrollment.objects.none()
    serializer_class = GlobalEnrollmentSerializer
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = GlobalEnrollmentFilter
    search_fields = [
        'lead__full_name', 'lead__phone', 'student__full_name', 'student__student_id',
        'course__name', 'batch__name', 'current_batch__name',
    ]
    ordering_fields = ['enrollment_date', 'agreed_amount', 'created_at']
    ordering = ['-enrollment_date']

    def get_queryset(self):
        from apps.lead.services import with_seat

        return with_seat(Enrollment.objects.select_related(
            'lead', 'student', 'course', 'batch', 'current_batch', 'sold_by',
        ).prefetch_related('adjustments'))

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsStaffOrHasPermission()]


class GlobalPaymentViewSet(ReadRights, viewsets.ReadOnlyModelViewSet):
    read_perm = 'lead.view_payment'
    queryset = Payment.objects.none()
    serializer_class = GlobalPaymentSerializer
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = GlobalPaymentFilter
    search_fields = [
        'enrollment__lead__full_name', 'enrollment__lead__phone', 'enrollment__course__name',
        'transaction_reference',
    ]
    ordering_fields = ['payment_date', 'amount', 'created_at']
    ordering = ['-payment_date']

    def get_queryset(self):
        return Payment.objects.select_related(
            'enrollment', 'enrollment__lead', 'enrollment__course', 'received_by', 'account',
        ).prefetch_related('invoices')

    def get_permissions(self):
        if self.action in ['list', 'retrieve', 'summary']:
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsStaffOrHasPermission()]

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """How many payments match the list's filters, and the total of the successful ones."""
        totals = self.filter_queryset(self.get_queryset()).aggregate(
            count=Count('id'),
            successful=Coalesce(
                Sum('amount', filter=Q(status=Payment.Status.SUCCESSFUL)), Decimal('0'),
            ),
        )
        return Response({'count': totals['count'], 'successful_total': str(totals['successful'])})


class GlobalCallViewSet(ReadRights, viewsets.ReadOnlyModelViewSet):
    """Flat, cross-lead call log. Newest calls first by default."""
    read_perm = 'lead.view_leadcall'
    queryset = LeadCall.objects.none()
    serializer_class = GlobalCallSerializer
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = GlobalCallFilter
    search_fields = [
        'caller', 'phone_number', 'outcome', 'notes', 'lead__full_name',
        'lead__reference_number',
    ]
    ordering_fields = ['call_timestamp', 'duration_seconds', 'created_at']
    ordering = ['-call_timestamp']

    def get_queryset(self):
        return LeadCall.objects.select_related(
            'lead', 'created_by', 'recording',
        )

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """Totals for the calls the same filters pick: count, talk time, in/out."""
        calls = self.filter_queryset(self.get_queryset()).order_by()
        totals = calls.aggregate(
            calls=Count('id'),
            talk_seconds=Coalesce(Sum('duration_seconds'), 0),
            inbound=Count('id', filter=Q(direction=LeadCall.Direction.INBOUND)),
            outbound=Count('id', filter=Q(direction=LeadCall.Direction.OUTBOUND)),
            leads=Count('lead', distinct=True),
        )
        totals['average_seconds'] = (
            round(totals['talk_seconds'] / totals['calls']) if totals['calls'] else 0
        )
        return Response(totals)

    def get_permissions(self):
        if self.action in ['list', 'retrieve', 'summary']:
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsStaffOrHasPermission()]


class NotificationViewSet(ReadRights, viewsets.ModelViewSet):
    read_perm = OPEN
    queryset = Notification.objects.all()
    serializer_class = NotificationSerializer
    pagination_class = CustomPagination
    # Each user sees their own notifications.
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = NotificationFilter
    ordering_fields = ['created_at']
    ordering = ['-created_at']

    def get_queryset(self):
        # This workspace's notifications, and those of every workspace (tasks: no workspace).
        rows = Notification._base_manager.filter(recipient=self.request.user)
        workspace_id = current_workspace_id()
        if workspace_id is not None:
            rows = rows.filter(Q(workspace_id=workspace_id) | Q(workspace__isnull=True))
        return rows

    def perform_create(self, serializer):
        serializer.save(recipient=self.request.user)

    def get_permissions(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            permission_classes = [IsAuthenticated, IsStaffOrHasPermission]
        else:
            permission_classes = [IsAuthenticated]
        return [p() for p in permission_classes]

    @action(detail=True, methods=['post'])
    def mark_read(self, request, pk=None):
        notification = self.get_object()
        notification.is_read = True
        notification.save(update_fields=['is_read'])
        return Response({'detail': 'Notification marked as read.'})

    @action(detail=False, methods=['post'])
    def mark_all_read(self, request):
        self.get_queryset().filter(is_read=False).update(is_read=True)
        return Response({'detail': 'All notifications marked as read.'})

    @action(detail=False, methods=['get'])
    def unread_count(self, request):
        count = self.get_queryset().filter(is_read=False).count()
        return Response({'unread_count': count})


class LeadCourseInterestViewSet(ReadRights, viewsets.ModelViewSet):
    read_perm = 'lead.view_leadcourseinterest'
    serializer_class = LeadCourseInterestSerializer
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = LeadCourseInterestFilter
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    ordering_fields = ['created_at']
    ordering = ['-is_primary', '-created_at']

    def get_queryset(self):
        return LeadCourseInterest.objects.filter(lead_id=self.kwargs['lead_pk']).select_related(
            'course', 'counselor', 'source', 'created_by',
        )

    def get_permissions(self):
        if self.action in ['stage', 'lose']:
            return [IsAuthenticated(), needs('lead.change_leadcourseinterest')()]
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return [IsAuthenticated(), IsStaffOrHasPermission()]
        return [IsAuthenticated()]

    def _reply(self, enquiry, status_code=200):
        enquiry = self.get_queryset().get(pk=enquiry.pk)
        return Response(LeadCourseInterestSerializer(enquiry).data, status=status_code)

    def create(self, request, *args, **kwargs):
        from apps.lead.enquiries import add_enquiry

        from apps.lead import voice_notes

        lead = get_object_or_404(Lead, pk=self.kwargs['lead_pk'], is_deleted=False)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        recording = self._checked_recording(request, lead)
        with transaction.atomic():
            enquiry = add_enquiry(
                lead,
                course=data.get('course'),
                course_name=data.get('course_name'),
                user=request.user,
                source=data.get('source'),
                counselor=data.get('counselor'),
                is_primary=data.get('is_primary', False),
                interest_level=data.get('interest_level'),
                about=data.get('about', ''),
                description=data.get('description', ''),
            )
            # Staff adding an enquiry to a lead answers it (the website and Orbit don't).
            lead.mark_responded()
            if recording:
                voice_notes.record(
                    recording['file'], lead=lead, enquiry=enquiry,
                    duration_seconds=recording.get('duration_seconds', 0), user=request.user,
                )
        return self._reply(enquiry, status.HTTP_201_CREATED)

    def _checked_recording(self, request, lead):
        """A description recorded instead of typed: multipart `recording` (+ `recording_seconds`).

        It becomes a voice note on the new enquiry. About and description stay
        optional here: the lead form and the phone match box add enquiries
        with a course only. The Add enquiry form asks for them.
        """
        file = request.FILES.get('recording')
        if not file:
            return None
        check = VoiceNoteSerializer(
            data={'file': file, 'duration_seconds': request.data.get('recording_seconds') or 0},
            context={'lead_pk': lead.pk},
        )
        if not check.is_valid():
            raise ValidationError({'recording': [str(e) for errs in check.errors.values() for e in errs]})
        return check.validated_data

    def perform_destroy(self, instance):
        from apps.lead.services import ActionRefused

        if instance.stage != LeadCourseInterest.Stage.NEW or instance.stage_changes.exists():
            raise ActionRefused('This enquiry has moved past New, so it is kept. Mark it lost instead.')
        instance.delete()

    @action(detail=True, methods=['post'])
    def stage(self, request, *args, **kwargs):
        """Move to New, Contacted or Interested. A lost enquiry needs a note to come back."""
        from apps.lead.enquiries import move_stage

        body = EnquiryStageSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        enquiry = move_stage(
            self.get_object(), body.validated_data['stage'],
            note=body.validated_data['note'], user=request.user,
        )
        return self._reply(enquiry)

    @action(detail=True, methods=['post'])
    def lose(self, request, *args, **kwargs):
        from apps.lead.enquiries import mark_lost

        body = EnquiryLostSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        enquiry = mark_lost(
            self.get_object(), reason=body.validated_data['reason'],
            note=body.validated_data['note'], user=request.user,
        )
        return self._reply(enquiry)

    @action(detail=True, methods=['get'])
    def history(self, request, *args, **kwargs):
        changes = self.get_object().stage_changes.select_related('changed_by')
        return Response(EnquiryStageChangeSerializer(changes, many=True).data)


class EnrollmentViewSet(ReadRights, viewsets.ModelViewSet):
    read_perm = 'lead.view_enrollment'
    serializer_class = EnrollmentSerializer
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = EnrollmentFilter
    ordering_fields = ['enrollment_date', 'created_at']
    ordering = ['-enrollment_date']
    http_method_names = ['get', 'post', 'patch', 'head', 'options']

    def get_queryset(self):
        return Enrollment.objects.filter(lead_id=self.kwargs['lead_pk']).select_related(
            'course', 'student', 'batch', 'current_batch', 'shift__shift', 'created_by', 'updated_by', 'sold_by',
        ).prefetch_related(
            'payments', 'adjustments', 'payment_plans__installments', 'invoices',
            'placements__course_batch', 'placements__from_batch', 'placements__created_by',
            'teams_licences',
        )

    def perform_create(self, serializer):
        from apps.lead.emails import enrollment_received

        enrollment = self._make(serializer)
        enrollment_received(enrollment, user=self.request.user)

    def _make(self, serializer):
        """Save a new pending enrollment on the lead in the URL."""
        lead = lead_or_404(self.kwargs['lead_pk'])
        data = serializer.validated_data
        self._one_place_in(data.get('batch'), lead)
        # The agent credited with the sale: picked, else the lead's counselor.
        agent = data.get('sold_by')
        if agent is not None:
            check_assignee(agent, 'sold_by')
        else:
            agent = services.default_agent(lead, self.request.user)
        return serializer.save(lead=lead, created_by=self.request.user, sold_by=agent)

    @action(detail=False, methods=['post'])
    def enroll(self, request, *args, **kwargs):
        """Add an enrollment and confirm it in one step: the lead becomes a student.

        Body: the fields of a new enrollment, plus Confirm's "first_payment"
        and "due_dates". Both happen or neither does, so a refused payment or
        a full batch leaves no pending enrollment behind. No "received" email:
        the confirm sends the invoice.
        """
        return self.enroll_now(request)

    def enroll_now(self, request):
        """Enroll's work, also run by POST /students/{id}/enroll/ on the student's lead."""
        body = DueDatesSerializer(data=request.data, for_confirm=True)
        body.is_valid(raise_exception=True)
        if body.validated_data.get('first_payment') and not can(request.user, 'lead.add_payment'):
            self.permission_denied(request, message="You don't have permission to add payments.")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            enrollment = self._make(serializer)
            enrollment = services.confirm_enrollment(
                enrollment, user=request.user, due_dates=body.validated_data.get('due_dates'),
                first_payment=body.validated_data.get('first_payment'),
            )
        return Response(
            self.get_serializer(self.get_queryset().get(pk=enrollment.pk)).data,
            status=status.HTTP_201_CREATED,
        )

    @staticmethod
    def _one_place_in(batch, lead, exclude=None):
        """One person has one open enrollment in a batch."""
        if batch is None:
            return
        refusal = services.same_batch_refusal(lead.pk, batch, exclude=exclude)
        if refusal:
            raise ValidationError({'batch': [refusal]})

    def perform_update(self, serializer):
        data = serializer.validated_data
        if data.get('sold_by') is not None and data['sold_by'] != serializer.instance.sold_by:
            check_assignee(data['sold_by'], 'sold_by')
        if data.get('batch') is not None and data['batch'] != serializer.instance.batch:
            self._one_place_in(data['batch'], serializer.instance.lead, exclude=serializer.instance)
        from apps.lead.edit_history import ENROLLMENT_FIELDS, record_enrollment_edits, snapshot

        before = snapshot(serializer.instance, ENROLLMENT_FIELDS)
        enrollment = serializer.save(updated_by=self.request.user)
        record_enrollment_edits(enrollment, before, snapshot(enrollment, ENROLLMENT_FIELDS), user=self.request.user)

    # Actions that change an enrollment need change_enrollment, not add_.
    STATE_ACTIONS = (
        'confirm', 'cancel', 'reinstate', 'change_status', 'join_batch', 'move', 'change_shift', 'pause', 'resume',
        'due_dates', 'fee_invoice', 'send_reminder',
    )

    def get_permissions(self):
        if self.action == 'change_agent':
            return [IsAuthenticated(), needs('lead.change_sale_agent')()]
        if self.action == 'enroll':
            return [
                IsAuthenticated(), needs('lead.add_enrollment')(), needs('lead.change_enrollment')(),
            ]
        if self.action in self.STATE_ACTIONS:
            return [IsAuthenticated(), needs('lead.change_enrollment')()]
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return [IsAuthenticated(), IsStaffOrHasPermission()]
        return [IsAuthenticated()]

    def _reason(self, request):
        serializer = ReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data['reason']

    @action(detail=True, methods=['post'])
    def confirm(self, request, *args, **kwargs):
        """Confirm a pending enrollment. This makes the lead a student.

        Something must be paid first. Optional body: {"due_dates": [{"due_on",
        "amount"}, ...], "first_payment": {"amount", "payment_method",
        "payment_date", "transaction_reference", "notes"}, "sold_by": user id}.
        A first payment also needs add_payment. sold_by is the agent the sale
        counts for; without it, the one already set on the enrollment.
        """
        enrollment = self.get_object()
        body = DueDatesSerializer(data=request.data, for_confirm=True)
        body.is_valid(raise_exception=True)
        if body.validated_data.get('first_payment') and not can(request.user, 'lead.add_payment'):
            self.permission_denied(request, message="You don't have permission to add payments.")
        agent = body.validated_data.get('sold_by')
        if agent is not None:
            check_assignee(agent, 'sold_by')
        enrollment = services.confirm_enrollment(
            enrollment, user=request.user, due_dates=body.validated_data.get('due_dates'),
            first_payment=body.validated_data.get('first_payment'), agent=agent,
        )
        return self._fresh_reply(enrollment)

    @action(detail=True, methods=['post'], url_path='agent')
    def change_agent(self, request, *args, **kwargs):
        """Credit the sale to another agent, with a reason. Body: {"sold_by", "reason"}."""
        enrollment = self.get_object()
        body = AgentChangeSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        agent = body.validated_data['sold_by']
        check_assignee(agent, 'sold_by')
        enrollment = services.change_agent(
            enrollment, agent=agent, reason=body.validated_data['reason'], user=request.user,
        )
        return self._fresh_reply(enrollment)

    @action(detail=True, methods=['post'], url_path='fee-invoice')
    def fee_invoice(self, request, *args, **kwargs):
        """Make a new fee invoice when the old one was cancelled."""
        from apps.invoices.serializers import InvoiceSerializer

        invoice = services.reissue_fee_invoice(self.get_object(), user=request.user)
        return Response(InvoiceSerializer(invoice).data, status=201)

    @action(detail=True, methods=['post'], url_path='send-reminder')
    def send_reminder(self, request, *args, **kwargs):
        """Email the student a payment reminder now: what is due, the whole fee and the fee page."""
        from apps.global_config.models import EmailLog
        from apps.lead.reminders import send_now

        email = send_now(self.get_object(), user=request.user)
        if email is None:
            return Response({'detail': 'Nothing is left to pay.'}, status=400)
        if email.status == EmailLog.Status.SKIPPED:
            return Response({'detail': 'The student has no email address.'}, status=400)
        if email.status == EmailLog.Status.FAILED:
            return Response({'detail': email.error or 'The email was not sent.'}, status=502)
        return Response({'detail': f'Reminder sent to {email.to_email}.', 'to': email.to_email})

    @action(detail=True, methods=['post'], url_path='due-dates')
    def due_dates(self, request, *args, **kwargs):
        """Change the due dates, with a reason. The old ones stay in the history."""
        enrollment = self.get_object()
        body = DueDatesSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        enrollment = services.set_due_dates(
            enrollment, body.validated_data['due_dates'],
            reason=body.validated_data['reason'], user=request.user,
        )
        return self._fresh_reply(enrollment)

    @action(detail=True, methods=['post'])
    def cancel(self, request, *args, **kwargs):
        enrollment = self.get_object()
        reason = self._reason(request)
        enrollment = services.cancel_enrollment(
            enrollment, reason=reason, user=request.user,
            void_payments=request.data.get('void_payments') in (True, 'true', '1', 1),
        )
        return Response(self.get_serializer(enrollment).data)

    @action(detail=True, methods=['post'])
    def reinstate(self, request, *args, **kwargs):
        enrollment = self.get_object()
        reason = self._reason(request)
        enrollment = services.reinstate_enrollment(enrollment, reason=reason, user=request.user)
        return Response(self.get_serializer(enrollment).data)

    @action(detail=True, methods=['post'], url_path='status')
    def change_status(self, request, *args, **kwargs):
        """Set the status of a confirmed enrollment, with a reason."""
        enrollment = self.get_object()
        body = StatusChangeSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        enrollment = services.change_status(
            enrollment, body.validated_data['status'],
            reason=body.validated_data['reason'], user=request.user,
        )
        return self._fresh_reply(enrollment)

    # ---- seat actions: each adds a seat history row and a history row.

    def _seat_body(self, request, *, needs_batch=True, needs_reason=True):
        body = SeatActionSerializer(
            data=request.data, needs_batch=needs_batch, needs_reason=needs_reason,
        )
        body.is_valid(raise_exception=True)
        return body.validated_data

    def _fresh_reply(self, enrollment):
        return Response(self.get_serializer(self.get_queryset().get(pk=enrollment.pk)).data)

    @action(detail=True, methods=['post'], url_path='join-batch')
    def join_batch(self, request, *args, **kwargs):
        """Seat a confirmed enrollment that sits in no batch. Reason optional."""
        enrollment = self.get_object()
        body = self._seat_body(request, needs_reason=False)
        enrollment = services.join_batch(
            enrollment, body['batch'], reason=body.get('reason', ''), user=request.user,
            on=body.get('started_on'), shift=body.get('shift'),
        )
        return self._fresh_reply(enrollment)

    @action(detail=True, methods=['post'])
    def move(self, request, *args, **kwargs):
        """Move the student to another batch of the course. The money stays put."""
        enrollment = self.get_object()
        body = self._seat_body(request)
        enrollment = services.move_batch(
            enrollment, body['batch'], reason=body['reason'], user=request.user,
            on=body.get('started_on'), shift=body.get('shift'),
        )
        return self._fresh_reply(enrollment)

    @action(detail=True, methods=['post'], url_path='change-shift')
    def change_shift(self, request, *args, **kwargs):
        """Move the student to another shift of the batch they sit in. Reason needed."""
        from apps.course.models import BatchShift

        enrollment = self.get_object()
        shift = BatchShift.objects.filter(pk=request.data.get('shift')).first()
        reason = (request.data.get('reason') or '').strip()
        errors = {}
        if shift is None:
            errors['shift'] = 'Pick a shift.'
        if not reason:
            errors['reason'] = 'Give a reason.'
        if errors:
            raise ValidationError(errors)
        enrollment = services.change_shift(enrollment, shift, reason=reason, user=request.user)
        return self._fresh_reply(enrollment)

    @action(detail=True, methods=['post'])
    def pause(self, request, *args, **kwargs):
        """Take the student out of their batch for now. Frees the seat."""
        enrollment = self.get_object()
        body = self._seat_body(request, needs_batch=False)
        enrollment = services.pause_enrollment(
            enrollment, reason=body['reason'], user=request.user, on=body.get('started_on'),
        )
        return self._fresh_reply(enrollment)

    @action(detail=True, methods=['post'])
    def resume(self, request, *args, **kwargs):
        """Bring a paused student back into a batch of the course."""
        enrollment = self.get_object()
        body = self._seat_body(request)
        enrollment = services.resume_enrollment(
            enrollment, body['batch'], reason=body['reason'], user=request.user,
            on=body.get('started_on'), shift=body.get('shift'),
        )
        return self._fresh_reply(enrollment)


class PaymentViewSet(ReadRights, viewsets.ModelViewSet):
    """Payments are only added. Fix a wrong one with void (reason) and record a new one."""
    read_perm = 'lead.view_payment'
    serializer_class = PaymentSerializer
    http_method_names = ['get', 'post', 'head', 'options']
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = PaymentFilter
    ordering_fields = ['payment_date', 'created_at']
    ordering = ['-payment_date']

    def _enrollments(self, enrollments=Enrollment.objects):
        """The enrollment in the address."""
        return enrollments.filter(lead_id=self.kwargs['lead_pk'], pk=self.kwargs['enrollment_pk'])

    def get_queryset(self):
        return Payment.objects.filter(enrollment__in=self._enrollments()).select_related(
            'received_by', 'voided_by', 'account',
        ).prefetch_related('invoices')

    @transaction.atomic
    def perform_create(self, serializer):
        lead = lead_or_404(self.kwargs['lead_pk'])
        enrollment = get_object_or_404(
            self._enrollments(Enrollment.objects.select_for_update().filter(lead=lead)),
        )
        refusal = services.payment_refusal(enrollment, serializer.validated_data['amount'])
        if refusal:
            raise ValidationError({'amount': [refusal]})
        payment = serializer.save(
            enrollment=enrollment,
            received_by=self.request.user,
        )
        services.issue_receipt(payment, user=self.request.user)

    def get_permissions(self):
        if self.action in ['confirm', 'void', 'receipt', 'account']:
            return [IsAuthenticated(), needs('lead.change_payment')()]
        if self.action == 'create':
            return [IsAuthenticated(), IsStaffOrHasPermission()]
        return [IsAuthenticated()]

    @action(detail=True, methods=['post'])
    def confirm(self, request, *args, **kwargs):
        payment = services.confirm_payment(self.get_object(), user=request.user)
        return Response(self.get_serializer(payment).data)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def account(self, request, *args, **kwargs):
        """Move the payment to another account, with a reason in the enrollment's history."""
        body = ChangeAccountSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        payment = services.change_payment_account(
            self.get_object(), account=body.validated_data['account'],
            reason=body.validated_data['reason'].strip(), user=request.user,
        )
        return Response(self.get_serializer(payment).data)

    @action(detail=True, methods=['post'])
    def void(self, request, *args, **kwargs):
        payment = self.get_object()
        reason = ReasonSerializer(data=request.data)
        reason.is_valid(raise_exception=True)
        payment = services.void_payment(
            payment, reason=reason.validated_data['reason'], user=request.user,
        )
        return Response(self.get_serializer(payment).data)

    @action(detail=True, methods=['post'])
    def receipt(self, request, *args, **kwargs):
        """Make a new receipt when the old one was cancelled."""
        from apps.invoices.serializers import InvoiceSerializer

        receipt = services.reissue_receipt(self.get_object(), user=request.user)
        return Response(InvoiceSerializer(receipt).data, status=201)


class AdjustmentViewSet(ReadRights, 
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    """Money entries of one enrollment: list and add only. Each needs a reason."""
    read_perm = 'lead.view_adjustment'
    serializer_class = AdjustmentSerializer
    pagination_class = CustomPagination

    def get_queryset(self):
        return Adjustment.objects.filter(
            enrollment_id=self.kwargs['enrollment_pk'],
            enrollment__lead_id=self.kwargs['lead_pk'],
        ).select_related('created_by').order_by('-created_at', '-id')

    def get_permissions(self):
        if self.action == 'create':
            return [IsAuthenticated(), IsStaffOrHasPermission()]
        return [IsAuthenticated()]

    def _enrollment(self):
        return get_object_or_404(Enrollment, lead_id=self.kwargs['lead_pk'], pk=self.kwargs['enrollment_pk'])

    def create(self, request, *args, **kwargs):
        enrollment = self._enrollment()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        adjustment = services.add_adjustment(
            enrollment, user=request.user, **serializer.validated_data,
        )
        return Response(self.get_serializer(adjustment).data, status=status.HTTP_201_CREATED)


class EnrollmentHistoryViewSet(ReadRights, viewsets.ReadOnlyModelViewSet):
    """Reason trail of one enrollment, newest first.

    Read-only: rows are only written by EnrollmentHistory.record().
    """
    read_perm = 'lead.view_enrollment'
    serializer_class = EnrollmentHistorySerializer
    pagination_class = CustomPagination

    def get_queryset(self):
        from apps.lead.timeline import MONEY_ACTIONS

        # Rows from the old branch moves stay in the database but are not shown.
        rows = EnrollmentHistory.objects.filter(
            enrollment_id=self.kwargs['enrollment_pk'],
            enrollment__lead_id=self.kwargs['lead_pk'],
        ).exclude(
            action=EnrollmentHistory.Action.MOVE_BRANCH,
        ).select_related('performed_by').order_by('-created_at', '-id')
        if not can(self.request.user, 'lead.view_payment'):
            rows = rows.exclude(action__in=MONEY_ACTIONS)
        return rows


class EnrollmentReminderViewSet(ReadRights, viewsets.ReadOnlyModelViewSet):
    """Payment reminders sent for one enrollment, newest first."""
    read_perm = 'lead.view_enrollment'
    serializer_class = ReminderLogSerializer
    pagination_class = CustomPagination

    def get_queryset(self):
        return ReminderLog.objects.filter(
            enrollment_id=self.kwargs['enrollment_pk'],
            enrollment__lead_id=self.kwargs['lead_pk'],
        )


def check_action_right(action, user):
    """Not interested / next-batch actions move the lead to another tab: that needs the right to change leads."""
    from apps.lead.actions import SETS_ASIDE

    if action is not None and action.kind in SETS_ASIDE and not can(user, 'lead.change_lead'):
        raise PermissionDenied("You can't move leads to another tab.")


class LeadCallViewSet(ReadRights, viewsets.ModelViewSet):
    read_perm = 'lead.view_leadcall'
    serializer_class = LeadCallSerializer
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = LeadCallFilter
    ordering_fields = ['call_timestamp', 'duration_seconds']
    ordering = ['-call_timestamp']

    def get_queryset(self):
        return LeadCall.objects.filter(lead_id=self.kwargs['lead_pk']).select_related(
            'created_by', 'recording',
        )

    def perform_create(self, serializer):
        from apps.callminutes.services import charge_for_call

        lead = lead_or_404(self.kwargs['lead_pk'])
        check_counselor(lead, self.request.user)
        check_action_right(serializer.validated_data.get('action'), self.request.user)
        outcome_status = serializer.validated_data.get('status')
        create_call = lambda: serializer.save(lead=lead, created_by=self.request.user)  # noqa: E731
        if serializer.validated_data.get('direction') == LeadCall.Direction.WHATSAPP:
            # A WhatsApp call uses no call minutes.
            instance = create_call()
        else:
            instance = charge_for_call(
                user=self.request.user,
                duration_seconds=serializer.validated_data.get('duration_seconds'),
                create_call=create_call,
            )
        lead = instance.lead
        fields = ['lead_score', 'last_contact_at']
        if lead.last_contact_at is None or instance.call_timestamp > lead.last_contact_at:
            lead.last_contact_at = instance.call_timestamp
        if outcome_status is not None:
            lead.status = outcome_status
            lead._changed_by = self.request.user
            fields.append('status')
        lead.save(update_fields=fields)
        lead.mark_responded()
        if instance.action_id:
            from apps.lead import actions

            actions.apply(lead, instance.action, user=self.request.user)
        if instance.next_followup_at:
            from apps.lead.call_followups import sync_call_followup

            sync_call_followup(instance, self.request.user)

    def perform_update(self, serializer):
        from apps.lead.call_followups import sync_call_followup

        before = (serializer.instance.next_followup_at, serializer.instance.next_action)
        action_before = serializer.instance.action_id
        outcome_status = serializer.validated_data.get('status')
        check_action_right(serializer.validated_data.get('action'), self.request.user)
        call = serializer.save()
        if (call.next_followup_at, call.next_action) != before:
            sync_call_followup(call, self.request.user)
        # A new outcome on the lead's newest call is its status now too.
        newest = LeadCall.objects.filter(lead=call.lead).order_by('-call_timestamp', '-id').first()
        if outcome_status is not None and newest == call and call.lead.status_id != outcome_status.pk:
            lead = call.lead
            lead.status = outcome_status
            lead._changed_by = self.request.user
            lead.save(update_fields=['status', 'lead_score'])
        # So is a new action.
        if call.action_id and call.action_id != action_before and newest == call:
            from apps.lead import actions

            actions.apply(Lead.objects.get(pk=call.lead_id), call.action, user=self.request.user)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        data = dict(serializer.data)
        instance = serializer.instance
        seconds_used = getattr(instance, 'seconds_used', 0)
        remaining_seconds = getattr(instance, 'remaining_seconds', None)
        data['seconds_used'] = seconds_used
        data['remaining_seconds'] = remaining_seconds
        data['minutes_used'] = seconds_used // 60 if seconds_used is not None else None
        data['remaining_minutes'] = (
            remaining_seconds // 60 if remaining_seconds is not None else None
        )
        headers = self.get_success_headers(data)
        return Response(data, status=status.HTTP_201_CREATED, headers=headers)

    def destroy(self, request, *args, **kwargs):
        return Response(
            {'detail': 'Call records cannot be deleted.'},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    @action(
        detail=True, methods=['get', 'post', 'delete'],
        parser_classes=[MultiPartParser, FormParser],
    )
    def recording(self, request, lead_pk=None, pk=None):
        """GET plays the call's recording; POST (multipart `file`) saves or replaces it; DELETE removes it.

        Kept like a voice note (see voice_notes.py). Anyone who can log calls
        adds one; only the person who added it, or staff, removes it.
        """
        from apps.lead import voice_notes

        call = self.get_object()
        try:
            current = call.recording
        except VoiceNote.DoesNotExist:
            current = None

        if request.method == 'GET':
            if current is None:
                return Response({'detail': 'This call has no recording.'}, status=status.HTTP_404_NOT_FOUND)
            try:
                body = voice_notes.read_file(current.file_key)
            except Exception:
                return Response({'detail': 'The recording could not be found.'}, status=status.HTTP_404_NOT_FOUND)
            response = HttpResponse(body, content_type=current.content_type)
            response['Content-Disposition'] = 'inline'
            response['Cache-Control'] = 'private, max-age=3600'
            return response

        if request.method == 'DELETE':
            if current is None:
                return Response(status=status.HTTP_204_NO_CONTENT)
            if not (request.user.is_staff or current.created_by_id == request.user.id):
                return Response(
                    {'detail': 'Only the person who added it or an admin can remove a recording.'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            current.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)

        upload = CallRecordingSerializer(data=request.data)
        upload.is_valid(raise_exception=True)
        with transaction.atomic():
            if current is not None:
                current.delete()
            voice_notes.record(
                upload.validated_data['file'], lead=call.lead, call=call,
                duration_seconds=upload.validated_data.get('duration_seconds') or 0,
                user=request.user,
            )
        call = self.get_queryset().get(pk=call.pk)
        return Response(self.get_serializer(call).data, status=status.HTTP_201_CREATED)

    def get_permissions(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            permission_classes = [IsAuthenticated, IsStaffOrHasPermission]
        elif self.action == 'recording' and self.request.method not in SAFE_METHODS:
            return [IsAuthenticated(), needs('lead.add_leadcall')()]
        else:
            permission_classes = [IsAuthenticated]
        return [p() for p in permission_classes]


class LeadActivityViewSet(ReadRights, viewsets.ModelViewSet):
    read_perm = 'lead.view_leadactivity'
    serializer_class = LeadActivitySerializer
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = LeadActivityFilter
    ordering_fields = ['activity_at']
    ordering = ['-activity_at']

    def get_queryset(self):
        return LeadActivity.objects.filter(lead_id=self.kwargs['lead_pk']).select_related('performed_by')

    # An activity does not answer a lead: it stays on New (Lead.responded_at).
    # A note is not contact either, so it leaves Last contact alone.
    def perform_create(self, serializer):
        lead = lead_or_404(self.kwargs['lead_pk'])
        instance = serializer.save(lead=lead, performed_by=self.request.user)
        if instance.activity_type == LeadActivity.ActivityType.NOTE:
            return
        lead = instance.lead
        if lead.last_contact_at is None or instance.activity_at > lead.last_contact_at:
            lead.last_contact_at = instance.activity_at
        lead.save(update_fields=['lead_score', 'last_contact_at'])

    def get_permissions(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            permission_classes = [IsAuthenticated, IsStaffOrHasPermission]
        else:
            permission_classes = [IsAuthenticated]
        return [p() for p in permission_classes]


class FollowUpViewSet(ReadRights, viewsets.ModelViewSet):
    read_perm = 'lead.view_followup'
    serializer_class = FollowUpSerializer
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = FollowUpFilter
    ordering_fields = ['scheduled_at']
    ordering = ['-scheduled_at']

    def get_queryset(self):
        return FollowUp.objects.filter(lead_id=self.kwargs['lead_pk']).select_related(
            'assigned_to', 'created_by', 'updated_by', 'enrollment__course',
        )

    # Saving a follow-up updates the lead's next follow-up and last contacted
    # dates (FollowUp.save). It goes to an active user.
    def perform_create(self, serializer):
        lead = lead_or_404(self.kwargs['lead_pk'])
        check_assignee(serializer.validated_data.get('assigned_to'), 'assigned_to')
        serializer.save(lead=lead, created_by=self.request.user)
        lead.mark_responded()

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def complete(self, request, lead_pk=None, pk=None):
        """Complete the follow-up and say what comes next: another follow-up, Dead leads,
        Convert to student or nothing. The lead's status can change too. Talk time
        logs a call of that length (the counselor's, like Log call)."""
        from apps.lead.actions import SETS_ASIDE
        from apps.lead.followup_complete import DEAD, FOLLOW_UP, PARK, complete

        body = CompleteFollowUpSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        user = request.user
        if data['next'] == FOLLOW_UP and not can(user, 'lead.add_followup'):
            raise PermissionDenied("You can't add follow-ups.")
        if data['next'] == DEAD and not can(user, 'lead.change_lead'):
            raise PermissionDenied("You can't move leads to Dead leads.")
        sets_aside = data['next'] in PARK or (data.get('action') and data['action'].kind in SETS_ASIDE)
        if sets_aside and not can(user, 'lead.change_lead'):
            raise PermissionDenied("You can't move leads to another tab.")
        followup = self.get_object()
        check_owner(followup, user, 'complete')
        if data['talk_seconds']:
            if not can(user, 'lead.add_leadcall'):
                raise PermissionDenied("You can't log calls.")
            check_counselor(followup.lead, user)
        done = complete(followup, user=user, **data)
        context = self.get_serializer_context()
        return Response({
            'followup': FollowUpSerializer(done.followup, context=context).data,
            'next_followup': FollowUpSerializer(done.next_followup, context=context).data if done.next_followup else None,
            'lead': {
                'id': done.lead.id, 'status': done.lead.status_id,
                'dead_at': done.lead.dead_at, 'parked_as': done.lead.parked_as,
                'is_converted': done.lead.is_converted, 'action': done.lead.action_id,
            },
        })

    @action(detail=True, methods=['post'], url_path='take-over')
    @transaction.atomic
    def take_over(self, request, lead_pk=None, pk=None):
        """Make the follow-up the signed-in user's, so they can complete or move it."""
        followup = self.get_object()
        if followup.assigned_to_id != request.user.pk:
            before = snapshot(followup)
            followup.assigned_to = request.user
            followup.updated_by = request.user
            followup.save(update_fields=['assigned_to', 'updated_by', 'updated_at'])
            record(followup, before, request.user)
        return Response(self.get_serializer(followup).data)

    @transaction.atomic
    def perform_update(self, serializer):
        """Only the follow-up's person changes it; anyone who may edit follow-ups
        can take it over or hand it on. Each change is a history row."""
        followup = serializer.instance
        data = serializer.validated_data
        user = self.request.user
        assignee = data.get('assigned_to', followup.assigned_to)
        if assignee != followup.assigned_to:
            check_assignee(assignee, 'assigned_to')
        changed = [k for k, v in data.items() if k != 'assigned_to' and getattr(followup, k) != v]
        # The person it belongs to, or someone taking it over in the same save.
        if changed and user.pk not in {followup.assigned_to_id, getattr(assignee, 'pk', None)}:
            check_owner(followup, user)
        before = snapshot(followup)
        extra = {}
        # A moved follow-up gets a new reminder (unless one was sent with it).
        when = data.get('scheduled_at')
        if when is not None and when != followup.scheduled_at and 'reminder_at' not in data:
            extra['reminder_at'] = reminder_for(when)
        reminder = extra.get('reminder_at', data.get('reminder_at', followup.reminder_at))
        if reminder != followup.reminder_at:
            extra['reminder_sent'] = False
        record(serializer.save(updated_by=user, **extra), before, user)

    @transaction.atomic
    def perform_destroy(self, instance):
        check_owner(instance, self.request.user, 'delete')
        before = snapshot(instance)
        record(instance, before, self.request.user, deleted=True)
        instance.delete()

    def get_permissions(self):
        if self.action in ('complete', 'take_over'):
            return [IsAuthenticated(), needs('lead.change_followup')()]
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            permission_classes = [IsAuthenticated, IsStaffOrHasPermission]
        else:
            permission_classes = [IsAuthenticated]
        return [p() for p in permission_classes]


class LeadDocumentViewSet(ReadRights, viewsets.ModelViewSet):
    read_perm = 'lead.view_leaddocument'
    serializer_class = LeadDocumentSerializer
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = LeadDocumentFilter
    ordering_fields = ['uploaded_at']
    ordering = ['-uploaded_at']

    def get_queryset(self):
        return LeadDocument.objects.filter(lead_id=self.kwargs['lead_pk']).select_related('uploaded_by')

    def perform_create(self, serializer):
        lead = lead_or_404(self.kwargs['lead_pk'])
        serializer.save(lead=lead, uploaded_by=self.request.user)

    def get_permissions(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            permission_classes = [IsAuthenticated, IsStaffOrHasPermission]
        else:
            permission_classes = [IsAuthenticated]
        return [p() for p in permission_classes]


class LeadContactViewSet(
    ReadRights, mixins.ListModelMixin, mixins.CreateModelMixin, mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet,
):
    """The people at a B2B organization (the lead), in order, all on one page.

    Reading needs the lead read right; adding, editing and removing need the
    lead edit right. Each change goes in the lead's history (apps.lead.contacts).
    """
    read_perm = 'lead.view_lead'
    serializer_class = LeadContactSerializer
    pagination_class = None
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']

    def get_queryset(self):
        return lead_or_404(self.kwargs['lead_pk']).contacts.select_related('created_by')

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsAuthenticated()]
        return [IsAuthenticated(), needs('lead.change_lead')()]

    @transaction.atomic
    def perform_create(self, serializer):
        from apps.lead import contacts

        lead = lead_or_404(self.kwargs['lead_pk'])
        last = LeadContact.objects.filter(lead=lead).aggregate(last=Max('position'))['last']
        contact = serializer.save(
            lead=lead, created_by=self.request.user, position=(last + 1) if last is not None else 0,
        )
        contacts.added(contact, self.request.user)

    @transaction.atomic
    def perform_update(self, serializer):
        from apps.lead import contacts

        before = contacts.snapshot(serializer.instance)
        contacts.edited(serializer.save(), before, self.request.user)

    @transaction.atomic
    def perform_destroy(self, instance):
        from apps.lead import contacts

        contacts.removed(instance, self.request.user)
        instance.delete()


def lead_or_404(lead_pk):
    """The lead in the address, unless it was deleted; else 404."""
    return get_object_or_404(Lead.objects.filter(is_deleted=False), pk=lead_pk)


COUNSELOR_NEEDED = 'counselor_needed'


def check_counselor(lead, user):
    """Only the lead's counselor logs its calls: anyone else assigns themselves first (POST assign-me)."""
    if lead.assigned_counselor_id == user.pk:
        return
    if lead.assigned_counselor_id is None:
        raise ValidationError({'detail': 'Assign yourself as the counselor to log a call.', 'code': COUNSELOR_NEEDED})
    counselor = lead.assigned_counselor.name
    raise ValidationError({
        'detail': f'{counselor} is the counselor. Assign yourself to log a call.',
        'code': COUNSELOR_NEEDED, 'counselor': counselor,
    })


class VoiceNoteViewSet(ReadRights, 
    mixins.ListModelMixin, mixins.CreateModelMixin, mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin, viewsets.GenericViewSet,
):
    """Voice notes on a lead's enquiries. GET {id}/audio/ plays the recording.

    Anyone who can work enquiries records. Only the person who recorded a
    note, or staff, deletes it; the file goes with it.
    """
    read_perm = 'lead.view_voicenote'

    serializer_class = VoiceNoteSerializer
    pagination_class = CustomPagination
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        lead = lead_or_404(self.kwargs['lead_pk'])
        # Call recordings show on their call (calls/{id}/recording/).
        qs = lead.voice_notes.filter(call__isnull=True).select_related('created_by', 'enquiry__course')
        enquiry = self.request.query_params.get('enquiry')
        if enquiry:
            qs = qs.filter(enquiry_id=enquiry)
        return qs

    def get_serializer_context(self):
        return {**super().get_serializer_context(), 'lead_pk': self.kwargs.get('lead_pk')}

    def get_permissions(self):
        if self.action == 'create':
            return [IsAuthenticated(), needs('lead.change_leadcourseinterest')()]
        return [IsAuthenticated()]

    def perform_create(self, serializer):
        from apps.lead import voice_notes

        lead = lead_or_404(self.kwargs['lead_pk'])
        data = serializer.validated_data
        serializer.instance = voice_notes.record(
            data['file'], lead=lead, enquiry=data.get('enquiry'),
            duration_seconds=data.get('duration_seconds', 0), note=data.get('note', ''),
            user=self.request.user,
        )

    def destroy(self, request, *args, **kwargs):
        note = self.get_object()
        if not (request.user.is_staff or note.created_by_id == request.user.id):
            return Response(
                {'detail': 'Only the person who recorded it or an admin can delete a voice note.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        note.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['get'])
    def audio(self, request, lead_pk=None, pk=None):
        from apps.lead import voice_notes

        note = self.get_object()
        try:
            body = voice_notes.read_file(note.file_key)
        except Exception:
            return Response({'detail': 'The recording could not be found.'}, status=status.HTTP_404_NOT_FOUND)
        response = HttpResponse(body, content_type=note.content_type)
        response['Content-Disposition'] = 'inline'
        response['Cache-Control'] = 'private, max-age=3600'
        return response


class TeamsLicenceViewSet(ReadRights, 
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet,
):
    """Teams licences given to students.

    POST gives an account (a ready one, or a Teams email typed in) and emails
    the sign-in. POST {id}/free/ takes it back with a reason, POST
    {id}/send-details/ emails the sign-in again (saved password unless one is
    given), POST {id}/edit/ changes the Teams email, password or coding switch,
    GET {id}/password/ shows the saved password, GET students/ lists students
    in a batch with no licence.
    """
    read_perm = 'lead.view_teamslicence'
    # Only people who give licences see a saved password or the students who need one.
    read_perms = {'password': 'lead.add_teamslicence', 'students': 'lead.add_teamslicence'}

    serializer_class = TeamsLicenceSerializer
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = TeamsLicenceFilter
    search_fields = [
        'account', 'enrollment__lead__full_name', 'enrollment__student__full_name',
        'enrollment__lead__email', 'enrollment__student__email', 'enrollment__student__student_id',
    ]
    ordering_fields = ['assigned_at', 'released_at']
    ordering = ['-assigned_at']

    def get_queryset(self):
        return TeamsLicence.objects.select_related(
            'enrollment__lead', 'enrollment__student', 'enrollment__course',
            'enrollment__current_batch', 'assigned_by', 'released_by',
        )

    def get_permissions(self):
        perms = {
            'create': 'lead.add_teamslicence',
            'free': 'lead.change_teamslicence',
            'send_details': 'lead.add_teamslicence',
            'edit': 'lead.change_teamslicence',
        }
        if self.action in perms:
            return [IsAuthenticated(), needs(perms[self.action])()]
        return [IsAuthenticated()]

    def _reply(self, licence, status_code=200, email=None):
        licence = self.get_queryset().get(pk=licence.pk)
        data = dict(self.get_serializer(licence).data)
        if email is not None:
            data['email'] = {'status': email.status, 'to': email.to_email, 'error': email.error}
        return Response(data, status=status_code)

    def create(self, request, *args, **kwargs):
        from apps.lead.teams import account_for, give_licence, send_details

        body = GiveLicenceSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        with transaction.atomic():
            account = data.get('teams_account') or account_for(data['account_email'], user=request.user)
            licence = give_licence(
                data['enrollment'], teams_account=account, user=request.user,
                password=data.get('password', ''), is_coding=data.get('is_coding'),
            )
        email = None
        if data['send_details']:
            email = send_details(licence, password=data['password'], user=request.user)
        return self._reply(licence, status.HTTP_201_CREATED, email=email)

    @action(detail=True, methods=['post'], url_path='send-details')
    def send_details(self, request, *args, **kwargs):
        from apps.lead.teams import send_details

        body = SendTeamsDetailsSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        licence = self.get_object()
        email = send_details(licence, password=body.validated_data.get('password', ''), user=request.user)
        return self._reply(licence, email=email)

    @action(detail=True, methods=['post'])
    def edit(self, request, *args, **kwargs):
        from apps.lead.teams import change_sign_in

        body = EditLicenceSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        licence = change_sign_in(
            self.get_object(), account_email=data.get('account_email', ''),
            password=data.get('password', ''), is_coding=data.get('is_coding'), user=request.user,
        )
        return self._reply(licence)

    @action(detail=True, methods=['get'])
    def password(self, request, *args, **kwargs):
        return Response({'password': self.get_object().password})

    @action(detail=False, methods=['get'])
    def students(self, request):
        from apps.lead.teams import students_without_licence

        return Response(students_without_licence(request.query_params.get('search', '')))

    @action(detail=True, methods=['post'])
    def free(self, request, *args, **kwargs):
        from apps.lead.teams import free_licence

        body = ReasonSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        licence = free_licence(self.get_object(), reason=body.validated_data['reason'], user=request.user)
        return self._reply(licence)

    @action(detail=False, methods=['get'])
    def summary(self, request):
        from apps.lead.teams import summary

        return Response(summary())


class TeamsAccountViewSet(ReadRights, viewsets.ViewSet):
    """The Teams accounts the institute owns, each with its state.

    GET lists them (?state=, ?search=). POST {emails} adds accounts. POST
    {id}/retire/ with a reason stops counting one; {id}/restore/ undoes it.
    """
    read_perm = 'lead.view_teamsaccount'

    def get_permissions(self):
        perms = {
            'create': 'lead.add_teamsaccount',
            'retire': 'lead.change_teamsaccount',
            'restore': 'lead.change_teamsaccount',
        }
        if self.action in perms:
            return [IsAuthenticated(), needs(perms[self.action])()]
        return [IsAuthenticated()]

    def _account(self, pk):
        from apps.lead.teams import visible_accounts

        return get_object_or_404(visible_accounts(), pk=pk)

    def _row(self, account):
        from apps.lead.teams import account_row, visible_accounts

        return account_row(visible_accounts().get(pk=account.pk))

    def list(self, request):
        from apps.lead.teams import account_rows

        rows = account_rows()
        state = request.query_params.get('state')
        if state:
            rows = [r for r in rows if r['state'] == state]
        search = (request.query_params.get('search') or '').strip().lower()
        if search:
            def hit(row):
                licence = row['licence'] or {}
                text = ' '.join(str(v or '') for v in (
                    row['email'], licence.get('name'), licence.get('student_id'),
                    licence.get('email'), licence.get('course_name'), licence.get('batch_name'),
                ))
                return search in text.lower()

            rows = [r for r in rows if hit(r)]
        return Response(rows)

    def create(self, request):
        from apps.lead.teams import add_accounts

        body = AddTeamsAccountsSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        added, existing = add_accounts(body.validated_data['emails'], user=request.user)
        return Response({'added': added, 'existing': existing}, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def retire(self, request, pk=None):
        from apps.lead.teams import retire_account

        body = ReasonSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        account = retire_account(self._account(pk), reason=body.validated_data['reason'], user=request.user)
        return Response(self._row(account))

    @action(detail=True, methods=['post'])
    def restore(self, request, pk=None):
        from apps.lead.teams import restore_account

        account = restore_account(self._account(pk))
        return Response(self._row(account))

    @action(detail=False, methods=['get'])
    def summary(self, request):
        from apps.lead.teams import summary

        return Response(summary())
