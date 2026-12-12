from django.urls import path

from .views import AuditEventView

urlpatterns = [
    path("", AuditEventView.as_view(), name="audit-events"),
]