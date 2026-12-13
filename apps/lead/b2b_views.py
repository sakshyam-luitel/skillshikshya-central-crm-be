"""B2B: mentors, visits, trainings, payments received, mentor costs, expenses
and the money summary.

Every list leaves out rows of organizations in the recycle bin. Each change to
a visit, training, payment or expense goes in the organization's history
(apps.lead.b2b_history), so the timeline shows who did what.
"""
import re
from datetime import date as Date, timedelta

import django_filters
from django.db import transaction
from django.db.models import Count, DecimalField, F, Prefetch, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncDate
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter
from rest_framework.permissions import SAFE_METHODS, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.global_config.pagination import CustomPagination
from apps.global_config.permissions import IsStaffOrHasPermission, ReadRights, needs
from apps.global_config.search import SearchFilter
from apps.lead import b2b_history, b2b_money
from apps.lead.b2b_serializers import (
    ExpenseSerializer, MentorCostSerializer, MentorSerializer, TrainingPaymentSerializer, TrainingSerializer,
    VisitSerializer,
)
from apps.lead.models import Expense, Mentor, MentorCost, Training, TrainingPayment, Visit

MONTH = re.compile(r'^(\d{4})-(\d{2})$')
MONEY = DecimalField(max_digits=14, decimal_places=2)


def _payable(prefix=''):
    """A mentor cost's fee plus fuel, as an expression."""
    return Coalesce(F(f'{prefix}amount'), Value(0), output_field=MONEY) + F(f'{prefix}fuel')


class B2BViewSet(ReadRights, viewsets.ModelViewSet):
    """Reads need read_perm; adding, editing and deleting need the model's
    add / change / delete right (IsStaffOrHasPermission). No PUT: edits are PATCH."""

    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsStaffOrHasPermission()]


# ------------------------------------------------------------------- mentors


class MentorViewSet(B2BViewSet):
    """The people who teach trainings. One with payments can be switched off, not deleted."""

    read_perm = 'lead.view_mentor'
    queryset = Mentor.objects.all()
    serializer_class = MentorSerializer
    filterset_fields = ['is_active', 'in_house']
    search_fields = ['name', 'phone', 'email', 'courses']
    ordering_fields = ['name', 'created_at']
    ordering = ['name', 'id']

    def get_queryset(self):
        paid = Q(costs__status=MentorCost.Status.PAID)
        return Mentor.objects.select_related('user').annotate(
            costs_count=Count('costs', distinct=True),
            paid_total=Coalesce(Sum(_payable('costs__'), filter=paid), Value(0), output_field=MONEY),
            to_pay_total=Coalesce(
                Sum(_payable('costs__'), filter=Q(costs__status=MentorCost.Status.TO_PAY)), Value(0), output_field=MONEY,
            ),
        )

    def perform_destroy(self, instance):
        used = MentorCost._base_manager.filter(mentor=instance).count()
        if used:
            what = '1 payment' if used == 1 else f'{used} payments'
            raise ValidationError({'detail': f'This mentor has {what}. Switch them off instead.'})
        instance.delete()


# -------------------------------------------------------------------- visits


class MonthFilter(django_filters.CharFilter):
    """?month=YYYY-MM on a date field; anything else matches nothing."""

    def filter(self, qs, value):
        if not value:
            return qs
        found = MONTH.match(value.strip())
        if not found or not 1 <= int(found.group(2)) <= 12:
            return qs.none()
        return qs.filter(**{f'{self.field_name}__year': int(found.group(1)), f'{self.field_name}__month': int(found.group(2))})


class VisitFilter(django_filters.FilterSet):
    date__gte = django_filters.DateFilter(field_name='date', lookup_expr='gte')
    date__lte = django_filters.DateFilter(field_name='date', lookup_expr='lte')
    month = MonthFilter(field_name='date')
    # The visits this user went on.
    team = django_filters.NumberFilter(method='filter_team')
    sector = django_filters.NumberFilter(field_name='lead__sector')

    class Meta:
        model = Visit
        fields = ['lead', 'kind', 'mode', 'training']

    def filter_team(self, qs, name, value):
        return qs.filter(team=value).distinct() if value is not None else qs


class VisitViewSet(B2BViewSet):
    """Visits to B2B organizations, newest first. /summary/ counts them with the same filters."""

    read_perm = 'lead.view_visit'
    queryset = Visit.objects.all()
    serializer_class = VisitSerializer
    filterset_class = VisitFilter
    search_fields = ['lead__full_name', 'met', 'notes', 'contact__name']
    ordering_fields = ['date', 'created_at']
    ordering = ['-date', '-id']

    def get_queryset(self):
        return Visit.objects.filter(lead__is_deleted=False).select_related(
            'lead__sector', 'contact', 'training', 'created_by',
        ).prefetch_related('team', 'riders', 'expenses')

    @transaction.atomic
    def perform_create(self, serializer):
        b2b_history.added('visit', serializer.save(created_by=self.request.user), self.request.user)

    @transaction.atomic
    def perform_update(self, serializer):
        before = b2b_history.snapshot('visit', serializer.instance)
        b2b_history.edited('visit', serializer.save(), before, self.request.user)

    @transaction.atomic
    def perform_destroy(self, instance):
        b2b_history.removed('visit', instance, self.request.user)
        instance.delete()

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """{total, by_kind, by_mode, by_team, rides} of the visits the list's filters pick."""
        visits = self.filter_queryset(self.get_queryset())
        by_kind = dict.fromkeys(Visit.Kind.values, 0)
        by_mode = dict.fromkeys(Visit.Mode.values, 0)
        team, rides = {}, {}
        total = 0
        for v in visits:
            total += 1
            by_kind[v.kind] = by_kind.get(v.kind, 0) + 1
            by_mode[v.mode] = by_mode.get(v.mode, 0) + 1
            for counts, people in ((team, v.team.all()), (rides, v.riders.all())):
                for u in people:
                    row = counts.setdefault(u.pk, {'user': u.pk, 'name': u.name, 'count': 0})
                    row['count'] += 1

        def ranked(counts):
            return sorted(counts.values(), key=lambda r: (-r['count'], r['name']))

        return Response({
            'total': total, 'by_kind': by_kind, 'by_mode': by_mode,
            'by_team': ranked(team), 'rides': ranked(rides),
        })


# ----------------------------------------------------------------- trainings


def _trainings():
    """Trainings with what their money needs: payments, expenses and mentor costs (with mentors)."""
    return Training.objects.filter(lead__is_deleted=False).select_related(
        'lead', 'contact', 'owner', 'created_by',
    ).prefetch_related(
        'payments', 'expenses', Prefetch('mentor_costs', queryset=MentorCost.objects.select_related('mentor')),
    ).annotate(
        visits_count=Count('visits', distinct=True),
        # The day a training counts on: its end, else its start, else when it was added.
        on_date=Coalesce('end_date', 'start_date', TruncDate('created_at')),
    )


class TrainingFilter(django_filters.FilterSet):
    status__in = django_filters.BaseInFilter(field_name='status')
    date__gte = django_filters.DateFilter(field_name='on_date', lookup_expr='gte')
    date__lte = django_filters.DateFilter(field_name='on_date', lookup_expr='lte')

    class Meta:
        model = Training
        fields = ['lead', 'status', 'owner']


class TrainingViewSet(B2BViewSet):
    """Trainings sold to B2B organizations, newest first, with their money worked
    out. /summary/ adds them up with the same filters (cancelled ones left out
    of the money). A training with payments can't be deleted."""

    read_perm = 'lead.view_training'
    queryset = Training.objects.all()
    serializer_class = TrainingSerializer
    filterset_class = TrainingFilter
    search_fields = ['title', 'lead__full_name']
    ordering_fields = ['created_at', 'start_date', 'end_date', 'amount', 'on_date']
    ordering = ['-created_at', '-id']

    def get_queryset(self):
        return _trainings()

    def _fresh(self, training):
        return _trainings().get(pk=training.pk)

    @transaction.atomic
    def perform_create(self, serializer):
        training = serializer.save(created_by=self.request.user)
        b2b_history.added('training', training, self.request.user)
        serializer.instance = self._fresh(training)

    @transaction.atomic
    def perform_update(self, serializer):
        before = b2b_history.snapshot('training', serializer.instance)
        training = serializer.save()
        b2b_history.edited('training', training, before, self.request.user)
        serializer.instance = self._fresh(training)

    @transaction.atomic
    def perform_destroy(self, instance):
        if TrainingPayment._base_manager.filter(training=instance).exists():
            raise ValidationError({'detail': 'This training has payments. Remove them first.'})
        b2b_history.removed('training', instance, self.request.user)
        instance.delete()

    @action(detail=False, methods=['get'])
    def summary(self, request):
        trainings = self.filter_queryset(self.get_queryset())
        return Response(b2b_money.trainings_summary(trainings, Training.Status.values))


def training_or_404(training_pk):
    """The training in the address, unless its organization is in the recycle bin."""
    return get_object_or_404(Training.objects.filter(lead__is_deleted=False).select_related('lead'), pk=training_pk)


class TrainingPaymentViewSet(
    ReadRights, mixins.ListModelMixin, mixins.CreateModelMixin, mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet,
):
    """Money received for a training, oldest first, all on one page. Reading
    needs the training read right; writing the training edit right."""

    read_perm = 'lead.view_training'
    serializer_class = TrainingPaymentSerializer
    pagination_class = None
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']

    def get_queryset(self):
        return training_or_404(self.kwargs['training_pk']).payments.select_related(
            'account', 'created_by', 'training',
        )

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsAuthenticated()]
        return [IsAuthenticated(), needs('lead.change_training')()]

    @transaction.atomic
    def perform_create(self, serializer):
        training = training_or_404(self.kwargs['training_pk'])
        payment = serializer.save(training=training, created_by=self.request.user)
        b2b_history.added('payment', payment, self.request.user)

    @transaction.atomic
    def perform_update(self, serializer):
        before = b2b_history.snapshot('payment', serializer.instance)
        b2b_history.edited('payment', serializer.save(), before, self.request.user)

    @transaction.atomic
    def perform_destroy(self, instance):
        b2b_history.removed('payment', instance, self.request.user)
        instance.delete()


# -------------------------------------------------------------- mentor costs


class MentorCostFilter(django_filters.FilterSet):
    lead = django_filters.NumberFilter(field_name='training__lead')
    date__gte = django_filters.DateFilter(field_name='on_date', lookup_expr='gte')
    date__lte = django_filters.DateFilter(field_name='on_date', lookup_expr='lte')

    class Meta:
        model = MentorCost
        fields = ['training', 'mentor', 'status', 'in_house']


class MentorCostViewSet(B2BViewSet):
    """What mentors cost, per training, newest first. Reading needs the training
    read right; writing the training edit right. /summary/ adds them up."""

    read_perm = 'lead.view_training'
    queryset = MentorCost.objects.all()
    serializer_class = MentorCostSerializer
    filterset_class = MentorCostFilter
    search_fields = ['mentor__name', 'topic', 'training__title', 'training__lead__full_name']
    ordering_fields = ['created_at', 'paid_on', 'on_date']
    ordering = ['-created_at', '-id']

    def get_queryset(self):
        return MentorCost.objects.filter(training__lead__is_deleted=False).select_related(
            'training__lead', 'mentor',
        ).annotate(on_date=Coalesce('paid_on', TruncDate('created_at')))

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsAuthenticated()]
        return [IsAuthenticated(), needs('lead.change_training')()]

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @action(detail=False, methods=['get'])
    def summary(self, request):
        return Response(b2b_money.costs_summary(self.filter_queryset(self.get_queryset())))


# ------------------------------------------------------------------ expenses


class ExpenseSummaryFilter(django_filters.FilterSet):
    month = MonthFilter(field_name='date')
    from_date = django_filters.DateFilter(field_name='date', lookup_expr='gte')
    to_date = django_filters.DateFilter(field_name='date', lookup_expr='lte')

    class Meta:
        model = Expense
        fields = ['category', 'lead', 'training', 'visit', 'spent_by']


class ExpenseFilter(ExpenseSummaryFilter):
    class Meta(ExpenseSummaryFilter.Meta):
        fields = [*ExpenseSummaryFilter.Meta.fields, 'status']


def _expenses():
    """Expenses, leaving out those of organizations in the recycle bin."""
    return Expense.objects.filter(Q(lead__isnull=True) | Q(lead__is_deleted=False))


class ExpenseViewSet(B2BViewSet):
    """Money spent, newest first: on an organization, a training, a visit, or
    none. /summary/ adds them up with the same filters, status left out."""

    read_perm = 'lead.view_expense'
    queryset = Expense.objects.all()
    serializer_class = ExpenseSerializer
    search_fields = ['title', 'vendor', 'note', 'lead__full_name']
    ordering_fields = ['date', 'amount', 'created_at', 'paid_on']
    ordering = ['-date', '-id']

    def get_queryset(self):
        return _expenses().select_related('lead', 'training', 'visit', 'spent_by', 'account', 'created_by')

    @transaction.atomic
    def perform_create(self, serializer):
        b2b_history.added('expense', serializer.save(created_by=self.request.user), self.request.user)

    @transaction.atomic
    def perform_update(self, serializer):
        before = b2b_history.snapshot('expense', serializer.instance)
        b2b_history.edited('expense', serializer.save(), before, self.request.user)

    @transaction.atomic
    def perform_destroy(self, instance):
        b2b_history.removed('expense', instance, self.request.user)
        instance.delete()

    @property
    def filterset_class(self):
        # The summary counts both statuses, so the chips can show each.
        return ExpenseSummaryFilter if self.action == 'summary' else ExpenseFilter

    @action(detail=False, methods=['get'])
    def summary(self, request):
        expenses = self.filter_queryset(self.get_queryset())
        return Response(b2b_money.expenses_summary(expenses, Expense.Category.values))


# --------------------------------------------------------------------- money


def _day(value, field):
    try:
        return Date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError({field: ['Use YYYY-MM-DD.']})


def _period(params):
    """(start, end, last_month) from ?month=YYYY-MM or ?from_date / ?to_date; none: all time."""
    today = timezone.localdate()
    month = (params.get('month') or '').strip()
    if month:
        found = MONTH.match(month)
        if not found or not 1 <= int(found.group(2)) <= 12:
            raise ValidationError({'month': ['Use YYYY-MM.']})
        start = Date(int(found.group(1)), int(found.group(2)), 1)
        return start, b2b_money._add_months(start, 1) - timedelta(days=1), start
    start = _day(params['from_date'], 'from_date') if params.get('from_date') else None
    end = _day(params['to_date'], 'to_date') if params.get('to_date') else None
    if start and end and end < start:
        raise ValidationError({'to_date': ["The end can't be before the start."]})
    return start, end, (end or today).replace(day=1)


class MoneySummaryView(ReadRights, APIView):
    """GET /api/money/summary/: B2B money in and out for ?month=YYYY-MM (or
    ?from_date / ?to_date, or all time), what is still owed, and 12 months."""

    read_perm = 'lead.view_training'
    permission_classes = [IsAuthenticated]

    def get(self, request):
        start, end, last_month = _period(request.query_params)
        payments = TrainingPayment.objects.filter(training__lead__is_deleted=False)
        costs = MentorCost.objects.filter(training__lead__is_deleted=False).select_related('mentor')
        return Response(b2b_money.money_summary(
            start, end, last_month,
            trainings=_trainings(), payments=payments, costs=costs, expenses=_expenses(),
            categories=Expense.Category.values,
        ))

