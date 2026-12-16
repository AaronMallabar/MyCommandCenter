import os
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as main_app
from tasks import engine, storage


class TasksHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tasks_file = os.path.join(self.tmpdir.name, "tasks.json")
        self.projects_file = os.path.join(self.tmpdir.name, "projects.json")
        self.completions_file = os.path.join(self.tmpdir.name, "completions.json")
        self.settings_file = os.path.join(self.tmpdir.name, "settings.json")

        self.patches = [
            patch.object(storage, "BASE_DIR", self.tmpdir.name),
            patch.object(storage, "TASKS_FILE", self.tasks_file),
            patch.object(storage, "PROJECTS_FILE", self.projects_file),
            patch.object(storage, "COMPLETIONS_FILE", self.completions_file),
            patch.object(storage, "SETTINGS_FILE", self.settings_file),
            patch.object(engine, "sync_external_habit_progress", return_value={}),
        ]
        for p in self.patches:
            p.start()

        self.client = main_app.app.test_client()
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmpdir.cleanup()

    def test_state_date_validation_and_past_date(self):
        today = storage.get_today_date()
        yesterday = (today - timedelta(days=1)).isoformat()
        tomorrow = (today + timedelta(days=1)).isoformat()

        resp = self.client.get(f"/tasks/api/state?date={yesterday}")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["today"], today.isoformat())
        self.assertEqual(data["active_date"], yesterday)
        self.assertTrue(data["is_past_date"])

        resp_future = self.client.get(f"/tasks/api/state?date={tomorrow}")
        self.assertEqual(resp_future.status_code, 400)

        resp_bad = self.client.get("/tasks/api/state?date=not-a-date")
        self.assertEqual(resp_bad.status_code, 400)

    def test_complete_and_undo_for_yesterday_preserves_today_last_completed(self):
        today = storage.get_today_date()
        today_str = today.isoformat()
        yesterday_str = (today - timedelta(days=1)).isoformat()

        task = engine.create_task({
            "title": "Read 20 mins",
            "section": "habits",
            "schedule_type": "daily",
            "points": 15,
        })
        tid = task["id"]

        # Complete today first
        r_today = self.client.post(f"/tasks/api/tasks/{tid}/complete", json={"delta": 1})
        self.assertEqual(r_today.status_code, 200)
        self.assertEqual(r_today.get_json()["task"]["last_completed_date"], today_str)

        # Backfill yesterday
        r_yest = self.client.post(f"/tasks/api/tasks/{tid}/complete", json={"delta": 1, "date": yesterday_str})
        self.assertEqual(r_yest.status_code, 200)
        yest_data = r_yest.get_json()
        self.assertEqual(yest_data["task"]["last_completed_date"], today_str)
        self.assertEqual(yest_data["state"]["active_date"], yesterday_str)
        self.assertEqual(yest_data["state"]["today_summary"]["points_today"], 15)
        self.assertIsNone(yest_data["celebrate"])

        completions = storage.load_completions()
        self.assertEqual(completions[yesterday_str]["counts"].get(tid), 1)
        self.assertEqual(completions[today_str]["counts"].get(tid), 1)

        # Undo yesterday
        r_undo = self.client.post(f"/tasks/api/tasks/{tid}/complete", json={"delta": -1, "date": yesterday_str})
        self.assertEqual(r_undo.status_code, 200)
        completions_after = storage.load_completions()
        self.assertNotIn(tid, completions_after[yesterday_str]["counts"])
        self.assertEqual(completions_after[today_str]["counts"].get(tid), 1)

    def test_dismiss_yesterday_does_not_reset_today_completed_streak(self):
        today = storage.get_today_date()
        yesterday_str = (today - timedelta(days=1)).isoformat()

        task = engine.create_task({
            "title": "Stretch",
            "section": "habits",
            "schedule_type": "daily",
            "miss_behavior": "reset_streak",
            "points": 10,
        })
        tid = task["id"]

        self.client.post(f"/tasks/api/tasks/{tid}/complete", json={"delta": 1})
        r_dismiss = self.client.post(f"/tasks/api/tasks/{tid}/dismiss", json={"undo": False, "date": yesterday_str})
        self.assertEqual(r_dismiss.status_code, 200)
        self.assertGreaterEqual(r_dismiss.get_json()["task"]["streak"], 1)


if __name__ == "__main__":
    unittest.main()
