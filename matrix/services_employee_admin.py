"""Superuser admin writes; status and transfer histories keep their own workflows."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import F
from django.utils import timezone

from .models import Employee, LineTransfer, MatrixEntry, Task, TrainingRecord


def require_employee_superuser(user):
    if not (user.is_authenticated and user.is_active and user.is_superuser):
        raise PermissionDenied


def validate_assignment(employee, previous):
    changed = previous is None or any(
        getattr(employee, name) != getattr(previous, name)
        for name in ("line_id", "manager_id")
    )
    if (previous and employee.line_id is None
            and employee.manager_id == previous.manager_id):
        return
    if changed and employee.manager_id:
        if not employee.line_id or not employee.line.team_leaders.filter(pk=employee.manager_id).exists():
            raise ValidationError("Le chef sélectionné ne gère pas la ligne principale.")


@transaction.atomic
def save_employee(*, employee, user, expected_line_id=None, reason="Modification dans Django Admin"):
    require_employee_superuser(user)
    previous = None
    if not employee._state.adding:
        rows = Employee.objects.filter(pk=employee.pk)
        if connection.vendor == "sqlite":
            rows.update(is_active=F("is_active"))
        previous = rows.select_for_update().get()
        if previous.line_id != expected_line_id:
            raise ValidationError("L'affectation a changé. Rechargez la fiche avant de recommencer.")
    validate_assignment(employee, previous)
    employee.full_clean()
    employee.save()
    transfer = None
    if previous and employee.line_id is not None and previous.line_id != employee.line_id:
        # Append only. Never remove or downgrade qualifications from the old line.
        transfer = LineTransfer.objects.create(
            employee=employee, from_line=previous.line, to_line=employee.line,
            transfer_date=timezone.localdate(), transferred_by=user, reason=reason,
        )
        employee.visible_lines.add(employee.line)
        for task in Task.objects.filter(lines=employee.line):
            MatrixEntry.objects.get_or_create(
                employee=employee, task=task,
                defaults={"level": 0, "transfer_date": timezone.localdate()},
            )
    return transfer


def required_visible_lines(employee, previous_line_id=None):
    required = {employee.line_id} if employee.line_id else set()
    if employee.line_id and previous_line_id and TrainingRecord.objects.filter(
        employee=employee, lines__pk=previous_line_id,
    ).exists():
        required.add(previous_line_id)
    return required


@transaction.atomic
def transfer_employee(*, employee_id, to_line, manager, user, reason=""):
    require_employee_superuser(user)
    from .services_employee_status import require_active_employee
    require_active_employee(employee_id)
    employee = Employee.objects.select_for_update().get(pk=employee_id)
    old_line_id = employee.line_id
    if old_line_id == to_line.pk:
        raise ValidationError("Choisissez une ligne différente de la ligne actuelle.")
    employee.line = to_line
    employee.manager = manager
    transfer = save_employee(
        employee=employee, user=user, expected_line_id=old_line_id, reason=reason,
    )
    # Keep every existing visibility, including trained historical lines.
    return transfer
