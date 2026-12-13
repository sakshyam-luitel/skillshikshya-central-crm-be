"""Serializers of B2B: mentors, visits, trainings, payments received, mentor costs and expenses."""
from decimal import Decimal

from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from apps.account.models import User
from apps.lead import b2b_money
from apps.lead.models import (
    Expense, Lead, LeadContact, Mentor, MentorCost, PaymentAccount, Training, TrainingPayment, Visit,
)
from apps.workspace.access import open_workspace_ids
from apps.workspace.context import current_workspace_id


def _strip(value):
    return (value or '').strip()


def _required_name(value):
    value = _strip(value)
    if not value:
        raise ValidationError('Enter a name.')
    return value


def check_person(user, field, workspace_id):
    """A team member, rider or owner: an active user who can open the workspace."""
    if user is None:
        return
    if not user.is_active:
        raise ValidationError({field: [f'{user.name} is not an active user.']})
    if workspace_id not in open_workspace_ids(user):
        raise ValidationError({field: [f'{user.name} cannot open this workspace.']})


def check_same_lead(row, lead, field, what):
    if row is not None and row.lead_id != lead.pk:
        raise ValidationError({field: [f'This {what} is not of this organization.']})


class CreateOnly:
    """`create_only` fields are taken when the row is made and ignored after."""

    create_only = ()

    def validate(self, attrs):
        if self.instance is not None:
            for name in self.create_only:
                attrs.pop(name, None)
        return super().validate(attrs)


# ------------------------------------------------------------------- mentors


class MentorSerializer(serializers.ModelSerializer):
    user = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), allow_null=True, required=False)
    user_name = serializers.CharField(source='user.name', read_only=True, default=None)
    costs_count = serializers.IntegerField(read_only=True, default=0)
    paid_total = serializers.SerializerMethodField()
    to_pay_total = serializers.SerializerMethodField()

    class Meta:
        model = Mentor
        fields = [
            'id', 'name', 'phone', 'email', 'courses', 'in_house', 'user', 'user_name', 'hourly_rate',
            'notes', 'is_active', 'created_at', 'costs_count', 'paid_total', 'to_pay_total',
        ]
        read_only_fields = ['created_at']

    def validate_name(self, value):
        return _required_name(value)

    def validate_hourly_rate(self, value):
        if value is not None and value < 0:
            raise ValidationError("The rate can't be below 0.")
        return value

    def validate_user(self, value):
        if value is not None and not value.is_active:
            raise ValidationError(f'{value.name} is not an active user.')
        return value

    def get_paid_total(self, obj):
        return b2b_money.text(getattr(obj, 'paid_total', None))

    def get_to_pay_total(self, obj):
        return b2b_money.text(getattr(obj, 'to_pay_total', None))


# -------------------------------------------------------------------- visits


class VisitSerializer(CreateOnly, serializers.ModelSerializer):
    create_only = ('lead',)

    lead = serializers.PrimaryKeyRelatedField(queryset=Lead.objects.filter(is_deleted=False))
    lead_name = serializers.CharField(source='lead.display_name', read_only=True)
    lead_sector_name = serializers.CharField(source='lead.sector.name', read_only=True, default=None)
    contact = serializers.PrimaryKeyRelatedField(
        queryset=LeadContact.objects.all(), allow_null=True, required=False,
    )
    contact_name = serializers.CharField(source='contact.name', read_only=True, default=None)
    team = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), many=True, required=False)
    team_names = serializers.SerializerMethodField()
    riders = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), many=True, required=False)
    rider_names = serializers.SerializerMethodField()
    training = serializers.PrimaryKeyRelatedField(
        queryset=Training.objects.all(), allow_null=True, required=False,
    )
    training_title = serializers.CharField(source='training.title', read_only=True, default=None)
    # Expenses linked to the visit (a rider's fuel...).
    expense_total = serializers.SerializerMethodField()
    created_by_name = serializers.CharField(source='created_by.name', read_only=True, default=None)

    class Meta:
        model = Visit
        fields = [
            'id', 'lead', 'lead_name', 'lead_sector_name', 'date', 'kind', 'mode', 'contact', 'contact_name',
            'met', 'notes', 'team', 'team_names', 'riders', 'rider_names', 'training', 'training_title',
            'expense_total', 'created_by_name', 'created_at',
        ]
        read_only_fields = ['created_at']

    def validate_met(self, value):
        return _strip(value)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        lead = attrs.get('lead') or getattr(self.instance, 'lead', None)
        check_same_lead(attrs.get('contact'), lead, 'contact', 'contact person')
        check_same_lead(attrs.get('training'), lead, 'training', 'training')
        for field in ('team', 'riders'):
            for user in attrs.get(field) or []:
                check_person(user, field, lead.workspace_id)
        return attrs

    def get_team_names(self, obj):
        return sorted(u.name for u in obj.team.all())

    def get_rider_names(self, obj):
        return sorted(u.name for u in obj.riders.all())

    def get_expense_total(self, obj):
        return b2b_money.text(sum((e.amount for e in obj.expenses.all()), Decimal('0')))


# ----------------------------------------------------------------- trainings


MONEY_FIELDS = [
    'taxable', 'vat_amount', 'total', 'tds_expected', 'received', 'tds_deducted', 'settled', 'due',
    'mentor_cost', 'mentor_paid', 'mentor_to_pay', 'in_house_estimate', 'expenses', 'expenses_to_pay', 'margin',
]


class TrainingSerializer(CreateOnly, serializers.ModelSerializer):
    """A training sold to an organization. The money fields are worked out
    (apps.lead.b2b_money) and sent as strings with 2 decimals."""

    create_only = ('lead',)

    lead = serializers.PrimaryKeyRelatedField(queryset=Lead.objects.filter(is_deleted=False))
    lead_name = serializers.CharField(source='lead.display_name', read_only=True)
    contact = serializers.PrimaryKeyRelatedField(
        queryset=LeadContact.objects.all(), allow_null=True, required=False,
    )
    contact_name = serializers.CharField(source='contact.name', read_only=True, default=None)
    owner = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), allow_null=True, required=False)
    owner_name = serializers.CharField(source='owner.name', read_only=True, default=None)
    created_by_name = serializers.CharField(source='created_by.name', read_only=True, default=None)

    class Meta:
        model = Training
        fields = [
            'id', 'lead', 'lead_name', 'title', 'hours', 'days', 'amount', 'vat', 'tds_percent', 'status',
            'start_date', 'end_date', 'contact', 'contact_name', 'owner', 'owner_name', 'notes',
            'created_by_name', 'created_at',
        ]
        read_only_fields = ['created_at']

    def validate_title(self, value):
        value = _strip(value)
        if not value:
            raise ValidationError('Enter what the training is.')
        return value

    def validate_amount(self, value):
        if value is not None and value < 0:
            raise ValidationError("The amount can't be below 0.")
        return value

    def validate_hours(self, value):
        if value is not None and value < 0:
            raise ValidationError("Hours can't be below 0.")
        return value

    def validate_tds_percent(self, value):
        if value is not None and not (0 <= value <= 100):
            raise ValidationError('TDS is a percent from 0 to 100.')
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        lead = attrs.get('lead') or getattr(self.instance, 'lead', None)
        check_same_lead(attrs.get('contact'), lead, 'contact', 'contact person')
        if 'owner' in attrs:
            check_person(attrs['owner'], 'owner', lead.workspace_id)
        start = attrs.get('start_date', getattr(self.instance, 'start_date', None))
        end = attrs.get('end_date', getattr(self.instance, 'end_date', None))
        if start and end and end < start:
            raise ValidationError({'end_date': ["The end date can't be before the start date."]})
        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        sums = b2b_money.training_money(instance)
        for key in MONEY_FIELDS:
            data[key] = b2b_money.text(sums[key])
        data['visits_count'] = getattr(instance, 'visits_count', None)
        if data['visits_count'] is None:
            data['visits_count'] = instance.visits.count()
        data['payments_count'] = len(instance.payments.all())
        # In the order they were added.
        names = []
        for cost in sorted(instance.mentor_costs.all(), key=lambda c: (c.created_at, c.pk)):
            if cost.mentor.name not in names:
                names.append(cost.mentor.name)
        data['mentor_names'] = names
        return data


class TrainingPaymentSerializer(serializers.ModelSerializer):
    account = serializers.PrimaryKeyRelatedField(
        queryset=PaymentAccount.objects.all(), allow_null=True, required=False,
    )
    account_name = serializers.CharField(source='account.name', read_only=True, default=None)
    created_by_name = serializers.CharField(source='created_by.name', read_only=True, default=None)

    class Meta:
        model = TrainingPayment
        fields = [
            'id', 'date', 'amount', 'tds', 'account', 'account_name', 'reference', 'note',
            'created_by_name', 'created_at',
        ]
        read_only_fields = ['created_at']

    def validate_amount(self, value):
        if value is None or value <= 0:
            raise ValidationError('Enter the amount received.')
        return value

    def validate_tds(self, value):
        if value is not None and value < 0:
            raise ValidationError("TDS can't be below 0.")
        return value or Decimal('0')

    def validate_reference(self, value):
        return _strip(value)


class MentorCostSerializer(CreateOnly, serializers.ModelSerializer):
    """What a mentor costs for a training. estimate, payable and cost are worked
    out (apps.lead.b2b_money). in_house starts as the mentor's."""

    create_only = ('training',)

    training = serializers.PrimaryKeyRelatedField(queryset=Training.objects.filter(lead__is_deleted=False))
    training_title = serializers.CharField(source='training.title', read_only=True)
    lead = serializers.IntegerField(source='training.lead_id', read_only=True)
    lead_name = serializers.CharField(source='training.lead.display_name', read_only=True)
    mentor = serializers.PrimaryKeyRelatedField(queryset=Mentor.objects.all())
    mentor_name = serializers.CharField(source='mentor.name', read_only=True)
    in_house = serializers.BooleanField(required=False)

    class Meta:
        model = MentorCost
        fields = [
            'id', 'training', 'training_title', 'lead', 'lead_name', 'mentor', 'mentor_name', 'topic',
            'hours', 'in_house', 'amount', 'fuel', 'status', 'paid_on', 'note', 'created_at',
        ]
        read_only_fields = ['created_at']

    def validate_topic(self, value):
        return _strip(value)

    def validate_amount(self, value):
        if value is not None and value < 0:
            raise ValidationError("The amount can't be below 0.")
        return value

    def validate_fuel(self, value):
        if value is not None and value < 0:
            raise ValidationError("Fuel can't be below 0.")
        return value or Decimal('0')

    def validate_hours(self, value):
        if value is not None and value < 0:
            raise ValidationError("Hours can't be below 0.")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if self.instance is None and 'in_house' not in attrs:
            attrs['in_house'] = attrs['mentor'].in_house
        status = attrs.get('status', getattr(self.instance, 'status', MentorCost.Status.TO_PAY))
        paid_on = attrs['paid_on'] if 'paid_on' in attrs else getattr(self.instance, 'paid_on', None)
        if status == MentorCost.Status.PAID and paid_on is None:
            attrs['paid_on'] = timezone.localdate()
        elif status == MentorCost.Status.TO_PAY and 'status' in attrs and 'paid_on' not in attrs:
            # Back to "to pay": it wasn't paid on that day after all.
            attrs['paid_on'] = None
        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        estimate, payable, cost = b2b_money.cost_parts(instance)
        data['estimate'] = b2b_money.text(estimate)
        data['payable'] = b2b_money.text(payable)
        data['cost'] = b2b_money.text(cost)
        return data


# ------------------------------------------------------------------ expenses


class ExpenseSerializer(serializers.ModelSerializer):
    """Money spent. On a training or a visit, the organization is theirs; all
    three must agree. Paid with no day: paid on the expense's date. Back to
    "to pay": no paid day."""

    lead = serializers.PrimaryKeyRelatedField(
        queryset=Lead.objects.filter(is_deleted=False), allow_null=True, required=False,
    )
    lead_name = serializers.CharField(source='lead.display_name', read_only=True, default=None)
    training = serializers.PrimaryKeyRelatedField(
        queryset=Training.objects.filter(lead__is_deleted=False), allow_null=True, required=False,
    )
    training_title = serializers.CharField(source='training.title', read_only=True, default=None)
    visit = serializers.PrimaryKeyRelatedField(
        queryset=Visit.objects.filter(lead__is_deleted=False), allow_null=True, required=False,
    )
    visit_date = serializers.DateField(source='visit.date', read_only=True, default=None)
    spent_by = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), allow_null=True, required=False)
    spent_by_name = serializers.CharField(source='spent_by.name', read_only=True, default=None)
    account = serializers.PrimaryKeyRelatedField(
        queryset=PaymentAccount.objects.all(), allow_null=True, required=False,
    )
    account_name = serializers.CharField(source='account.name', read_only=True, default=None)
    category_label = serializers.CharField(source='get_category_display', read_only=True)
    # Blank reaches validate_title, for its own message.
    title = serializers.CharField(max_length=255, allow_blank=True)
    created_by_name = serializers.CharField(source='created_by.name', read_only=True, default=None)

    class Meta:
        model = Expense
        fields = [
            'id', 'date', 'category', 'category_label', 'title', 'amount', 'lead', 'lead_name',
            'training', 'training_title', 'visit', 'visit_date', 'vendor', 'spent_by', 'spent_by_name',
            'status', 'paid_on', 'account', 'account_name', 'note', 'created_by_name', 'created_at',
        ]
        read_only_fields = ['created_at']

    def validate_title(self, value):
        value = _strip(value)
        if not value:
            raise ValidationError('Enter what it was for.')
        return value

    def validate_amount(self, value):
        if value is None or value <= 0:
            raise ValidationError('Enter the amount.')
        return value

    def validate_vendor(self, value):
        return _strip(value)

    def _final(self, attrs, name):
        return attrs[name] if name in attrs else getattr(self.instance, name, None)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        lead = self._final(attrs, 'lead')
        training = self._final(attrs, 'training')
        visit = self._final(attrs, 'visit')
        # The organization is the training's, else the visit's, when not given.
        for row in (training, visit):
            if lead is None and row is not None:
                lead = row.lead
        if lead is not None:
            check_same_lead(training, lead, 'training', 'training')
            check_same_lead(visit, lead, 'visit', 'visit')
        attrs['lead'] = lead
        if 'spent_by' in attrs:
            check_person(attrs['spent_by'], 'spent_by', lead.workspace_id if lead else current_workspace_id())
        status = self._final(attrs, 'status') or Expense.Status.PAID
        if status == Expense.Status.PAID:
            if self._final(attrs, 'paid_on') is None:
                attrs['paid_on'] = self._final(attrs, 'date')
        else:
            attrs['paid_on'] = None
        return attrs

