from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from .models import Employee, LineTransfer, ProductionLine
from .services_employee_status import set_employee_status
from .test_employee_status import EmployeeStatusTests


class InactiveAssignmentSecurityTests(TestCase):
    setUp = EmployeeStatusTests.setUp
    change_status = EmployeeStatusTests.change_status

    def other_assignment(self):
        manager = get_user_model().objects.create_user(username="security-other-manager")
        line = ProductionLine.objects.create(code="SEC-L", name="Other line")
        line.team_leaders.add(manager)
        self.line.team_leaders.add(manager)
        return line, manager

    def rh_data(self, **changes):
        data = {
            "matricule": self.employee.matricule, "first_name": self.employee.first_name,
            "last_name": self.employee.last_name, "line": self.employee.line_id,
            "manager": self.employee.manager_id or "", "hire_date": "",
        }
        data.update(changes)
        return data

    def test_rh_direct_posts_cannot_change_inactive_line_or_manager(self):
        line, manager = self.other_assignment()
        self.change_status(False)
        self.client.force_login(self.rh)
        transfers = list(LineTransfer.objects.values())
        for changes in ({"line": line.pk, "manager": manager.pk}, {"manager": manager.pk}):
            response = self.client.post(reverse("rh_employee_update", args=[self.employee.pk]), self.rh_data(**changes))
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["form"].errors)
            self.employee.refresh_from_db()
            self.assertEqual(self.employee.line_id, self.line.pk)
            self.assertEqual(self.employee.manager_id, self.leader.pk)
        self.assertEqual(list(LineTransfer.objects.values()), transfers)

    def test_inactive_personal_information_remains_editable_without_reassignment(self):
        self.employee.manager = None
        self.employee.save()
        self.change_status(False)
        self.client.force_login(self.rh)
        response = self.client.post(reverse("rh_employee_update", args=[self.employee.pk]), self.rh_data(first_name="Corrected"))
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.first_name, "Corrected")
        self.assertIsNone(self.employee.manager_id)
        self.assertFalse(self.employee.is_active)

    def test_model_save_update_and_bulk_update_reject_inactive_assignment(self):
        line, manager = self.other_assignment()
        self.change_status(False)
        self.employee.refresh_from_db()
        self.employee.line = line
        with self.assertRaises(ValidationError):
            self.employee.save()
        with self.assertRaises(ValidationError):
            Employee.objects.filter(pk=self.employee.pk).update(manager=manager)
        with self.assertRaises(ValidationError), transaction.atomic():
            Employee.objects.bulk_update([self.employee], ["line"])
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.line_id, self.line.pk)
        self.assertEqual(self.employee.manager_id, self.leader.pk)

    def test_stale_model_cannot_undo_deactivation(self):
        self.change_status(False)
        self.employee.first_name = "Stale submission"
        with self.assertRaises(ValidationError):
            self.employee.save()
        self.employee.refresh_from_db()
        self.assertFalse(self.employee.is_active)

    def test_admin_form_and_changelist_cannot_change_inactive_assignment(self):
        line, manager = self.other_assignment()
        self.change_status(False)
        self.employee.refresh_from_db()
        request = RequestFactory().get("/admin/")
        request.user = self.superuser
        model_admin = admin.site._registry[Employee]
        for name in ("line", "manager", "visible_lines", "user"):
            self.assertNotIn(name, model_admin.get_form(request, self.employee).base_fields)
        self.client.force_login(self.superuser)
        response = self.client.post(reverse("admin:matrix_employee_changelist"), {
            "form-TOTAL_FORMS": 1, "form-INITIAL_FORMS": 1,
            "form-MAX_NUM_FORMS": 1000, "form-0-id": self.employee.pk,
            "form-0-line": line.pk, "form-0-manager": manager.pk, "_save": "Save",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["cl"].formset)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.line_id, self.line.pk)
        self.assertEqual(self.employee.manager_id, self.leader.pk)

    def test_visibility_changes_in_both_directions_are_rejected(self):
        line, _ = self.other_assignment()
        self.change_status(False)
        for operation in (
            lambda: self.employee.visible_lines.add(line),
            lambda: self.employee.visible_lines.clear(),
            lambda: line.visible_employees.add(self.employee),
            lambda: self.line.visible_employees.clear(),
        ):
            with self.assertRaises(ValidationError), transaction.atomic():
                operation()
        self.assertEqual(list(self.employee.visible_lines.values_list("pk", flat=True)), [self.line.pk])

    def test_reactivation_restores_normal_assignment_permissions(self):
        line, manager = self.other_assignment()
        self.change_status(False)
        self.change_status(True)
        self.client.force_login(self.rh)
        response = self.client.post(reverse("rh_employee_update", args=[self.employee.pk]), self.rh_data(line=line.pk, manager=manager.pk))
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.line_id, line.pk)
        self.assertEqual(self.employee.manager_id, manager.pk)


class ProfileStatusAccountIsolationTests(TestCase):
    setUp = EmployeeStatusTests.setUp
    change_status = EmployeeStatusTests.change_status

    def link_legacy_leader_profile(self):
        # Employee also represents some leader profiles; those accounts must
        # remain independent of the operator status workflow.
        self.employee.user = self.leader
        self.employee.save(update_fields=["user"])

    def test_status_changes_leave_all_accounts_permissions_and_sessions_unchanged(self):
        self.link_legacy_leader_profile()
        for user in (self.leader, self.rh, self.superuser):
            Client().force_login(user)
        users = get_user_model()
        before = (
            list(users.objects.order_by("pk").values()),
            list(users.groups.through.objects.order_by("pk").values()),
            list(users.user_permissions.through.objects.order_by("pk").values()),
            list(Session.objects.order_by("pk").values()),
        )
        for active in (False, True):
            self.change_status(active)
            self.employee.refresh_from_db()
            self.assertEqual(self.employee.is_active, active)
            self.assertEqual(self.employee.user_id, self.leader.pk)
            self.assertEqual(before, (
                list(users.objects.order_by("pk").values()),
                list(users.groups.through.objects.order_by("pk").values()),
                list(users.user_permissions.through.objects.order_by("pk").values()),
                list(Session.objects.order_by("pk").values()),
            ))

    def test_previously_disabled_account_stays_disabled(self):
        self.link_legacy_leader_profile()
        self.leader.is_active = False
        self.leader.save(update_fields=["is_active"])
        for active in (False, True):
            self.change_status(active)
            self.leader.refresh_from_db()
            self.assertFalse(self.leader.is_active)

    def test_http_status_actions_ignore_obsolete_account_parameters(self):
        self.link_legacy_leader_profile()
        self.client.force_login(self.rh)
        for account_active in (True, False):
            self.leader.is_active = account_active
            self.leader.save(update_fields=["is_active"])
            for name, profile_active in (("rh_employee_delete", False), ("rh_employee_reactivate", True)):
                response = self.client.post(reverse(name, args=[self.employee.pk]), {
                    "reactivate_account": "1", "expected_user_id": self.leader.pk,
                })
                self.assertEqual(response.status_code, 302)
                self.employee.refresh_from_db()
                self.leader.refresh_from_db()
                self.assertEqual(self.employee.is_active, profile_active)
                self.assertEqual(self.leader.is_active, account_active)

    def test_leader_session_remains_usable_when_profile_becomes_inactive(self):
        self.link_legacy_leader_profile()
        client = Client()
        client.force_login(self.leader)
        session_key = client.session.session_key
        self.change_status(False)
        self.assertTrue(Session.objects.filter(pk=session_key).exists())
        self.assertEqual(client.get(reverse("employee_list")).status_code, 200)
        self.change_status(True)
        self.assertTrue(Session.objects.filter(pk=session_key).exists())
        self.assertEqual(client.get(reverse("employee_list")).status_code, 200)

    def test_user_admin_and_user_save_are_independent_of_profile_status(self):
        self.link_legacy_leader_profile()
        self.change_status(False)
        self.leader.is_active = False
        self.leader.save(update_fields=["is_active"])
        request = RequestFactory().get("/admin/")
        request.user = self.superuser
        form = admin.site._registry[get_user_model()].get_form(request, self.leader)(
            {
                "username": self.leader.username, "is_active": "on", "password": self.leader.password,
                "date_joined_0": self.leader.date_joined.strftime("%Y-%m-%d"),
                "date_joined_1": self.leader.date_joined.strftime("%H:%M:%S"),
            },
            instance=self.leader,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.leader.refresh_from_db()
        self.employee.refresh_from_db()
        self.assertTrue(self.leader.is_active)
        self.assertFalse(self.employee.is_active)

    def test_no_account_controls_are_exposed_by_the_operator_ui(self):
        self.link_legacy_leader_profile()
        self.change_status(False)
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("employee_list_rh"), {"status": "inactive"})
        self.assertNotContains(response, 'name="reactivate_account"')
        self.assertNotContains(response, 'name="expected_user_id"')
        request = RequestFactory().get("/admin/")
        request.user = self.superuser
        actions = admin.site._registry[Employee].get_actions(request)
        self.assertNotIn("reactivate_employees_and_accounts", actions)
        self.assertIn("reactivate_employees", actions)

    def test_admin_status_actions_only_change_the_profile(self):
        self.link_legacy_leader_profile()
        request = RequestFactory().post("/admin/")
        request.user = self.superuser
        model_admin = admin.site._registry[Employee]
        for action, active in (("deactivate_employees", False), ("reactivate_employees", True)):
            getattr(model_admin, action)(request, Employee.objects.filter(pk=self.employee.pk))
            self.employee.refresh_from_db()
            self.leader.refresh_from_db()
            self.assertEqual(self.employee.is_active, active)
            self.assertTrue(self.leader.is_active)
