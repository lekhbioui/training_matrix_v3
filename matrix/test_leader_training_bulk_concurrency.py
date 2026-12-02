from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, connections
from django.test import TransactionTestCase, override_settings

from .models import MatrixEntry, TrainingRecord
from .services_leader_training_bulk import submit_leader_batch
from .test_leader_training_bulk import LeaderHistoricalBulkTests


@override_settings(ENABLE_HISTORICAL_BULK_LEADER_TRAINING=True)
class LeaderHistoricalConcurrencyTests(TransactionTestCase):
    setUp = LeaderHistoricalBulkTests.setUp
    day = LeaderHistoricalBulkTests.day
    payload = LeaderHistoricalBulkTests.payload

    def test_concurrent_submissions_create_only_one_training(self):
        if connection.vendor != "sqlite" or connection.creation.is_in_memory_db(connection.settings_dict["NAME"]):
            self.skipTest("Requires an isolated file SQLite test database.")
        payload = self.payload()
        barrier = Barrier(2)
        def submit():
            try:
                actor = get_user_model().objects.get(pk=self.supervisor.pk)
                barrier.wait(timeout=15)
                submit_leader_batch(user=actor, payloads=[payload])
                return "created"
            except (ValidationError, DatabaseError):
                return "refused"
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda unused: submit(), range(2)))
        self.assertEqual(sorted(results), ["created", "refused"])
        self.assertEqual(TrainingRecord.objects.count(), 1)
        self.assertEqual(MatrixEntry.objects.count(), 1)
