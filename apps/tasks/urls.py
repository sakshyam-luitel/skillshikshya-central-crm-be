from django.urls import include, path
from rest_framework.routers import DefaultRouter, SimpleRouter

from apps.tasks.views import (
    AttachmentViewSet, BucketViewSet, ChecklistViewSet, CommentViewSet, LabelViewSet, TaskViewSet,
)

router = DefaultRouter()
router.register(r'tasks', TaskViewSet, basename='task')
router.register(r'task-buckets', BucketViewSet, basename='task-bucket')
router.register(r'task-labels', LabelViewSet, basename='task-label')

task_router = SimpleRouter()
task_router.register(r'checklist', ChecklistViewSet, basename='task-checklist')
task_router.register(r'comments', CommentViewSet, basename='task-comment')
task_router.register(r'attachments', AttachmentViewSet, basename='task-attachment')

urlpatterns = [
    path('', include(router.urls)),
    path('tasks/<int:task_pk>/', include(task_router.urls)),
]
