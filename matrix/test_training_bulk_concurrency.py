"""Run against an isolated file SQLite database to exercise actual write locks."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from .models import Employee, ProductionLine, Task, TrainingApprovalRequest, TrainingRecord
from .services_training_entry import submit_training_batch


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", RH_EMAILS=[])
class HistoricalTrainingConcurrencyTests(TransactionTestCase):
    def test_concurrent_batches_cannot_create_duplicate_training(self):
        if connection.vendor != "sqlite" or connection.creation.is_in_memory_db(connection.settings_dict["NAME"]):
            self.skipTest("Requires an isolated file SQLite test database.")
        user = get_user_model().objects.create_user("concurrent-bulk-leader", first_name="Chef", last_name="Concurrent")
        line = ProductionLine.objects.create(code="CONC-BULK", name="Concurrency")
        line.team_leaders.add(user)
        employee = Employee.objects.create(matricule="CONC-BULK-1", first_name="Operator", last_name="One", manager=user, line=line)
        employee.visible_lines.add(line)
        task = Task.objects.create(code="CONC-BULK-T", title="Concurrent task")
        task.lines.add(line)
        payload = {"employee": str(employee.pk), "task": str(task.pk), "line": str(line.pk),
                   "level": "0", "date": (timezone.localdate() - timedelta(days=30)).isoformat()}
        barrier = Barrier(2)
        def submit():
            try:
                actor = get_user_model().objects.get(pk=user.pk)
                barrier.wait(timeout=15)
                submit_training_batch(user=actor, payloads=[payload])
                return "created"
            except (ValidationError, DatabaseError):
                return "refused"
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda unused: submit(), range(2)))
        self.assertEqual(sorted(results), ["created", "refused"])
        self.assertEqual(TrainingRecord.objects.count(), 1)
        self.assertEqual(TrainingApprovalRequest.objects.count(), 1)
