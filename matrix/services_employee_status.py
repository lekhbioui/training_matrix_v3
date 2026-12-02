"""Operator lifecycle; never delete or recreate an employee on departure/return."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import F
from .models import Employee


def can_manage_employee_status(user):
    return user.is_authenticated and user.is_active and (
        user.is_superuser or user.groups.filter(name__iexact="RH").exists()
    )


@transaction.atomic
def set_employee_status(*, employee_id, user, is_active):
    if not can_manage_employee_status(user):
        raise PermissionDenied
    rows = Employee.objects.filter(pk=employee_id)
    if connection.vendor == "sqlite":
        rows.update(is_active=F("is_active"))
    employee = rows.select_for_update().get()
    # Update only this field: no transfer signals, dates or relations change.
    Employee.objects.filter(pk=employee.pk).update(is_active=is_active)
    employee.is_active = is_active
    return employee


def require_active_employee(employee_id):
    employees = Employee.objects.filter(pk=employee_id)
    if connection.in_atomic_block:
        if connection.vendor == "sqlite":
            # SQLite ignores SELECT FOR UPDATE. Acquire the write lock before
            # reading, as the existing leader requalification workflow does.
            employees.update(is_active=F("is_active"))
        else:
            employees = employees.select_for_update()
    employee = employees.first()
    if employee is None or not employee.is_active:
        raise ValidationError("Cet opérateur est inactif. Réactivation RH requise.")
