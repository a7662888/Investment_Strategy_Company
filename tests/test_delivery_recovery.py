import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
import run_postclose_guard as guard
import run_daily_email as mailer
from run_ledger_outcomes import verified_session

NOW = datetime(2026,12,22,9,tzinfo=timezone.utc)
DAY = "2026-12-22"

class DeliveryTests(unittest.TestCase):
    @patch.dict(os.environ, {"GITHUB_DATA_REPO": "test"})
    @patch("company.model.durable_document.load_document")
    def test_guard_verifies_delivery(self, read):
        read.return_value = ({"last_sent_date": DAY}, {"durable": True})
        self.assertTrue(guard.delivery_complete(DAY,NOW))
        self.assertTrue(mailer.already_sent_today(DAY))
        read.return_value = ({"last_sent_date":"2026-12-21"}, {"durable":True})
        self.assertFalse(guard.delivery_complete(DAY,NOW))
        self.assertIsNone(mailer.already_sent_today(DAY))
        for case in [({"pending_date":DAY},{"durable":True}), (None,{"durable":False})]:
            read.return_value = case
            with self.assertRaises(RuntimeError):
                guard.delivery_complete(DAY,NOW)
            with self.assertRaises(RuntimeError):
                mailer.already_sent_today(DAY)

    @patch("company.model.current_state.load_current_state")
    def test_reuse_only_current_durable_session(self, read):
        read.return_value = ({"as_of":DAY},{"durable":True})
        self.assertEqual(verified_session(NOW),DAY)
        for case in [({"as_of":DAY},{"durable":False}),({"as_of":"2026-12-21"},{"durable":True})]:
            read.return_value = case
            with self.assertRaises(RuntimeError):
                verified_session(NOW)
