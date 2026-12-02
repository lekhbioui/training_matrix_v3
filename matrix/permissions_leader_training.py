"""Role policy for the separate supervisor entry point; no territorial mapping."""
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.http import Http404


def can_manage_leader_training(user):
    return user.is_authenticated and user.is_active and (
        user.is_superuser or user.groups.filter(name__iexact="RH").exists()
        or user.groups.filter(name__iexact="Superviseur").exists()
    )


def require_leader_bulk_access(user):
    if not getattr(settings, "ENABLE_HISTORICAL_BULK_LEADER_TRAINING", False):
        raise Http404
    if not can_manage_leader_training(user):
        raise PermissionDenied
