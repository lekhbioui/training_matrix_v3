from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .forms import TrainingRecordForm
from .models import (
    Employee, LineTransfer, MatrixEntry, ProductionLine, Task, TrainingApprovalRequest,
    TrainingQuestion, TrainingQuestionAnswer, TrainingQuestionnaire, TrainingRecord,
)
from .services_training_entry import submit_training_batch, validate_training_payloads


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", RH_EMAILS=["rh@example.test"])
class HistoricalTrainingBulkTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.leader = users.objects.create_user("bulk-leader", first_name="Chef", last_name="Bulk")
        self.other = users.objects.create_user("bulk-other")
        self.admin = users.objects.create_superuser("bulk-admin", "admin@example.test", None)
        self.line = ProductionLine.objects.create(code="BULK-A", name="Ligne A")
        self.other_line = ProductionLine.objects.create(code="BULK-B", name="Ligne B")
        self.line.team_leaders.add(self.leader)
        self.employees = [Employee.objects.create(
            matricule=f"BULK-{index}", first_name=f"Operator{index}", last_name="Bulk",
            manager=self.leader, line=self.line, hire_date=self.day(-200),
        ) for index in range(2)]
        self.tasks = [Task.objects.create(code=f"BULK-T{index}", title=f"Task {index}") for index in range(2)]
        for employee in self.employees:
            employee.visible_lines.add(self.line)
        for task in self.tasks:
            task.lines.add(self.line)
        self.question = TrainingQuestion.objects.create(text="Consignes comprises ?", level=0,
            line=self.line, is_required=True, is_blocking=True, expected_boolean=True)
        self.client.force_login(self.leader)
        self.url = reverse("historical_training_bulk")

    def day(self, days):
        return timezone.localdate() + timedelta(days=days)

    def data(self):
        return {
            "line": str(self.line.pk), "employees": [str(employee.pk) for employee in self.employees],
            "events-TOTAL_FORMS": "2", "events-INITIAL_FORMS": "0",
            "events-MIN_NUM_FORMS": "1", "events-MAX_NUM_FORMS": "20",
            "events-0-task": str(self.tasks[0].pk), "events-0-level": "0",
            "events-0-date": self.day(-60).isoformat(),
            "events-1-task": str(self.tasks[1].pk), "events-1-level": "0",
            "events-1-date": self.day(-45).isoformat(),
        }

    def questionnaires(self, data=None):
        data = self.data() if data is None else data.copy()
        response = self.client.post(self.url, {**data, "action": "questionnaires"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["entries"])
        for index, entry in enumerate(response.context["entries"]):
            data[f"answers-{index}-context"] = entry["questionnaire_token"]
            data[f"answers-{index}-training_question_{self.question.pk}"] = "1"
            data[f"answers-{index}-training_question_{self.question.pk}_comment"] = f"Commentaire {index}"
        return data

    def preview(self, data=None):
        data = self.questionnaires() if data is None else data
        response = self.client.post(self.url, {**data, "action": "preview"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["preview_token"], response.content.decode())
        data["preview_token"] = response.context["preview_token"]
        return data

    def payload(self, employee=None, task=None, level=0, date=None):
        return {"employee": str((employee or self.employees[0]).pk), "task": str((task or self.tasks[0]).pk),
                "line": str(self.line.pk), "level": str(level), "date": (date or self.day(-60)).isoformat(),
                f"training_question_{self.question.pk}": "1"}

    def approved(self, level, date, employee=None):
        record = TrainingRecord.objects.create(employee=employee or self.employees[0], task=self.tasks[0],
            level=level, date=date, approval_status=TrainingRecord.ApprovalStatus.APPROVED)
        record.lines.set([self.line])
        return record

    def test_get_and_setup_do_not_write(self):
        self.assertContains(self.client.get(self.url), "Saisie historique groupée")
        self.assertEqual(self.client.post(self.url, {**self.data(), "action": "setup"}).status_code, 200)
        self.assertEqual(TrainingRecord.objects.count(), 0)
        self.assertEqual(TrainingApprovalRequest.objects.count(), 0)

    def test_preview_has_individual_questionnaires_and_no_writes(self):
        self.preview()
        self.assertEqual(TrainingRecord.objects.count(), 0)
        self.assertEqual(TrainingQuestionnaire.objects.count(), 0)
        self.assertEqual(TrainingApprovalRequest.objects.count(), 0)

    def test_confirmation_creates_all_dates_snapshots_and_pending_requests(self):
        data = self.preview()
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            response = self.client.post(self.url, {**data, "action": "confirm"})
        self.assertRedirects(response, reverse("training_requests_list"), fetch_redirect_response=False)
        self.assertEqual(len(callbacks), 4)
        self.assertEqual(TrainingRecord.objects.count(), 4)
        self.assertEqual(TrainingApprovalRequest.objects.filter(approved__isnull=True).count(), 4)
        self.assertEqual(TrainingQuestionnaire.objects.count(), 4)
        self.assertEqual(TrainingQuestionAnswer.objects.count(), 4)
        self.assertEqual(MatrixEntry.objects.count(), 0)
        for record in TrainingRecord.objects.all():
            expected = self.day(-60 if record.task_id == self.tasks[0].pk else -45)
            self.assertEqual(record.date, expected)
            self.assertEqual(record.approval_status, TrainingRecord.ApprovalStatus.PENDING)
            self.assertEqual(list(record.lines.all()), [self.line])
            self.assertEqual(record.questionnaire.answers.get().question_text_snapshot, self.question.text)
        self.assertEqual(set(TrainingQuestionAnswer.objects.values_list("comment", flat=True)),
                         {f"Commentaire {index}" for index in range(4)})

    def test_login_role_and_csrf_are_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.leader)
        self.assertEqual(csrf.post(self.url, self.data()).status_code, 403)
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_forbidden_line_operator_task_and_inactive_operator(self):
        outsider = Employee.objects.create(matricule="OUT", first_name="Out", last_name="Side", manager=self.other, line=self.line)
        foreign_task = Task.objects.create(code="OUT-T", title="Foreign")
        foreign_task.lines.add(self.other_line)
        inactive = Employee.objects.create(matricule="OFF", first_name="Off", last_name="Line", manager=self.leader, line=self.line, is_active=False)
        for changes in ({"line": self.other_line.pk}, {"employees": [outsider.pk]},
                        {"employees": [inactive.pk]}, {"events-0-task": foreign_task.pk}):
            with self.subTest(changes=changes):
                response = self.client.post(self.url, {**self.data(), **changes, "action": "preview"})
                self.assertFalse(response.context["preview_token"])
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_permission_and_status_rechecked_after_preview(self):
        data = self.preview()
        Employee.objects.filter(pk=self.employees[0].pk).update(is_active=False)
        response = self.client.post(self.url, {**data, "action": "confirm"})
        self.assertFalse(response.context["preview_token"])
        self.assertEqual(TrainingRecord.objects.count(), 0)
        Employee.objects.filter(pk=self.employees[0].pk).update(is_active=True)
        Employee.objects.filter(pk=self.employees[0].pk).update(manager=self.other)
        self.client.post(self.url, {**data, "action": "confirm"})
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_confirmation_requires_unchanged_signed_preview(self):
        data = self.questionnaires()
        response = self.client.post(self.url, {**data, "action": "confirm"})
        self.assertContains(response, "Aperçu absent")
        data = self.preview(data)
        data[f"answers-0-training_question_{self.question.pk}_comment"] = "Changed"
        self.assertContains(self.client.post(self.url, {**data, "action": "confirm"}), "Aperçu absent")
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_changed_identity_requires_questionnaire_reload(self):
        data = self.questionnaires()
        data["events-0-date"] = self.day(-61).isoformat()
        response = self.client.post(self.url, {**data, "action": "preview"})
        self.assertContains(response, "Rechargez les questionnaires")
        self.assertFalse(response.context["preview_token"])

    def test_changed_question_configuration_requires_reload(self):
        data = self.preview()
        TrainingQuestion.objects.filter(pk=self.question.pk).update(text="New question")
        response = self.client.post(self.url, {**data, "action": "confirm"})
        self.assertContains(response, "Rechargez les questionnaires")
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_duplicate_in_batch_is_rejected_even_with_different_date(self):
        data = self.data()
        data["events-1-task"] = data["events-0-task"]
        response = self.client.post(self.url, {**self.questionnaires(data), "action": "preview"})
        self.assertContains(response, "Doublon dans le lot")
        self.assertFalse(response.context["preview_token"])
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_existing_duplicate_and_repeated_confirmation_are_rejected(self):
        data = self.preview()
        self.assertEqual(self.client.post(self.url, {**data, "action": "confirm"}).status_code, 302)
        self.assertEqual(self.client.post(self.url, {**data, "action": "confirm"}).status_code, 200)
        self.assertEqual(TrainingRecord.objects.count(), 4)

    def test_questionnaire_required_and_blocking_answers(self):
        for answer in ("", "0"):
            data = self.questionnaires()
            data[f"answers-0-training_question_{self.question.pk}"] = answer
            response = self.client.post(self.url, {**data, "action": "preview"})
            self.assertFalse(response.context["preview_token"])
        self.assertEqual(TrainingQuestionAnswer.objects.count(), 0)

    def test_historical_future_and_hire_delays(self):
        for day in (self.day(1), self.day(-199)):
            forms = validate_training_payloads(user=self.leader, payloads=[self.payload(date=day)])
            self.assertTrue(forms[0].errors)
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_l_requires_approved_i_and_seven_days(self):
        record = self.approved(0, self.day(-80))
        record.approval_status = TrainingRecord.ApprovalStatus.PENDING
        record.save(update_fields=["approval_status"])
        payload = self.payload(level=1, date=self.day(-60))
        self.assertTrue(validate_training_payloads(user=self.leader, payloads=[payload])[0].errors)
        record.approval_status = TrainingRecord.ApprovalStatus.APPROVED
        record.save(update_fields=["approval_status"])
        too_early = self.payload(level=1, date=self.day(-74))
        self.assertTrue(validate_training_payloads(user=self.leader, payloads=[too_early])[0].errors)
        self.assertFalse(validate_training_payloads(user=self.leader, payloads=[payload])[0].errors)
        self.assertEqual(TrainingApprovalRequest.objects.count(), 0)

    def test_u_requires_approved_l_and_twenty_one_days(self):
        self.assertTrue(validate_training_payloads(user=self.leader, payloads=[self.payload(level=3)])[0].errors)
        self.approved(1, self.day(-80))
        self.assertTrue(validate_training_payloads(user=self.leader, payloads=[self.payload(level=3, date=self.day(-60))])[0].errors)
        self.assertFalse(validate_training_payloads(user=self.leader, payloads=[self.payload(level=3, date=self.day(-59))])[0].errors)
        self.assertEqual(TrainingApprovalRequest.objects.count(), 0)

    def test_dependent_levels_cannot_approve_each_other_in_same_batch(self):
        with self.assertRaises(ValidationError):
            submit_training_batch(user=self.leader, payloads=[self.payload(), self.payload(level=1, date=self.day(-45))])
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_l_and_u_clean_have_no_database_writes(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.approved(0, self.day(-100))
        form_l = TrainingRecordForm(self.payload(level=1, date=self.day(-80)), user=self.leader)
        with CaptureQueriesContext(connection) as queries:
            self.assertTrue(form_l.is_valid(), form_l.errors)
        self.assertFalse(any(q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for q in queries))
        self.approved(1, self.day(-80))
        for level, task in ((3, self.tasks[0]), (0, self.tasks[1])):
            form = TrainingRecordForm(self.payload(level=level, task=task, date=self.day(-59)), user=self.leader)
            with CaptureQueriesContext(connection) as queries:
                self.assertTrue(form.is_valid(), form.errors)
            self.assertFalse(any(q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for q in queries))
        self.assertEqual(TrainingRecord.objects.count(), 2)
        self.assertEqual(TrainingApprovalRequest.objects.count(), 0)

    def test_pending_orphan_request_blocks_duplicate(self):
        TrainingApprovalRequest.objects.create(employee=self.employees[0], task=self.tasks[0], line=self.line,
            requested_level=0, requested_by=self.leader, training_date=self.day(-70))
        with self.assertRaises(ValidationError):
            submit_training_batch(user=self.leader, payloads=[self.payload()])
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_atomic_rollback_including_questionnaires_and_notifications(self):
        original = TrainingRecordForm._save_questionnaire_for_record
        count = 0
        def fail_second(form, record):
            nonlocal count
            count += 1
            original(form, record)
            if count == 2:
                raise RuntimeError("Simulated persistence failure")
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with patch.object(TrainingRecordForm, "_save_questionnaire_for_record", fail_second):
                with self.assertRaises(RuntimeError):
                    submit_training_batch(user=self.leader, payloads=[self.payload(employee=employee) for employee in self.employees])
        self.assertEqual(callbacks, [])
        self.assertEqual(TrainingRecord.objects.count(), 0)
        self.assertEqual(TrainingQuestionnaire.objects.count(), 0)
        self.assertEqual(TrainingQuestionAnswer.objects.count(), 0)
        self.assertEqual(TrainingApprovalRequest.objects.count(), 0)

    def test_transfer_history_qualification_and_current_assignment_preserved(self):
        employee = self.employees[0]
        self.other_line.team_leaders.add(self.leader)
        employee.visible_lines.add(self.other_line)
        self.tasks[0].lines.add(self.other_line)
        old = self.approved(3, self.day(-100))
        entry = MatrixEntry.objects.create(employee=employee, task=self.tasks[0], level=3, last_trained=old.date)
        before_employee = Employee.objects.values().get(pk=employee.pk)
        before_visible = set(employee.visible_lines.values_list("pk", flat=True))
        before_transfers = list(LineTransfer.objects.values())
        before_record = TrainingRecord.objects.values().get(pk=old.pk)
        before_entry = MatrixEntry.objects.values().get(pk=entry.pk)
        payload = self.payload()
        payload["line"] = str(self.other_line.pk)
        approval = submit_training_batch(user=self.leader, payloads=[payload])[0]
        self.assertEqual(list(approval.training_record.lines.all()), [self.other_line])
        self.assertEqual(Employee.objects.values().get(pk=employee.pk), before_employee)
        self.assertEqual(set(employee.visible_lines.values_list("pk", flat=True)), before_visible)
        self.assertEqual(list(LineTransfer.objects.values()), before_transfers)
        self.assertEqual(TrainingRecord.objects.values().get(pk=old.pk), before_record)
        self.assertEqual(MatrixEntry.objects.values().get(pk=entry.pk), before_entry)

    def test_old_line_requires_current_management_and_visibility(self):
        employee = self.employees[0]
        employee.visible_lines.add(self.other_line)
        self.tasks[0].lines.add(self.other_line)
        payload = self.payload()
        payload["line"] = str(self.other_line.pk)
        with self.assertRaises(ValidationError):
            submit_training_batch(user=self.leader, payloads=[payload])
        self.other_line.team_leaders.add(self.leader)
        employee.visible_lines.remove(self.other_line)
        with self.assertRaises(ValidationError):
            submit_training_batch(user=self.leader, payloads=[payload])
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_single_entry_uses_same_explicit_service_for_l(self):
        self.approved(0, self.day(-80))
        response = self.client.post(reverse("training_record_create"), self.payload(level=1))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(TrainingApprovalRequest.objects.get().requested_level, 1)
        self.assertEqual(TrainingRecord.objects.filter(approval_status=TrainingRecord.ApprovalStatus.PENDING).count(), 1)

    def test_limits_and_deleted_rows(self):
        too_many = {**self.data(), "events-TOTAL_FORMS": "10000"}
        response = self.client.post(self.url, {**too_many, "action": "preview"})
        self.assertFalse(response.context["preview_token"])
        data = self.data()
        data["events-1-DELETE"] = "on"
        data = self.preview(self.questionnaires(data))
        self.assertEqual(self.client.post(self.url, {**data, "action": "confirm"}).status_code, 302)
        self.assertEqual(TrainingRecord.objects.count(), 2)

    def test_rh_approval_of_old_lower_level_keeps_higher_qualification(self):
        from .services_training_approval import approve_training_request
        old = self.approved(3, self.day(-20))
        entry = MatrixEntry.objects.create(employee=self.employees[0], task=self.tasks[0], level=3,
                                           last_trained=old.date, note="Keep higher qualification")
        self.other_line.team_leaders.add(self.leader)
        self.employees[0].visible_lines.add(self.other_line)
        self.tasks[0].lines.add(self.other_line)
        payload = self.payload()
        payload["line"] = str(self.other_line.pk)
        approval = submit_training_batch(user=self.leader, payloads=[payload])[0]
        approve_training_request(request_id=approval.pk, user=self.admin)
        entry.refresh_from_db()
        self.assertEqual(entry.level, 3)
        self.assertEqual(entry.last_trained, old.date)
        self.assertEqual(entry.note, "Keep higher qualification")

    def test_empty_level_i_questionnaire_remains_approvable(self):
        from .services_training_approval import approve_training_request
        self.question.delete()
        approval = submit_training_batch(user=self.leader, payloads=[self.payload()])[0]
        self.assertTrue(approval.training_record.questionnaire.is_compliant)
        self.assertEqual(approval.training_record.questionnaire.answers.count(), 0)
        approve_training_request(request_id=approval.pk, user=self.admin, allow_missing_plan=True)
        self.assertEqual(MatrixEntry.objects.get().last_trained, self.day(-60))

    def test_nonblocking_question_keeps_existing_level_i_compliance(self):
        from .services_training_approval import approve_training_request
        self.question.is_blocking = False
        self.question.save(update_fields=["is_blocking"])
        payload = self.payload()
        payload[f"training_question_{self.question.pk}"] = "0"
        payload[f"training_question_{self.question.pk}_comment"] = "Historical observation"
        approval = submit_training_batch(user=self.leader, payloads=[payload])[0]
        self.assertTrue(approval.training_record.questionnaire.is_compliant)
        self.assertFalse(approval.training_record.questionnaire.answers.get().is_compliant)
        approve_training_request(request_id=approval.pk, user=self.admin, allow_missing_plan=True)

    def test_rendered_preview_keeps_unique_input_names_and_answers(self):
        from html.parser import HTMLParser
        class Controls(HTMLParser):
            def __init__(self):
                super().__init__()
                self.controls = []
            def handle_starttag(self, tag, attrs):
                if tag in {"input", "select", "textarea"}:
                    self.controls.append(dict(attrs))
        data = self.questionnaires()
        response = self.client.post(self.url, {**data, "action": "preview"})
        controls = Controls()
        controls.feed(response.content.decode())
        for index in range(4):
            name = f"answers-{index}-training_question_{self.question.pk}"
            selected = [control for control in controls.controls
                        if control.get("name") == name and "checked" in control]
            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0]["value"], "1")
        self.assertNotIn(f"training_question_{self.question.pk}", [control.get("name") for control in controls.controls])

    def test_l_approval_still_requires_its_training_plan(self):
        from .services_training_approval import approve_training_request
        self.approved(0, self.day(-100))
        approval = submit_training_batch(user=self.leader, payloads=[self.payload(level=1)])[0]
        with self.assertRaises(ValidationError):
            approve_training_request(request_id=approval.pk, user=self.admin)
        approval.refresh_from_db()
        self.assertIsNone(approval.approved)
        self.assertEqual(approval.training_record.approval_status, TrainingRecord.ApprovalStatus.PENDING)

    def test_expired_preview_is_rejected_without_writes(self):
        import time
        data = self.questionnaires()
        with patch("django.core.signing.time.time", return_value=time.time() - 1801):
            data = self.preview(data)
        response = self.client.post(self.url, {**data, "action": "confirm"})
        self.assertContains(response, "Aperçu absent")
        self.assertEqual(TrainingRecord.objects.count(), 0)

    def test_operator_filter_starts_empty_without_a_line(self):
        response = self.client.get(self.url)
        self.assertFalse(response.context["selection"].fields["employees"].queryset.exists())
        self.assertNotContains(response, str(self.employees[0]))
        self.assertContains(response, reverse("historical_training_bulk_options"))

    def test_options_only_include_current_active_authorized_operators(self):
        from .services_employee_admin import transfer_employee
        self.other_line.team_leaders.add(self.leader)
        old = self.approved(3, self.day(-90))
        transfer_employee(employee_id=self.employees[0].pk, to_line=self.other_line,
                          manager=self.leader, user=self.admin)
        self.assertTrue(self.employees[0].visible_lines.filter(pk=self.line.pk).exists())
        outsider = Employee.objects.create(matricule="FILTER-OTHER", first_name="Other", last_name="Operator",
                                          manager=self.other, line=self.line)
        outsider.visible_lines.add(self.line)
        inactive = Employee.objects.create(matricule="FILTER-OFF", first_name="Inactive", last_name="Operator",
                                          manager=self.leader, line=self.line)
        inactive.visible_lines.add(self.line)
        Employee.objects.filter(pk=inactive.pk).update(is_active=False)
        leader_profile = Employee.objects.create(matricule="FILTER-LEADER", first_name="Chef", last_name="Bulk",
                                                user=self.leader, manager=self.leader, line=self.line)
        leader_profile.visible_lines.add(self.line)
        invisible = Employee.objects.create(matricule="FILTER-HIDDEN", first_name="Hidden", last_name="Operator",
                                           manager=self.leader, line=self.line)
        before_records = list(TrainingRecord.objects.order_by("pk").values())
        before_transfers = list(LineTransfer.objects.order_by("pk").values())
        url = reverse("historical_training_bulk_options")
        response = self.client.get(url, {"line": self.line.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in response.json()["employees"]], [self.employees[1].pk])
        self.assertEqual({row["id"] for row in response.json()["tasks"]}, {task.pk for task in self.tasks})
        self.assertIn("no-store", response.headers["Cache-Control"])
        moved = self.client.get(url, {"line": self.other_line.pk})
        self.assertEqual([row["id"] for row in moved.json()["employees"]], [self.employees[0].pk])
        self.assertEqual(list(TrainingRecord.objects.order_by("pk").values()), before_records)
        self.assertEqual(list(LineTransfer.objects.order_by("pk").values()), before_transfers)
        self.assertEqual(TrainingRecord.objects.get(pk=old.pk).level, 3)
        self.assertFalse(invisible.visible_lines.exists())

    def test_options_endpoint_checks_login_role_line_and_method(self):
        url = reverse("historical_training_bulk_options")
        self.assertEqual(self.client.get(url, {"line": self.other_line.pk}).status_code, 403)
        for value in ("", "invalid", "0", "-1"):
            with self.subTest(value=value):
                self.assertEqual(self.client.get(url, {"line": value}).status_code, 400)
        self.assertEqual(self.client.post(url, {"line": self.line.pk}).status_code, 405)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url, {"line": self.line.pk}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(url, {"line": self.line.pk}).status_code, 302)

    def test_post_cannot_select_operator_visible_only_through_old_line(self):
        from .services_employee_admin import transfer_employee
        self.other_line.team_leaders.add(self.leader)
        transfer_employee(employee_id=self.employees[0].pk, to_line=self.other_line,
                          manager=self.leader, user=self.admin)
        for action in ("questionnaires", "preview", "confirm"):
            response = self.client.post(self.url, {**self.data(), "action": action})
            self.assertIn("employees", response.context["selection"].errors)
            self.assertFalse(response.context["entries"])
        self.assertEqual(TrainingRecord.objects.count(), 0)
        self.assertEqual(TrainingApprovalRequest.objects.count(), 0)

    def test_transfer_after_preview_blocks_confirmation_without_changing_history(self):
        from .services_employee_admin import transfer_employee
        data = self.preview()
        self.other_line.team_leaders.add(self.leader)
        transfer_employee(employee_id=self.employees[0].pk, to_line=self.other_line,
                          manager=self.leader, user=self.admin)
        before = list(LineTransfer.objects.order_by("pk").values())
        response = self.client.post(self.url, {**data, "action": "confirm"})
        self.assertIn("employees", response.context["selection"].errors)
        self.assertEqual(TrainingRecord.objects.count(), 0)
        self.assertEqual(list(LineTransfer.objects.order_by("pk").values()), before)

    def test_grouped_service_rechecks_assignment_under_lock(self):
        self.other_line.team_leaders.add(self.leader)
        self.employees[0].visible_lines.add(self.other_line)
        self.tasks[0].lines.add(self.other_line)
        payload = self.payload()
        payload["line"] = str(self.other_line.pk)
        with self.assertRaises(ValidationError):
            submit_training_batch(user=self.leader, payloads=[payload], require_current_line=True)
        self.assertEqual(TrainingRecord.objects.count(), 0)
        # The individual path still accepts an authorized historical visible line.
        response = self.client.post(reverse("training_record_create"), payload)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list(TrainingRecord.objects.get().lines.all()), [self.other_line])

    def test_ajax_free_setup_loads_current_operators_before_selection(self):
        data = self.data()
        data.pop("employees")
        response = self.client.post(self.url, {**data, "action": "setup"})
        self.assertEqual(set(response.context["selection"].fields["employees"].queryset), set(self.employees))
        self.assertEqual(set(response.context["events"].forms[0].fields["task"].queryset), set(self.tasks))

    def test_page_query_line_and_superuser_filter_follow_primary_assignment(self):
        self.client.force_login(self.admin)
        moved = Employee.objects.create(matricule="FILTER-ADMIN", first_name="Admin", last_name="Filter",
                                       manager=self.other, line=self.other_line)
        moved.visible_lines.add(self.line, self.other_line)
        response = self.client.get(self.url, {"line": self.line.pk})
        self.assertNotIn(moved, response.context["selection"].fields["employees"].queryset)
        response = self.client.get(reverse("historical_training_bulk_options"), {"line": self.other_line.pk})
        self.assertEqual([row["id"] for row in response.json()["employees"]], [moved.pk])
