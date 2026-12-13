from django.urls import path, include
from rest_framework.routers import DefaultRouter
from apps.lead.counseling_views import (
    counseling_booking_types, counseling_bookings, counseling_calendar, counseling_summary,
)
from apps.lead.new_leads_views import got_it, my_new_leads
from apps.lead import email_setup
from apps.lead.views import (
    LearningModeViewSet, InstitutionViewSet,
    ProvinceViewSet, CityViewSet,
    LeadSourceViewSet, CampaignViewSet, LeadStatusViewSet,
    LeadPriorityViewSet, LeadTagViewSet, LeadViewSet, PaymentAccountViewSet, LeadActionViewSet,
    LeadCourseInterestViewSet, EnrollmentViewSet, PaymentViewSet, EnrollmentHistoryViewSet,
    AdjustmentViewSet, EnrollmentReminderViewSet, TeamsLicenceViewSet, TeamsAccountViewSet,
    GlobalCallViewSet,
    LeadCallViewSet, LeadActivityViewSet, FollowUpViewSet, LeadDocumentViewSet, VoiceNoteViewSet,
    NotificationViewSet, EmailTemplateViewSet, SectorViewSet, LeadContactViewSet,
    GlobalFollowUpViewSet, GlobalEnrollmentViewSet, GlobalPaymentViewSet,
    GlobalCallViewSet,
)

from apps.lead.export_views import LeadExportViewSet
from apps.lead.b2b_views import (
    ExpenseViewSet, MentorCostViewSet, MentorViewSet, MoneySummaryView, TrainingPaymentViewSet, TrainingViewSet,
    VisitViewSet,
)

router = DefaultRouter()
router.register(r'learning-modes', LearningModeViewSet)
router.register(r'institutions', InstitutionViewSet)
router.register(r'provinces', ProvinceViewSet)
router.register(r'cities', CityViewSet)
router.register(r'lead-sources', LeadSourceViewSet)
router.register(r'campaigns', CampaignViewSet)
router.register(r'lead-statuses', LeadStatusViewSet)
router.register(r'lead-priorities', LeadPriorityViewSet)
router.register(r'lead-tags', LeadTagViewSet)
router.register(r'lead-actions', LeadActionViewSet)
router.register(r'sectors', SectorViewSet)
router.register(r'payment-accounts', PaymentAccountViewSet)
router.register(r'notifications', NotificationViewSet)
router.register(r'email-templates', EmailTemplateViewSet)
router.register(r'leads', LeadViewSet)
router.register(r'followups', GlobalFollowUpViewSet)
router.register(r'enrollments', GlobalEnrollmentViewSet)
router.register(r'payments', GlobalPaymentViewSet)
router.register(r'calls', GlobalCallViewSet)
router.register(r'teams-licences', TeamsLicenceViewSet, basename='teams-licence')
router.register(r'teams-accounts', TeamsAccountViewSet, basename='teams-account')
router.register(r'lead-exports', LeadExportViewSet, basename='lead-export')
router.register(r'mentors', MentorViewSet)
router.register(r'visits', VisitViewSet)
router.register(r'trainings', TrainingViewSet)
router.register(r'mentor-costs', MentorCostViewSet)
router.register(r'expenses', ExpenseViewSet)

lead_router = DefaultRouter()
lead_router.register(r'calls', LeadCallViewSet, basename='lead-call')
lead_router.register(r'activities', LeadActivityViewSet, basename='lead-activity')
lead_router.register(r'followups', FollowUpViewSet, basename='lead-followup')
lead_router.register(r'documents', LeadDocumentViewSet, basename='lead-document')
lead_router.register(r'voice-notes', VoiceNoteViewSet, basename='lead-voice-note')
lead_router.register(r'course-interests', LeadCourseInterestViewSet, basename='lead-course-interest')
lead_router.register(r'enrollments', EnrollmentViewSet, basename='lead-enrollment')
lead_router.register(r'contacts', LeadContactViewSet, basename='lead-contact')

training_router = DefaultRouter()
training_router.register(r'payments', TrainingPaymentViewSet, basename='training-payment')

enrollment_router = DefaultRouter()
enrollment_router.register(r'payments', PaymentViewSet, basename='enrollment-payment')
enrollment_router.register(r'history', EnrollmentHistoryViewSet, basename='enrollment-history')
enrollment_router.register(r'adjustments', AdjustmentViewSet, basename='enrollment-adjustment')
enrollment_router.register(r'reminders', EnrollmentReminderViewSet, basename='enrollment-reminder')

urlpatterns = [
    path('money/summary/', MoneySummaryView.as_view(), name='money-summary'),
    path('my-new-leads/', my_new_leads, name='my-new-leads'),
    path('my-new-leads/got-it/', got_it, name='my-new-leads-got-it'),
    path('online-counseling/', counseling_summary, name='online-counseling'),
    path('online-counseling/bookings/', counseling_bookings, name='online-counseling-bookings'),
    path('online-counseling/calendar/', counseling_calendar, name='online-counseling-calendar'),
    path('online-counseling/booking-types/', counseling_booking_types,
         name='online-counseling-booking-types'),
    path('emails/automatic/', email_setup.automatic_list, name='emails-automatic'),
    path('emails/automatic/<str:kind>/', email_setup.automatic_save, name='emails-automatic-save'),
    path('emails/automatic/<str:kind>/reset/', email_setup.automatic_reset, name='emails-automatic-reset'),
    path('emails/automatic/<str:kind>/test/', email_setup.automatic_test, name='emails-automatic-test'),
    path('emails/design/', email_setup.design_settings, name='emails-design'),
    path('emails/preview/', email_setup.preview, name='emails-preview'),
    path('', include(router.urls)),
    path('leads/<int:lead_pk>/', include(lead_router.urls)),
    path('leads/<int:lead_pk>/enrollments/<int:enrollment_pk>/', include(enrollment_router.urls)),
    path('trainings/<int:training_pk>/', include(training_router.urls)),
]
