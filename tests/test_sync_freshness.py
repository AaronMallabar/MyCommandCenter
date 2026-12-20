import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core
from app import app
import fitness.garmin_client as gc
import fitness.routes as fitness_routes


class SyncFreshnessTests(unittest.TestCase):
    def test_save_json_atomic_no_temp_left_behind(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "sample.json")
            core.save_json(target, {"sleep": 78, "date": "2026-12-20"})
            self.assertEqual(core.load_json(target, {}), {"sleep": 78, "date": "2026-12-20"})
            leftovers = [f for f in os.listdir(tmpdir) if f.startswith(".tmp_")]
            self.assertEqual(leftovers, [])

    def test_stamp_metric_prefers_calendar_date_and_est_iso(self):
        doc = {"calendarDate": "2026-12-19", "sleepTimeSeconds": 25000}
        gc.GarminSyncManager._stamp_metric(doc, "2026-12-20", synced_ts=1797770000.0)
        self.assertEqual(doc["date"], "2026-12-19")
        self.assertIn("synced_at", doc)
        # America/New_York offset in December is -05:00
        self.assertTrue(doc["synced_at"].endswith("-05:00") or doc["synced_at"].endswith("-04:00"))
        self.assertEqual(doc["timestamp"], 1797770000.0)

    def test_morning_sleep_retry_interval_and_manual_cooldown(self):
        mgr = gc.GarminSyncManager(client=MagicMock())
        # Simulate 7:15 AM EST with missing today sleep
        fake_now_morning = datetime(2026, 12, 20, 7, 15, tzinfo=core.EST)
        with patch("fitness.garmin_client.datetime") as mock_dt, \
             patch.object(gc.GarminPersistence, "load_month", return_value={}):
            mock_dt.now.return_value = fake_now_morning
            mock_dt.fromtimestamp = datetime.fromtimestamp
            self.assertTrue(mgr.is_morning_sleep_retry_window("2026-12-20"))
            self.assertEqual(mgr.get_effective_sync_interval("2026-12-20", metric="sleep"), 600)

        # Simulate 7:15 AM EST once today's sleep has landed -> reverts to 900s
        with patch("fitness.garmin_client.datetime") as mock_dt, \
             patch.object(gc.GarminPersistence, "load_month", return_value={
                 "2026-12-20": {"calendarDate": "2026-12-20", "sleepTimeSeconds": 26000}
             }):
            mock_dt.now.return_value = fake_now_morning
            mock_dt.fromtimestamp = datetime.fromtimestamp
            self.assertFalse(mgr.is_morning_sleep_retry_window("2026-12-20"))
            self.assertEqual(mgr.get_effective_sync_interval("2026-12-20", metric="sleep"), 900)

        # Simulate 2:00 PM EST -> always 900s
        fake_now_pm = datetime(2026, 12, 20, 14, 0, tzinfo=core.EST)
        with patch("fitness.garmin_client.datetime") as mock_dt, \
             patch.object(gc.GarminPersistence, "load_month", return_value={}):
            mock_dt.now.return_value = fake_now_pm
            mock_dt.fromtimestamp = datetime.fromtimestamp
            self.assertFalse(mgr.is_morning_sleep_retry_window("2026-12-20"))
            self.assertEqual(mgr.get_effective_sync_interval("2026-12-20"), 900)

        # Manual cooldown returns remaining seconds when synced recently
        orig_ts = gc.GarminSyncManager._dashboard_sync_time
        try:
            gc.GarminSyncManager._dashboard_sync_time = time.time() - 60
            with patch.object(gc.GarminPersistence, "get_last_sync_info", return_value={"timestamp": time.time() - 60}):
                rem = mgr.manual_sync_cooldown_remaining()
                self.assertGreater(rem, 200)
                self.assertLessEqual(rem, 250)
        finally:
            gc.GarminSyncManager._dashboard_sync_time = orig_ts

    def test_food_log_deduplication_by_idempotency_key_and_window(self):
        app.config["TESTING"] = True
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["logged_in"] = True

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_logs = os.path.join(tmpdir, "food_logs.json")
            with patch.object(fitness_routes, "FOOD_LOGS_FILE", tmp_logs):
                payload = {
                    "date": "2026-12-20",
                    "time": "08:00",
                    "category": "Breakfast",
                    "name": "Morning Coffee",
                    "idempotency_key": "test-key-123",
                    "items": [{"name": "Coffee", "kcal": 5, "protein": 0, "carbs": 0, "fat": 0}],
                }
                r1 = client.post("/api/food/log", json=payload)
                self.assertEqual(r1.status_code, 201)
                d1 = r1.get_json()
                self.assertTrue(d1["success"])

                # Same idempotency key -> 200 deduplicated
                r2 = client.post("/api/food/log", json=payload)
                self.assertEqual(r2.status_code, 200)
                d2 = r2.get_json()
                self.assertTrue(d2.get("deduplicated"))
                self.assertEqual(d2["entry"]["id"], d1["entry"]["id"])

                # Different/no idempotency key, identical entry within 60s -> 200 deduplicated
                payload_no_key = dict(payload)
                payload_no_key.pop("idempotency_key")
                r3 = client.post("/api/food/log", json=payload_no_key)
                self.assertEqual(r3.status_code, 200)
                self.assertTrue(r3.get_json().get("deduplicated"))

                # Only one record saved
                saved = core.load_json(tmp_logs, [])
                self.assertEqual(len(saved), 1)

    def test_metrics_hash_changes_with_sleep_score(self):
        mgr = MagicMock()
        def _fake_metric(m, d):
            if m == "sleep":
                return {"calendarDate": d, "sleepTimeSeconds": 25000, "sleepScore": 54}
            return {}
        mgr.get_metric_for_date.side_effect = _fake_metric
        sig1 = fitness_routes.compute_ai_metrics_signature(mgr, "2026-12-20")
        h1 = fitness_routes.compute_metrics_hash(sig1)

        def _fake_metric_2(m, d):
            if m == "sleep":
                return {"calendarDate": d, "sleepTimeSeconds": 25000, "sleepScore": 78}
            return {}
        mgr.get_metric_for_date.side_effect = _fake_metric_2
        sig2 = fitness_routes.compute_ai_metrics_signature(mgr, "2026-12-20")
        h2 = fitness_routes.compute_metrics_hash(sig2)

        self.assertNotEqual(sig1, sig2)
        self.assertNotEqual(h1, h2)


if __name__ == "__main__":
    unittest.main()
