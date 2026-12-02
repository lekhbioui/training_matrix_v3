"""Shared, explicit training submission. Validation never creates RH requests."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import QueryDict

from .forms import TrainingRecordForm
from .models import TrainingApprovalRequest, TrainingRecord
from .services_employee_status import require_active_employee

MAX_BATCH_RECORDS = 200


class TrainingBatchError(ValidationError):
    def __init__(self, forms):
        self.forms = forms
        super().__init__("Le lot contient des erreurs. Aucune formation n'a été enregistrée.")


def validate_training_payloads(*, user, payloads, namespaced=False):
    if not user.is_authenticated or not user.is_active:
        raise PermissionDenied
    if not payloads or len(payloads) > MAX_BATCH_RECORDS:
        raise ValidationError("Sélectionnez entre 1 et 200 formations individuelles par lot.")
    forms, seen = [], set()
    for index, payload in enumerate(payloads):
        prefix = f"answers-{index}" if namespaced else None
        data = payload
        if prefix:
            data = QueryDict(mutable=True)
            for key in payload:
                values = payload.getlist(key) if hasattr(payload, "getlist") else [payload[key]]
                data.setlist(f"{prefix}-{key}", values)
        form = TrainingRecordForm(data, user=user, prefix=prefix, selected_line_id=payload.get("line"))
        form.is_valid()
        data = form.cleaned_data
        if all(data.get(key) is not None for key in ("employee", "task", "line", "level")):
            key = (data["employee"].pk, data["task"].pk, data["line"].pk, int(data["level"]))
            if key in seen:
                form.add_error(None, "Doublon dans le lot : même opérateur, tâche, ligne et niveau.")
            seen.add(key)
        forms.append(form)
    return forms


@transaction.atomic
def submit_training_batch(*, user, payloads, require_current_line=False):
    # Stable locking order serializes concurrent submissions for the same operators.
    # The SQLite helper acquires its write lock before validation as well.
    try:
        employee_ids = sorted({int(payload.get("employee", "")) for payload in payloads})
    except (TypeError, ValueError):
        raise ValidationError("Opérateur invalide.")
    if not payloads or len(payloads) > MAX_BATCH_RECORDS:
        raise ValidationError("Sélectionnez entre 1 et 200 formations individuelles par lot.")
    if not user.is_authenticated or not user.is_active:
        raise PermissionDenied
    for employee_id in employee_ids:
        require_active_employee(employee_id)
    # Rebuild forms: never trust preview objects, cached querysets or posted identities.
    forms = validate_training_payloads(user=user, payloads=payloads)
    if require_current_line:
        for form in forms:
            employee, line = form.cleaned_data.get("employee"), form.cleaned_data.get("line")
            if employee and line and not employee.visible_lines.filter(pk=line.pk).exists():
                form.add_error("employee", "Cet opérateur n'est plus affecté à la ligne sélectionnée.")
    if any(form.errors for form in forms):
        raise TrainingBatchError(forms)
    requests = []
    for form in forms:
        data = form.cleaned_data
        record = TrainingRecord(
            employee=data["employee"], task=data["task"], level=int(data["level"]),
            date=data["date"], trainer=data.get("trainer"),
            approval_status=TrainingRecord.ApprovalStatus.PENDING,
        )
        # Historical line is explicit; never infer it from the current assignment.
        record._skip_line_signal = True
        record.save()
        record.lines.set([data["line"]])
        form._save_questionnaire_for_record(record)
        approval = TrainingApprovalRequest.objects.create(
            employee=record.employee, task=record.task, requested_level=record.level,
            requested_by=user, training_date=record.date, line=data["line"],
            training_record=record,
        )
        transaction.on_commit(lambda form=form, record=record, approval=approval, line=data["line"]:
            form._send_rh_email(record.employee, record.task, record.level, form.days_since_last,
                                record.date, approval, line))
        requests.append(approval)
    return requests
