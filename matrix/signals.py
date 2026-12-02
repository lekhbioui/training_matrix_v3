import logging

from django.db.models.signals import post_save, pre_delete, pre_save, m2m_changed
from django.core.exceptions import ValidationError
from django.db.models.deletion import ProtectedError
from django.dispatch import receiver
from .models import (
    TrainingRecord, Employee, LineTransfer, MatrixEntry, TrainingApprovalRequest,
    RequalificationApprovalRequest, RequalificationRecord, LineTransferApprovalRequest,
)
from django.utils import timezone

logger = logging.getLogger(__name__)


@receiver(m2m_changed, sender=Employee.visible_lines.through)
def prevent_inactive_visibility_changes(sender, instance, action, reverse, pk_set, using, **kwargs):
    if action not in ("pre_add", "pre_remove", "pre_clear") or pk_set == set():
        return
    employees = Employee.objects.using(using).all()
    if reverse:
        employees = employees.filter(visible_lines=instance) if pk_set is None else employees.filter(pk__in=pk_set)
    else:
        employees = employees.filter(pk=instance.pk)
    # M2M mutations already run inside a transaction. Keep this check read-only
    # so a visibility edit never updates the employee row. On SQLite a competing
    # write causes the surrounding mutation to roll back instead of bypassing it.
    if not all(employees.select_for_update().values_list("is_active", flat=True)):
        raise ValidationError("Réactivez l'opérateur avant de modifier ses lignes de visibilité.")


@receiver(post_save, sender=TrainingRecord)
def assign_employee_line_to_training(sender, instance, created, raw, **kwargs):
    """
    Assigne la ligne de l'employé SEULEMENT si aucune ligne n'est déjà assignée.
    Pour les chefs d'équipe, la ligne doit être spécifiée dans l'Excel.
    """
    if raw:
        return
    
    if getattr(instance, '_skip_line_signal', False):
        return
    
    # ✅ Ne rien faire si des lignes sont déjà assignées
    # (elles ont été assignées par after_import_row)
    if instance.lines.count() > 0:
        return
    
    # Seulement si aucune ligne → utiliser celle de l'employé
    if instance.employee and instance.employee.line:
        instance._skip_line_signal = True
        instance.lines.set([instance.employee.line])
        logger.info(
            "TrainingRecord line signal: training_record_id=%s line_id=%s",
            instance.pk,
            instance.employee.line_id,
        )


@receiver(post_save, sender=Employee)
def track_employee_line_change(sender, instance, created, **kwargs):
    if created:
        if instance.line:
            transfer = LineTransfer(
                employee=instance,
                from_line=None,
                to_line=instance.line,
                transfer_date=instance.hire_date or timezone.now().date(),
                reason="Embauche initiale"
            )
            # Initial history also exists when an inactive profile is imported.
            transfer._initial_employee_creation = True
            transfer.save()
        return
    
    if hasattr(instance, '_line_transfer_info'):
        info = instance._line_transfer_info
        LineTransfer.objects.create(
            employee=instance,
            from_line=info['from_line'],
            to_line=info['to_line'],
            transfer_date=info['transfer_date'],
            reason=info.get('reason', ''),
            transferred_by=info.get('transferred_by')
        )
        del instance._line_transfer_info


@receiver(pre_delete, sender=Employee)
def prevent_employee_deletion(sender, instance, **kwargs):
    raise ProtectedError("Désactivez cet opérateur : son historique doit être conservé.", [instance])


@receiver(pre_save)
def protect_inactive_employee_operations(sender, instance, raw=False, **kwargs):
    if raw or sender not in (TrainingRecord, MatrixEntry, LineTransfer,
                             TrainingApprovalRequest, RequalificationApprovalRequest,
                             RequalificationRecord, LineTransferApprovalRequest):
        return
    if sender is LineTransfer and getattr(instance, "_initial_employee_creation", False):
        return
    # Reading history and marking notifications/refusals remain possible.
    approving = False
    if instance.pk and hasattr(instance, "approved") and instance.approved is True:
        approving = not sender.objects.filter(pk=instance.pk, approved=True).exists()
    if instance._state.adding or approving or sender in (TrainingRecord, MatrixEntry):
        if instance.employee_id:
            from .services_employee_status import require_active_employee
            require_active_employee(instance.employee_id)
