from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import Http404
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .forms import RHTeamLeaderTrainingForm
from .models import (
    Employee, LineTransfer, MatrixEntry, ProductionLine, Task, TrainingApprovalRequest,
    TrainingQuestionnaire, TrainingRecord,
)
from .services_leader_training_bulk import submit_leader_batch, validate_leader_batch


@override_settings(ENABLE_HISTORICAL_BULK_LEADER_TRAINING=True)
class LeaderHistoricalBulkTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.supervisor = users.objects.create_user("leader-bulk-supervisor", first_name="Supervisor", last_name="One")
        self.supervisor.groups.add(Group.objects.get_or_create(name="Superviseur")[0])
        self.rh = users.objects.create_user("leader-bulk-rh")
        self.rh.groups.add(Group.objects.get_or_create(name="RH")[0])
        self.admin = users.objects.create_superuser("leader-bulk-admin", "admin@example.test", None)
        self.regular = users.objects.create_user("leader-bulk-regular")
        self.line = ProductionLine.objects.create(code="LB-A", name="Leader line A")
        self.other_line = ProductionLine.objects.create(code="LB-B", name="Leader line B")
        self.leaders = []
        for index in range(2):
            user = users.objects.create_user(f"LB-{index}", first_name=f"Leader{index}", last_name="Bulk")
            self.line.team_leaders.add(user)
            self.leaders.append(Employee.objects.create(
                user=user, matricule=user.username, first_name=user.first_name,
                last_name=user.last_name, line=self.line, hire_date=self.day(-300),
                manager=self.regular,
            ))
        self.tasks = [Task.objects.create(code=f"LB-T{index}", title=f"Leader task {index}") for index in range(2)]
        for task in self.tasks:
            task.lines.add(self.line)
        self.url = reverse("leader_historical_bulk")
        self.client.force_login(self.supervisor)

    def day(self, offset):
        return timezone.localdate() + timedelta(days=offset)

    def payload(self, *, leader=None, task=None, line=None, level=0, offset=-90, force=False):
        return {"employee": str((leader or self.leaders[0]).pk), "task": str((task or self.tasks[0]).pk),
                "line": str((line or self.line).pk), "level": str(level),
                "date": self.day(offset).isoformat(), "note": "Historical notes", "force_save": force}

    def data(self):
        return {"employees": [str(leader.pk) for leader in self.leaders],
                "events-TOTAL_FORMS": "2", "events-INITIAL_FORMS": "0",
                "events-0-line": str(self.line.pk), "events-0-task": str(self.tasks[0].pk),
                "events-0-level": "0", "events-0-date": self.day(-90).isoformat(),
                "events-1-line": str(self.line.pk), "events-1-task": str(self.tasks[1].pk),
                "events-1-level": "0", "events-1-date": self.day(-60).isoformat()}

    def preview(self, data=None):
        data = self.data() if data is None else data.copy()
        response = self.client.post(self.url, {**data, "action": "preview"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["preview_token"], response.content.decode())
        data["preview_token"] = response.context["preview_token"]
        return data

    def seed(self, level=0, offset=-100, **kwargs):
        record = TrainingRecord.objects.create(employee=self.leaders[0], task=self.tasks[0],
                    level=level, date=self.day(offset), **kwargs)
        record.lines.set([self.line])
        return record

    def test_preview_is_read_only(self):
        with CaptureQueriesContext(connection) as queries:
            self.preview()
        self.assertFalse(any(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for query in queries))
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_confirmation_creates_direct_approvals_without_requests_or_questionnaires(self):
        data = self.preview()
        response = self.client.post(self.url, {**data, "action": "confirm"})
        self.assertRedirects(response, self.url)
        self.assertEqual(TrainingRecord.objects.count(), 4)
        self.assertEqual(TrainingApprovalRequest.objects.count(), 0)
        self.assertEqual(TrainingQuestionnaire.objects.count(), 0)
        for record in TrainingRecord.objects.all():
            self.assertEqual(record.approval_status, TrainingRecord.ApprovalStatus.APPROVED)
            self.assertEqual(record.approved_by_id, self.supervisor.pk)
            self.assertIsNotNone(record.approved_at)
            self.assertEqual(list(record.lines.all()), [self.line])
            self.assertEqual(record.date, self.day(-90 if record.task_id == self.tasks[0].pk else -60))
        self.assertEqual(MatrixEntry.objects.count(), 4)

    @override_settings(ENABLE_HISTORICAL_BULK_LEADER_TRAINING=False)
    def test_disabled_feature_blocks_get_post_and_service(self):
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, self.data()).status_code, 404)
        with self.assertRaises(Http404):
            submit_leader_batch(user=self.supervisor, payloads=[self.payload()])
        response = self.client.get(reverse("rh_train_team_leader"))
        self.assertNotContains(response, self.url)

    def test_roles_and_csrf(self):
        for actor in (self.supervisor, self.rh, self.admin):
            self.client.force_login(actor)
            self.assertEqual(self.client.get(self.url).status_code, 200)
        for actor in (self.regular, self.leaders[0].user):
            self.client.force_login(actor)
            self.assertEqual(self.client.get(self.url).status_code, 403)
            with self.assertRaises(PermissionDenied):
                submit_leader_batch(user=actor, payloads=[self.payload(force=True)])
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.supervisor)
        self.assertEqual(client.post(self.url, self.data()).status_code, 403)

    def test_button_is_conditional_on_feature_and_role(self):
        self.assertContains(self.client.get(reverse("rh_train_team_leader")), self.url)
        self.client.force_login(self.regular)
        self.assertNotContains(self.client.get(reverse("rh_train_team_leader")), self.url)

    def test_all_active_leaders_visible_without_manager_mapping(self):
        response = self.client.get(self.url)
        self.assertEqual(set(response.context["selection"].fields["employees"].queryset), set(self.leaders))
        Employee.objects.filter(pk=self.leaders[1].pk).update(is_active=False)
        response = self.client.get(self.url)
        self.assertEqual(list(response.context["selection"].fields["employees"].queryset), [self.leaders[0]])

    def test_forged_operator_and_inactive_leader_rejected(self):
        operator = Employee.objects.create(matricule="LB-OP", first_name="Operator", last_name="Only")
        for employee_id in (operator.pk, self.leaders[0].pk):
            if employee_id == self.leaders[0].pk:
                Employee.objects.filter(pk=employee_id).update(is_active=False)
            response = self.client.post(self.url, {**self.data(), "employees": [employee_id], "action": "preview"})
            self.assertIn("employees", response.context["selection"].errors)
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_line_association_is_checked_even_with_force(self):
        self.tasks[0].lines.add(self.other_line)
        with self.assertRaises(ValidationError):
            submit_leader_batch(user=self.supervisor, payloads=[self.payload(line=self.other_line, force=True)])
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_task_must_belong_to_line_even_with_force(self):
        self.tasks[0].lines.remove(self.line)
        with self.assertRaises(ValidationError):
            submit_leader_batch(user=self.supervisor, payloads=[self.payload(force=True)])

    def test_real_dates_are_required_not_future_or_before_hire(self):
        for value in ("", self.day(1).isoformat(), self.day(-301).isoformat()):
            payload = {**self.payload(force=True), "date": value}
            self.assertTrue(validate_leader_batch(user=self.supervisor, payloads=[payload])[0].errors)
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_unordered_i_l_u_batch_obeys_seven_twenty_one_days(self):
        payloads = [self.payload(level=3, offset=-62), self.payload(level=0, offset=-90), self.payload(level=1, offset=-83)]
        forms = validate_leader_batch(user=self.supervisor, payloads=payloads)
        self.assertFalse(any(form.errors for form in forms), [form.errors for form in forms])
        self.assertEqual(TrainingRecord.objects.count(), 0)
        submit_leader_batch(user=self.supervisor, payloads=payloads)
        entry = MatrixEntry.objects.get()
        self.assertEqual(entry.level, 3)
        self.assertEqual(entry.last_trained, self.day(-62))

    def test_short_delays_are_rejected_and_force_keeps_existing_override(self):
        payloads = [self.payload(), self.payload(level=1, offset=-84), self.payload(level=3, offset=-64)]
        with self.assertRaises(ValidationError):
            submit_leader_batch(user=self.supervisor, payloads=payloads)
        self.assertEqual(TrainingRecord.objects.count(), 0)
        for payload in payloads:
            payload["force_save"] = True
        records = submit_leader_batch(user=self.supervisor, payloads=payloads)
        self.assertEqual(len(records), 3)
        self.assertTrue(all("force_save" in record.note for record in records))

    def test_initial_l_or_u_requires_force_and_i_to_u_cannot_skip_without_force(self):
        for level in (1, 3):
            self.assertTrue(validate_leader_batch(user=self.supervisor, payloads=[self.payload(level=level)])[0].errors)
            self.assertFalse(validate_leader_batch(user=self.supervisor, payloads=[self.payload(level=level, force=True)])[0].errors)
        self.seed()
        self.assertTrue(validate_leader_batch(user=self.supervisor, payloads=[self.payload(level=3)])[0].errors)

    def test_duplicates_in_database_or_lot_cannot_be_forced(self):
        payload = self.payload(force=True)
        with self.assertRaises(ValidationError):
            submit_leader_batch(user=self.supervisor, payloads=[payload, {**payload, "date": self.day(-80).isoformat()}])
        self.seed()
        with self.assertRaises(ValidationError):
            submit_leader_batch(user=self.supervisor, payloads=[payload])
        self.assertEqual(TrainingRecord.objects.count(), 1)

    def test_rejected_record_does_not_block_resubmission(self):
        self.seed(approval_status=TrainingRecord.ApprovalStatus.REJECTED, rejection_reason="Rejected")
        submit_leader_batch(user=self.supervisor, payloads=[self.payload()])
        self.assertEqual(TrainingRecord.objects.count(), 2)

    def test_older_higher_level_does_not_replace_newer_matrix_entry(self):
        self.seed(level=0, offset=-20)
        entry = MatrixEntry.objects.create(employee=self.leaders[0], task=self.tasks[0], level=1,
                                          last_trained=self.day(-10), note="Keep this qualification")
        before = MatrixEntry.objects.values().get(pk=entry.pk)
        submit_leader_batch(user=self.supervisor, payloads=[self.payload(level=3, force=True)])
        self.assertEqual(MatrixEntry.objects.values().get(pk=entry.pk), before)

    def test_newer_legacy_history_protects_entry_even_when_last_trained_is_missing(self):
        self.seed(level=3, offset=-20)
        entry = MatrixEntry.objects.create(employee=self.leaders[0], task=self.tasks[0], level=3)
        before = MatrixEntry.objects.values().get(pk=entry.pk)
        submit_leader_batch(user=self.supervisor, payloads=[self.payload(level=0, force=True)])
        self.assertEqual(MatrixEntry.objects.values().get(pk=entry.pk), before)

    def test_confirm_requires_unchanged_unexpired_preview(self):
        self.assertContains(self.client.post(self.url, {**self.data(), "action": "confirm"}), "Aperçu absent")
        data = self.preview()
        data["events-0-note"] = "Changed"
        self.assertContains(self.client.post(self.url, {**data, "action": "confirm"}), "Aperçu absent")
        data = self.preview()
        with patch("django.core.signing.time.time", return_value=0):
            data = self.preview()
        self.assertContains(self.client.post(self.url, {**data, "action": "confirm"}), "Aperçu absent")
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_deactivation_or_role_revocation_after_preview_blocks_confirmation(self):
        data = self.preview()
        Employee.objects.filter(pk=self.leaders[0].pk).update(is_active=False)
        self.client.post(self.url, {**data, "action": "confirm"})
        self.assertEqual(TrainingRecord.objects.count(), 0)
        self.supervisor.groups.clear()
        self.assertEqual(self.client.post(self.url, {**data, "action": "confirm"}).status_code, 403)

    def test_changed_line_membership_after_preview_blocks_confirmation(self):
        data = self.preview()
        self.line.team_leaders.remove(self.leaders[0].user)
        self.client.post(self.url, {**data, "action": "confirm"})
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_flag_disabled_after_preview_blocks_confirmation(self):
        data = self.preview()
        with override_settings(ENABLE_HISTORICAL_BULK_LEADER_TRAINING=False):
            self.assertEqual(self.client.post(self.url, {**data, "action": "confirm"}).status_code, 404)
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_atomic_rollback_preserves_all_data_on_second_failure(self):
        real_save = TrainingRecord.save
        count = 0
        def failing_save(record, *args, **kwargs):
            nonlocal count
            count += 1
            if count == 2:
                raise RuntimeError("Simulated storage failure")
            return real_save(record, *args, **kwargs)
        with patch.object(TrainingRecord, "save", failing_save):
            with self.assertRaises(RuntimeError):
                submit_leader_batch(user=self.supervisor, payloads=[self.payload(leader=leader) for leader in self.leaders])
        self.assertEqual(TrainingRecord.objects.count(), 0)
        self.assertEqual(MatrixEntry.objects.count(), 0)

    def test_assignment_and_transfer_history_unchanged(self):
        before_employees = list(Employee.objects.order_by("pk").values())
        before_transfers = list(LineTransfer.objects.order_by("pk").values())
        before_visibility = list(Employee.visible_lines.through.objects.order_by("pk").values())
        submit_leader_batch(user=self.supervisor, payloads=[self.payload()])
        self.assertEqual(list(Employee.objects.order_by("pk").values()), before_employees)
        self.assertEqual(list(LineTransfer.objects.order_by("pk").values()), before_transfers)
        self.assertEqual(list(Employee.visible_lines.through.objects.order_by("pk").values()), before_visibility)

    def test_explicit_account_is_authoritative_and_legacy_unique_match_is_supported(self):
        employee = self.leaders[0]
        Employee.objects.filter(pk=employee.pk).update(user=None)
        submit_leader_batch(user=self.supervisor, payloads=[self.payload()])
        self.assertEqual(TrainingRecord.objects.count(), 1)

    def test_ambiguous_legacy_identity_is_rejected(self):
        Employee.objects.filter(pk=self.leaders[0].pk).update(user=None)
        duplicate = get_user_model().objects.create_user("LB-DUP", first_name="Leader0", last_name="Bulk")
        self.line.team_leaders.add(duplicate)
        with self.assertRaises(ValidationError):
            submit_leader_batch(user=self.supervisor, payloads=[self.payload()])

    def test_linked_account_cannot_borrow_another_matching_accounts_line(self):
        duplicate = get_user_model().objects.create_user("LB-DUP", first_name="Leader0", last_name="Bulk")
        self.other_line.team_leaders.add(duplicate)
        self.tasks[0].lines.add(self.other_line)
        with self.assertRaises(ValidationError):
            submit_leader_batch(user=self.supervisor, payloads=[self.payload(line=self.other_line)])

    def test_existing_individual_leader_rules_still_work(self):
        form = RHTeamLeaderTrainingForm(self.payload())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(TrainingRecord.objects.count(), 0)
        self.seed()
        form = RHTeamLeaderTrainingForm(self.payload(level=1, offset=-93))
        self.assertTrue(form.is_valid(), form.errors)

    def test_batch_size_and_deleted_events(self):
        with self.assertRaises(ValidationError):
            submit_leader_batch(user=self.supervisor, payloads=[self.payload()] * 201)
        data = self.data()
        data["events-1-DELETE"] = "on"
        data = self.preview(data)
        self.client.post(self.url, {**data, "action": "confirm"})
        self.assertEqual(TrainingRecord.objects.count(), 2)

    def test_explicit_training_line_does_not_add_primary_assignment_line(self):
        self.other_line.team_leaders.add(self.leaders[0].user)
        self.tasks[0].lines.add(self.other_line)
        record = submit_leader_batch(user=self.supervisor, payloads=[self.payload(line=self.other_line)])[0]
        self.assertEqual(list(record.lines.all()), [self.other_line])
        self.leaders[0].refresh_from_db()
        self.assertEqual(self.leaders[0].line_id, self.line.pk)

    def test_other_actor_cannot_reuse_signed_preview(self):
        data = self.preview()
        self.client.force_login(self.rh)
        self.assertContains(self.client.post(self.url, {**data, "action": "confirm"}), "Aperçu absent")
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_dynamic_options_return_common_lines_and_their_tasks(self):
        self.other_line.team_leaders.add(self.leaders[0].user)
        other_task = Task.objects.create(code="LB-OTHER-T", title="Other line task")
        other_task.lines.add(self.other_line)
        url = reverse("leader_historical_bulk_options")
        single = self.client.get(url, {"employees": [self.leaders[0].pk]})
        self.assertEqual(single.status_code, 200)
        self.assertEqual({row["id"] for row in single.json()["lines"]}, {self.line.pk, self.other_line.pk})
        self.assertEqual(single.json()["tasks_by_line"][str(self.other_line.pk)][0]["id"], other_task.pk)
        common = self.client.get(url, {"employees": [leader.pk for leader in self.leaders]})
        self.assertEqual([row["id"] for row in common.json()["lines"]], [self.line.pk])
        self.assertEqual({row["id"] for row in common.json()["tasks_by_line"][str(self.line.pk)]},
                         {task.pk for task in self.tasks})
        self.assertNotIn(str(self.other_line.pk), common.json()["tasks_by_line"])
        self.assertIn("no-store", common.headers["Cache-Control"])

    def test_options_empty_selection_and_no_common_lines(self):
        url = reverse("leader_historical_bulk_options")
        self.assertEqual(self.client.get(url).json(), {"lines": [], "tasks_by_line": {}})
        self.other_line.team_leaders.add(self.leaders[1].user)
        self.line.team_leaders.remove(self.leaders[1].user)
        response = self.client.get(url, {"employees": [leader.pk for leader in self.leaders]})
        self.assertEqual(response.json(), {"lines": [], "tasks_by_line": {}})

    def test_options_enforce_roles_feature_method_and_active_selection(self):
        url = reverse("leader_historical_bulk_options")
        for value in ("invalid", "999999"):
            self.assertEqual(self.client.get(url, {"employees": [value]}).status_code, 400)
        Employee.objects.filter(pk=self.leaders[0].pk).update(is_active=False)
        self.assertEqual(self.client.get(url, {"employees": [self.leaders[0].pk]}).status_code, 400)
        self.assertEqual(self.client.post(url).status_code, 405)
        with override_settings(ENABLE_HISTORICAL_BULK_LEADER_TRAINING=False):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.regular)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_form_choices_are_filtered_on_initial_page_and_after_preview(self):
        initial = self.client.get(self.url)
        event = initial.context["events"].forms[0]
        self.assertFalse(event.fields["line"].queryset.exists())
        self.assertFalse(event.fields["task"].queryset.exists())
        self.other_line.team_leaders.add(self.leaders[0].user)
        response = self.client.post(self.url, {**self.data(), "action": "preview"})
        event = response.context["events"].forms[0]
        self.assertEqual(list(event.fields["line"].queryset), [self.line])
        self.assertEqual(set(event.fields["task"].queryset), set(self.tasks))
        self.assertTrue(response.context["preview_token"])

    def test_forged_noncommon_line_and_unrelated_task_are_rejected(self):
        self.other_line.team_leaders.add(self.leaders[0].user)
        self.tasks[0].lines.add(self.other_line)
        response = self.client.post(self.url, {**self.data(), "events-0-line": self.other_line.pk, "action": "preview"})
        self.assertIn("line", response.context["events"].forms[0].errors)
        foreign_task = Task.objects.create(code="LB-FORGED", title="Unrelated task")
        foreign_task.lines.add(self.other_line)
        response = self.client.post(self.url, {**self.data(), "events-0-task": foreign_task.pk, "action": "confirm"})
        self.assertIn("task", response.context["events"].forms[0].errors)
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_removing_task_from_line_after_preview_blocks_confirmation(self):
        data = self.preview()
        self.tasks[0].lines.remove(self.line)
        response = self.client.post(self.url, {**data, "action": "confirm"})
        self.assertFalse(response.context["preview_token"])
        self.assertIn("task", response.context["events"].forms[0].errors)
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_options_reject_ambiguous_legacy_account_without_writing_history(self):
        Employee.objects.filter(pk=self.leaders[0].pk).update(user=None)
        duplicate = get_user_model().objects.create_user("LB-AMB", first_name="Leader0", last_name="Bulk")
        self.line.team_leaders.add(duplicate)
        response = self.client.get(reverse("leader_historical_bulk_options"), {"employees": [self.leaders[0].pk]})
        self.assertEqual(response.status_code, 400)
        self.assertIn("ambigu", response.json()["error"])
        self.assertEqual(TrainingRecord.objects.count(), 0)
