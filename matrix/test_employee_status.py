import csv
import io
import tempfile
from pathlib import Path

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from .forms import EmployeeForm, EmployeeRHRegisterForm, EmployeeTransferForm, RequalificationForm, TrainingRecordForm
from .models import Employee, LineTransfer, LineTransferApprovalRequest, MatrixEntry, PendingEmployee, ProductionLine, RequalificationApprovalRequest, RequalificationRecord, Task, TrainingApprovalRequest, TrainingRecord
from .resources import TrainingRecordResource
from .serializers import EmployeeSerializer, MatrixEntrySerializer
from .services_employee_status import set_employee_status
from .services_training_approval import approve_training_request
from .services_requalification import decide_requalification


class EmployeeStatusTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.leader = users.objects.create_user(username="status-leader")
        self.rh = users.objects.create_user(username="status-rh", is_staff=True)
        self.rh.groups.add(Group.objects.get_or_create(name="RH")[0])
        self.superuser = users.objects.create_superuser(username="status-admin")
        self.line = ProductionLine.objects.create(code="STATUS-L", name="Status line")
        self.line.team_leaders.add(self.leader)
        self.employee = Employee.objects.create(
            matricule="STATUS-1", first_name="Status", last_name="Operator",
            line=self.line, manager=self.leader,
        )
        self.employee.visible_lines.add(self.line)
        self.task = Task.objects.create(code="STATUS-T", title="Status task")
        self.task.lines.add(self.line)
        self.record = TrainingRecord.objects.create(
            employee=self.employee, task=self.task, level=3,
            date=timezone.localdate(), note="Keep historical dates",
        )
        self.record.lines.add(self.line)
        self.entry = MatrixEntry.objects.create(
            employee=self.employee, task=self.task, level=3,
            last_trained=timezone.localdate(), note="Keep qualification",
        )

    def change_status(self, active):
        return set_employee_status(employee_id=self.employee.pk, user=self.rh, is_active=active)

    def test_departure_and_return_preserve_identity_and_all_relations(self):
        request = RequalificationApprovalRequest.objects.create(
            employee=self.employee, task=self.task, line=self.line,
            previous_level=3, requested_new_level=3, requested_result="PASS", days_since_training=189,
            original_training_date=timezone.localdate(),
            requalification_date=timezone.localdate(), requested_by=self.rh,
        )
        decide_requalification(request_id=request.pk, user=self.superuser, approve=True)
        before = (
            list(TrainingRecord.objects.values()), list(MatrixEntry.objects.values()),
            list(LineTransfer.objects.values()),
            list(RequalificationRecord.objects.values()),
            list(self.employee.visible_lines.values_list("pk", flat=True)),
        )
        self.client.force_login(self.rh)
        for url in ("rh_employee_delete", "rh_employee_reactivate"):
            self.assertEqual(self.client.post(reverse(url, args=[self.employee.pk])).status_code, 302)
        self.employee.refresh_from_db()
        self.assertTrue(self.employee.is_active)
        self.assertEqual(self.employee.matricule, "STATUS-1")
        self.assertEqual(Employee.objects.count(), 1)
        self.assertEqual(before, (
            list(TrainingRecord.objects.values()), list(MatrixEntry.objects.values()),
            list(LineTransfer.objects.values()),
            list(RequalificationRecord.objects.values()),
            list(self.employee.visible_lines.values_list("pk", flat=True)),
        ))

    def test_status_actions_require_post_and_rh_permission(self):
        for user, expected in ((self.leader, 403), (self.rh, 302), (self.superuser, 302)):
            self.client.force_login(user)
            for name in ("employee_delete", "rh_employee_delete", "rh_employee_reactivate"):
                url = reverse(name, args=[self.employee.pk])
                self.assertEqual(self.client.post(url).status_code, expected)
                if user != self.leader:
                    self.assertEqual(self.client.get(url).status_code, 405)
        with self.assertRaises(PermissionDenied):
            set_employee_status(employee_id=self.employee.pk, user=self.leader, is_active=False)

    def test_status_actions_require_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.rh)
        for name in ("rh_employee_delete", "rh_employee_reactivate"):
            self.assertEqual(client.post(reverse(name, args=[self.employee.pk])).status_code, 403)
        self.employee.refresh_from_db()
        self.assertTrue(self.employee.is_active)

    def test_permanent_deletion_is_blocked_even_for_querysets(self):
        for delete in (self.employee.delete, lambda: Employee.objects.filter(pk=self.employee.pk).delete()):
            with self.assertRaises(ProtectedError), transaction.atomic():
                delete()
        self.assertTrue(TrainingRecord.objects.filter(pk=self.record.pk).exists())

    def test_rh_filters_include_inactive_with_history(self):
        self.change_status(False)
        self.client.force_login(self.rh)
        self.assertEqual(len(self.client.get(reverse("employee_list_rh")).context["employees"]), 0)
        for status in ("inactive", "all"):
            response = self.client.get(reverse("employee_list_rh"), {"status": status, "q": "STATUS-1"})
            self.assertEqual([e.pk for e in response.context["employees"]], [self.employee.pk])
            self.assertContains(response, reverse("rh_employee_reactivate", args=[self.employee.pk]))
        self.assertEqual(self.client.get(reverse("employee_history", args=[self.employee.pk])).status_code, 200)

    def test_operational_forms_reject_inactive_ids(self):
        self.change_status(False)
        transfer = EmployeeTransferForm({"employee": self.employee.pk, "new_line": self.line.pk})
        self.assertFalse(transfer.is_valid())
        training = TrainingRecordForm(user=self.leader)
        self.assertFalse(training.fields["employee"].queryset.filter(pk=self.employee.pk).exists())
        requalification = RequalificationForm(user=self.rh)
        self.assertFalse(requalification.fields["employee_id"].queryset.filter(pk=self.employee.pk).exists())
        self.assertNotIn(self.employee.pk, Employee.active_objects.values_list("pk", flat=True))
        self.assertTrue(Employee.objects.filter(pk=self.employee.pk).exists())

    def test_operational_lists_and_statistics_exclude_inactive(self):
        self.change_status(False)
        self.client.force_login(self.leader)
        self.assertEqual(len(self.client.get(reverse("employee_list")).context["employees"]), 0)
        response = self.client.get(reverse("matrix_view"), {"line_id": self.line.pk})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.employee.matricule)
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("rh_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_employees"], 0)
        self.assertEqual(response.context["total_records"], 0)
        self.assertNotContains(self.client.get(reverse("transfer_employee")), self.employee.matricule)

    def test_direct_transfer_and_training_edit_are_blocked(self):
        self.change_status(False)
        self.client.force_login(self.rh)
        self.client.post(reverse("transfer_employee"), {
            "employee": self.employee.pk, "new_line": self.line.pk,
            "selected_team_leader": self.leader.pk,
        })
        self.client.force_login(self.leader)
        self.assertEqual(self.client.post(reverse("training_record_update", args=[self.record.pk]), {"date": "2026-01-01"}).status_code, 404)
        self.record.refresh_from_db()
        self.assertEqual(self.record.date, timezone.localdate())

    def test_pending_transfer_cannot_be_approved_after_departure(self):
        other = get_user_model().objects.create_user(username="status-other")
        self.line.team_leaders.add(other)
        req = LineTransferApprovalRequest.objects.create(
            employee=self.employee, from_line=self.line, to_line=self.line,
            requested_by=self.leader, new_manager=other,
        )
        self.change_status(False)
        self.client.force_login(self.rh)
        self.client.post(reverse("rh_transfer_approvals"), {"request_id": req.pk, "action": "approve"})
        req.refresh_from_db()
        self.assertIsNone(req.approved)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.manager_id, self.leader.pk)

    def test_pending_training_cannot_be_approved_after_departure(self):
        req = TrainingApprovalRequest.objects.create(
            employee=self.employee, task=self.task, line=self.line,
            requested_level=1, requested_by=self.leader,
        )
        self.change_status(False)
        with self.assertRaises(ValidationError):
            approve_training_request(request_id=req.pk, user=self.superuser, allow_missing_plan=True)
        self.client.force_login(self.superuser)
        self.client.post(reverse("review_training_request", args=[req.pk]), {"decision": "approve"})
        req.refresh_from_db()
        self.assertIsNone(req.approved)
        self.assertEqual(TrainingRecord.objects.count(), 1)

    def test_pending_requalification_cannot_be_approved_after_departure(self):
        req = RequalificationApprovalRequest.objects.create(
            employee=self.employee, task=self.task, line=self.line,
            requested_by=self.rh, requested_result="PASS", requested_new_level=3,
            requalification_date=timezone.localdate(),
        )
        self.change_status(False)
        with self.assertRaises(ValidationError):
            decide_requalification(request_id=req.pk, user=self.superuser, approve=True)
        req.refresh_from_db()
        self.assertIsNone(req.approved)
        self.assertFalse(RequalificationRecord.objects.exists())
        # A refusal still follows the existing permissions and decision workflow.
        decide_requalification(request_id=req.pk, user=self.superuser, approve=False)
        req.refresh_from_db()
        self.assertFalse(req.approved)

    def test_model_operation_guard_uses_database_status(self):
        self.change_status(False)
        with self.assertRaises(ValidationError):
            TrainingRecord.objects.create(employee=self.employee, task=self.task, level=0)

    def test_initially_inactive_profile_preserves_initial_transfer_history(self):
        employee = Employee.objects.create(
            matricule="STATUS-INACTIVE", first_name="Inactive", last_name="Profile",
            line=self.line, is_active=False,
        )
        self.assertFalse(employee.is_active)
        self.assertEqual(LineTransfer.objects.filter(employee=employee).count(), 1)

    def test_api_cannot_delete_or_change_status(self):
        self.client.force_login(self.leader)
        url = reverse("employee-detail", args=[self.employee.pk])
        self.assertEqual(self.client.delete(url).status_code, 405)
        self.assertEqual(self.client.patch(url, '{"is_active":false}', content_type="application/json").status_code, 400)
        self.change_status(False)
        self.assertEqual(self.client.patch(url, '{"first_name":"Injected"}', content_type="application/json").status_code, 404)

    def test_serializer_rejects_status_and_inactive_qualification(self):
        serializer = EmployeeSerializer(self.employee, data={"is_active": False}, partial=True)
        self.assertFalse(serializer.is_valid())
        self.change_status(False)
        serializer = MatrixEntrySerializer(data={"employee": self.employee.pk, "task": self.task.pk, "level": 0})
        self.assertFalse(serializer.is_valid())

    def test_api_registration_cannot_duplicate_inactive_matricule_in_lowercase(self):
        self.change_status(False)
        self.client.force_login(self.leader)
        response = self.client.post(reverse("employee-list"), {
            "matricule": "status-1", "first_name": "Duplicate", "last_name": "Person",
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Employee.objects.count(), 1)

    def test_admin_has_no_deletion_and_has_superuser_status_command(self):
        request = RequestFactory().get("/admin/")
        request.user = self.superuser
        model_admin = admin.site._registry[Employee]
        self.assertFalse(model_admin.has_delete_permission(request, self.employee))
        self.assertIn("is_active", model_admin.get_form(request, self.employee).base_fields)
        self.assertIn("reactivate_employees", model_admin.get_actions(request))
        request.user = self.leader
        self.assertNotIn("reactivate_employees", model_admin.get_actions(request))

    def test_admin_cannot_edit_inactive_qualifications_or_select_inactive_subjects(self):
        self.change_status(False)
        request = RequestFactory().get("/admin/")
        request.user = self.superuser
        for model, obj in ((TrainingRecord, self.record), (MatrixEntry, self.entry)):
            model_admin = admin.site._registry[model]
            self.assertFalse(model_admin.has_change_permission(request, obj))
            field = model_admin.formfield_for_foreignkey(model._meta.get_field("employee"), request)
            self.assertFalse(field.queryset.filter(pk=self.employee.pk).exists())

    def test_stale_pre_registration_cannot_assign_inactive_employee(self):
        PendingEmployee.objects.create(matricule=self.employee.matricule, first_name="Old", last_name="Pending")
        self.change_status(False)
        form = EmployeeForm({"matricule": self.employee.matricule}, user=self.leader)
        self.assertFalse(form.is_valid())
        self.assertIn("matricule", form.errors)

    def test_reactivation_restores_operational_visibility_without_resetting_dates(self):
        original_date = self.entry.last_trained
        self.change_status(False)
        self.change_status(True)
        self.assertTrue(EmployeeTransferForm().fields["employee"].queryset.filter(pk=self.employee.pk).exists())
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.last_trained, original_date)

    def test_registration_cannot_duplicate_inactive_matricule(self):
        self.change_status(False)
        form = EmployeeRHRegisterForm({"matricule": "status-1", "first_name": "New", "last_name": "Person"})
        self.assertFalse(form.is_valid())
        self.assertIn("matricule", form.errors)
        form = EmployeeForm({"matricule": "STATUS-1"}, user=self.leader)
        self.assertFalse(form.is_valid())
        self.assertIn("matricule", form.errors)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Employee.objects.create(matricule="STATUS-1", first_name="Duplicate", last_name="Person")

    def test_imports_reject_inactive_without_duplicates_or_reactivation(self):
        self.change_status(False)
        with self.assertRaises(ValueError):
            TrainingRecordResource().before_import_row({"employee_matricule": "status-1"})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "employees.csv"
            with path.open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["matricule", "first_name", "last_name", "task_code", "task_title", "level"])
                writer.writerow(["status-1", "New", "Person", self.task.code, self.task.title, 0])
            call_command("import_matrix", str(path), stdout=io.StringIO(), stderr=io.StringIO())
        self.assertEqual(Employee.objects.count(), 1)
        self.assertEqual(TrainingRecord.objects.count(), 1)
        self.employee.refresh_from_db()
        self.assertFalse(self.employee.is_active)
