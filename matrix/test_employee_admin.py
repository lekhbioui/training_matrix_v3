from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import RequestFactory, TestCase
from django.urls import reverse

from . import services_employee_admin, services_employee_status, test_employee_status as fixtures
from .models import Employee, LineTransfer, MatrixEntry, ProductionLine, Task, TrainingRecord


class EmployeeAdminTests(TestCase):
    setUp = fixtures.EmployeeStatusTests.setUp

    def data(self, **changes):
        data = dict(
            first_name=self.employee.first_name, last_name=self.employee.last_name,
            matricule=self.employee.matricule, hire_date="", line=self.employee.line_id or "",
            manager=self.employee.manager_id or "", user=self.employee.user_id or "",
            visible_lines=list(self.employee.visible_lines.values_list("pk", flat=True)),
            _save="Save",
        )
        if self.employee.is_active:
            data["is_active"] = "on"
        data.update(changes)
        return data

    def post(self, **changes):
        self.client.force_login(self.superuser)
        return self.client.post(reverse("admin:matrix_employee_change", args=[self.employee.pk]), self.data(**changes))

    def destination(self):
        manager = get_user_model().objects.create_user(username="admin-destination")
        line = ProductionLine.objects.create(code="ADMIN-DEST", name="Destination")
        line.team_leaders.add(self.leader, manager)
        task = Task.objects.create(code="ADMIN-NEW", title="New task")
        task.lines.add(line)
        return line, manager, task

    def grant_staff_permissions(self):
        self.rh.user_permissions.add(*Permission.objects.filter(content_type__app_label__in=("matrix", "auth")))

    def history(self):
        return (
            list(TrainingRecord.objects.order_by("pk").values()),
            list(MatrixEntry.objects.order_by("pk").values()),
            list(LineTransfer.objects.order_by("pk").values()),
        )

    def test_superuser_edits_personal_information_of_active_and_inactive_profiles(self):
        history = self.history()
        for active in (True, False):
            services_employee_status.set_employee_status(employee_id=self.employee.pk, user=self.superuser, is_active=active)
            self.employee.refresh_from_db()
            response = self.post(first_name="Corrected", last_name="Person", matricule=" status-1 ", hire_date="2020-01-02")
            self.assertEqual(response.status_code, 302)
            self.employee.refresh_from_db()
            self.assertEqual(self.employee.first_name, "Corrected")
            self.assertEqual(self.employee.matricule, "STATUS-1")
            self.assertEqual(self.employee.hire_date.isoformat(), "2020-01-02")
            self.assertEqual(self.employee.is_active, active)
        self.assertEqual(self.history(), history)

    def test_staff_with_model_permissions_cannot_write_or_use_actions(self):
        self.grant_staff_permissions()
        self.client.force_login(self.rh)
        self.assertEqual(self.client.post(reverse("admin:matrix_employee_change", args=[self.employee.pk]), self.data(first_name="Injected")).status_code, 403)
        self.assertEqual(self.client.post(reverse("admin:matrix_employee_add"), self.data()).status_code, 403)
        self.assertEqual(self.client.post(reverse("admin:matrix_linetransfer_add"), {}).status_code, 403)
        request = RequestFactory().post("/admin/")
        request.user = self.rh
        model_admin = admin.site._registry[Employee]
        self.assertEqual(model_admin.get_actions(request), {})
        for name in ("deactivate_employees", "reactivate_employees", "unlink_user", "sync_visible_lines_from_main", "clear_visible_lines", "add_to_all_managed_lines", "link_to_user_auto", "create_user_and_link"):
            with self.assertRaises(PermissionDenied):
                getattr(model_admin, name)(request, Employee.objects.filter(pk=self.employee.pk))
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.first_name, "Status")
        self.assertTrue(self.employee.is_active)

    def test_form_status_command_uses_service_and_preserves_history_and_accounts(self):
        history = self.history()
        for active in (False, True):
            with patch("matrix.admin.services_employee_status.set_employee_status", wraps=services_employee_status.set_employee_status) as status:
                response = self.post(is_active="on" if active else "", visible_lines=[])
                self.assertEqual(response.status_code, 302)
                status.assert_called_once_with(employee_id=self.employee.pk, user=self.superuser, is_active=active)
            self.employee.refresh_from_db()
            self.superuser.refresh_from_db()
            self.assertEqual(self.employee.is_active, active)
            self.assertTrue(self.superuser.is_active)
        self.assertEqual(self.history(), history)
        self.assertTrue(self.employee.visible_lines.filter(pk=self.line.pk).exists())

    def test_inactive_relationships_stay_locked_even_during_reactivation(self):
        line, manager, _ = self.destination()
        services_employee_status.set_employee_status(employee_id=self.employee.pk, user=self.superuser, is_active=False)
        self.employee.refresh_from_db()
        response = self.post(line=line.pk, manager=manager.pk, visible_lines=[line.pk], is_active="on")
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertTrue(self.employee.is_active)
        self.assertEqual(self.employee.line_id, self.line.pk)
        self.assertEqual(self.employee.manager_id, self.leader.pk)

    def test_primary_visibility_survives_m2m_save_and_no_manager_is_auto_assigned(self):
        response = self.post(visible_lines=[], manager="")
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertIsNone(self.employee.manager_id)
        self.assertEqual(list(self.employee.visible_lines.values_list("pk", flat=True)), [self.line.pk])

    def test_explicit_user_and_secondary_visibility_are_preserved(self):
        line, manager, _ = self.destination()
        response = self.post(user=manager.pk, visible_lines=[line.pk, self.line.pk])
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.user_id, manager.pk)
        self.assertEqual(self.employee.manager_id, self.leader.pk)
        self.assertEqual(set(self.employee.visible_lines.values_list("pk", flat=True)), {line.pk, self.line.pk})

    def test_employee_change_transfers_without_destroying_old_qualifications(self):
        line, manager, task = self.destination()
        history = self.history()
        response = self.post(line=line.pk, manager=manager.pk, visible_lines=[line.pk])
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual((self.employee.line_id, self.employee.manager_id), (line.pk, manager.pk))
        self.assertEqual(list(TrainingRecord.objects.values()), history[0])
        self.assertEqual(MatrixEntry.objects.values().get(pk=self.entry.pk), history[1][0])
        for old in history[2]:
            self.assertEqual(LineTransfer.objects.values().get(pk=old["id"]), old)
        transfer = LineTransfer.objects.exclude(pk__in=[row["id"] for row in history[2]]).get()
        self.assertEqual((transfer.from_line_id, transfer.to_line_id, transfer.transferred_by_id), (self.line.pk, line.pk, self.superuser.pk))
        self.assertTrue(MatrixEntry.objects.filter(employee=self.employee, task=task, level=0).exists())
        self.assertEqual(set(self.employee.visible_lines.values_list("pk", flat=True)), {self.line.pk, line.pk})

    def test_invalid_destination_manager_and_cleared_line_are_rejected(self):
        line, _, _ = self.destination()
        line.team_leaders.remove(self.leader)
        history = self.history()
        for changes in ({"line": line.pk}, {"line": ""}):
            response = self.post(**changes)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["adminform"].form.errors)
        self.assertEqual(self.history(), history)

    def test_line_transfer_admin_reuses_safe_workflow_and_explicit_manager(self):
        line, manager, _ = self.destination()
        history = self.history()
        self.client.force_login(self.superuser)
        response = self.client.post(reverse("admin:matrix_linetransfer_add"), {
            "employee": self.employee.pk, "to_line": line.pk, "new_manager": manager.pk,
            "reason": "Admin transfer", "_save": "Save",
        })
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual((self.employee.line_id, self.employee.manager_id), (line.pk, manager.pk))
        self.assertEqual(list(TrainingRecord.objects.values()), history[0])
        self.assertEqual(MatrixEntry.objects.values().get(pk=self.entry.pk), history[1][0])
        self.assertEqual(LineTransfer.objects.count(), len(history[2]) + 1)
        self.assertTrue(self.employee.visible_lines.filter(pk=self.line.pk).exists())

    def test_transfer_admin_blocks_inactive_and_history_deletion(self):
        line, manager, _ = self.destination()
        services_employee_status.set_employee_status(employee_id=self.employee.pk, user=self.superuser, is_active=False)
        history = self.history()
        self.client.force_login(self.superuser)
        response = self.client.post(reverse("admin:matrix_linetransfer_add"), {"employee": self.employee.pk, "to_line": line.pk, "new_manager": manager.pk})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["adminform"].form.errors)
        transfer = LineTransfer.objects.first()
        self.assertEqual(self.client.post(reverse("admin:matrix_linetransfer_delete", args=[transfer.pk]), {"post": "yes"}).status_code, 403)
        self.assertEqual(self.history(), history)

    def test_inline_is_consultative_and_forged_post_cannot_modify_employee(self):
        self.employee.user = self.leader
        self.employee.save(update_fields=["user"])
        self.grant_staff_permissions()
        self.client.force_login(self.rh)
        response = self.client.post(reverse("admin:auth_user_change", args=[self.leader.pk]), {
            "username": self.leader.username, "password": self.leader.password, "is_active": "on",
            "date_joined_0": self.leader.date_joined.strftime("%Y-%m-%d"),
            "date_joined_1": self.leader.date_joined.strftime("%H:%M:%S"),
            "employee_profile-TOTAL_FORMS": 1, "employee_profile-INITIAL_FORMS": 1,
            "employee_profile-MAX_NUM_FORMS": 1, "employee_profile-0-id": self.employee.pk,
            "employee_profile-0-first_name": "Injected", "employee_profile-0-line": "", "_save": "Save",
        })
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.first_name, "Status")
        self.assertEqual(self.employee.line_id, self.line.pk)

    def test_staff_cannot_delete_referenced_user_to_change_employee_relations(self):
        self.grant_staff_permissions()
        self.client.force_login(self.rh)
        response = self.client.post(reverse("admin:auth_user_delete", args=[self.leader.pk]), {"post": "yes"})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(get_user_model().objects.filter(pk=self.leader.pk).exists())

    def test_status_failure_rolls_back_personal_changes_and_transfer(self):
        line, manager, _ = self.destination()
        history = self.history()
        with patch("matrix.admin.services_employee_status.set_employee_status", side_effect=ValidationError("Concurrent change")):
            response = self.post(line=line.pk, manager=manager.pk, first_name="Must roll back", is_active="")
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.first_name, "Status")
        self.assertEqual(self.employee.line_id, self.line.pk)
        self.assertTrue(self.employee.is_active)
        self.assertEqual(self.history(), history)

    def test_create_inactive_profile_uses_status_service_after_visibility_save(self):
        self.client.force_login(self.superuser)
        data = self.data(matricule="ADMIN-NEW-OP", is_active="", visible_lines=[])
        response = self.client.post(reverse("admin:matrix_employee_add"), data)
        self.assertEqual(response.status_code, 302)
        employee = Employee.objects.get(matricule="ADMIN-NEW-OP")
        self.assertFalse(employee.is_active)
        self.assertTrue(employee.visible_lines.filter(pk=self.line.pk).exists())

    def test_admin_service_checks_permission_and_stale_source(self):
        with self.assertRaises(PermissionDenied):
            services_employee_admin.save_employee(employee=self.employee, user=self.rh, expected_line_id=self.line.pk)
        with self.assertRaises(ValidationError):
            services_employee_admin.save_employee(employee=self.employee, user=self.superuser, expected_line_id=999999)
