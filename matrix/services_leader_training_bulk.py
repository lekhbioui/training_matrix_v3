"""Direct leader approval; preview is read-only and persistence is all-or-nothing."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from datetime import date

from .forms_leader_training_bulk import LeaderHistoricalRecordForm, LeaderTrainingEventForm
from .models import Employee, MatrixEntry, ProductionLine, TrainingRecord
from .permissions_leader_training import require_leader_bulk_access
from .services_employee_status import require_active_employee

MAX_LEADER_RECORDS = 200


class LeaderBatchError(ValidationError):
    def __init__(self, forms):
        self.forms = forms
        super().__init__("Le lot contient des erreurs. Aucune formation n'a été enregistrée.")


def validate_leader_batch(*, user, payloads):
    require_leader_bulk_access(user)
    if not payloads or len(payloads) > MAX_LEADER_RECORDS:
        raise ValidationError("Le lot doit contenir entre 1 et 200 formations individuelles.")
    forms = [None] * len(payloads)
    staged, seen = [], set()
    def training_date(index):
        try:
            return LeaderTrainingEventForm.base_fields["date"].clean(payloads[index].get("date"))
        except ValidationError:
            return date.max
    for index in sorted(range(len(payloads)), key=training_date):
        form = LeaderHistoricalRecordForm(payloads[index], staged=staged)
        form.is_valid()
        data = form.cleaned_data
        if all(data.get(name) is not None for name in ("employee", "task", "line", "level")):
            key = (data["employee"].pk, data["task"].pk, data["line"].pk, int(data["level"]))
            if key in seen:
                form.add_error(None, "Doublon dans le lot : même chef, tâche, ligne et niveau.")
            seen.add(key)
        if not form.errors:
            staged.append((form.instance, data["line"].pk))
        forms[index] = form
    return forms


def update_leader_qualification(record):
    # Protect both MatrixEntry and legacy histories whose date has not yet been
    # copied to MatrixEntry. An older import never replaces a newer qualification.
    latest = TrainingRecord.objects.filter(
        employee=record.employee, task=record.task,
        approval_status=TrainingRecord.ApprovalStatus.APPROVED, date__isnull=False,
    ).order_by("-date", "-level", "-pk").first()
    entry, created = MatrixEntry.objects.select_for_update().get_or_create(
        employee=record.employee, task=record.task,
        defaults={"level": latest.level, "last_trained": latest.date, "trainer": latest.trainer},
    )
    if created or latest.date > record.date:
        return
    if entry.last_trained and entry.last_trained > record.date:
        return
    if record.level < entry.level:
        return
    updates = {"level": record.level, "last_trained": record.date}
    MatrixEntry.objects.filter(pk=entry.pk).update(**updates)


@transaction.atomic
def submit_leader_batch(*, user, payloads):
    require_leader_bulk_access(user)
    if not payloads or len(payloads) > MAX_LEADER_RECORDS:
        raise ValidationError("Le lot doit contenir entre 1 et 200 formations individuelles.")
    try:
        ids = sorted({int(payload.get("employee", "")) for payload in payloads})
        line_ids = sorted({int(payload.get("line", "")) for payload in payloads})
    except (TypeError, ValueError):
        raise ValidationError("Chef ou ligne invalide.")
    for employee_id in ids:
        require_active_employee(employee_id)
    list(ProductionLine.objects.select_for_update().filter(pk__in=line_ids))
    forms = validate_leader_batch(user=user, payloads=payloads)
    if any(form.errors for form in forms):
        raise LeaderBatchError(forms)
    trainer = Employee.active_objects.filter(user=user).first()
    records = []
    for form in sorted(forms, key=lambda form: form.cleaned_data["date"]):
        record = form.instance
        record.approval_status = TrainingRecord.ApprovalStatus.APPROVED
        record.approved_by = user
        record.approved_at = timezone.now()
        record.trainer = trainer
        if form.cleaned_data.get("force_save"):
            record.note = (record.note + f"\n[Dérogation force_save : {user.get_username()}]").strip()
        record._skip_line_signal = True
        record.full_clean()
        record.save()
        record.lines.set([form.cleaned_data["line"]])
        update_leader_qualification(record)
        records.append(record)
    return records
