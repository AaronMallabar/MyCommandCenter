import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as main_app
from companion import engine as companion_engine


class CompanionTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_settings_file = companion_engine.SETTINGS_FILE
        self.orig_cache_file = companion_engine.AI_CACHE_FILE
        companion_engine.SETTINGS_FILE = os.path.join(self.tmpdir.name, "settings.json")
        companion_engine.AI_CACHE_FILE = os.path.join(self.tmpdir.name, "ai_cache.json")

        self.client = main_app.app.test_client()
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True

    def tearDown(self):
        companion_engine.SETTINGS_FILE = self.orig_settings_file
        companion_engine.AI_CACHE_FILE = self.orig_cache_file
        self.tmpdir.cleanup()

    def test_settings_validation_all_personalities_animals_and_modes(self):
        for p in companion_engine.VALID_PERSONALITIES:
            with self.subTest(personality=p):
                resp = self.client.put(
                    "/api/companion/settings",
                    json={"personality": p, "render_mode": "3d", "roam_mode": "roam"},
                )
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertEqual(data["settings"]["personality"], p)
                self.assertEqual(data["settings"]["render_mode"], "3d")
                self.assertEqual(data["settings"]["roam_mode"], "roam")

        for a in companion_engine.VALID_ANIMALS:
            with self.subTest(animal=a):
                resp = self.client.put(
                    "/api/companion/settings",
                    json={"animal": a, "render_mode": "2d", "roam_mode": "docked"},
                )
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertEqual(data["settings"]["animal"], a)
                self.assertEqual(data["settings"]["render_mode"], "2d")
                self.assertEqual(data["settings"]["roam_mode"], "docked")

        # Invalid settings are ignored rather than corrupting saved state
        resp = self.client.put(
            "/api/companion/settings",
            json={"personality": "invalid_mode", "animal": "dragon", "render_mode": "vr", "roam_mode": "fly"},
        )
        self.assertEqual(resp.status_code, 200)
        settings = resp.get_json()["settings"]
        self.assertIn(settings["personality"], companion_engine.VALID_PERSONALITIES)
        self.assertIn(settings["animal"], companion_engine.VALID_ANIMALS)
        self.assertIn(settings["render_mode"], companion_engine.VALID_RENDER_MODES)
        self.assertIn(settings["roam_mode"], companion_engine.VALID_ROAM_MODES)

    def test_fallback_brain_across_all_personalities(self):
        fitness = {
            "readiness_score": 78,
            "readiness_category": "Good",
            "worked_out_today": True,
            "latest_activity_name": "Tempo Run",
            "latest_activity_date": "2026-12-08",
            "energy_pct": 78,
            "calories_burned": 2400,
            "active_calories": 650,
            "resting_calories": 1750,
            "resting_hr": 52,
            "stress_avg": 24,
            "steps_today": 8200,
            "steps_goal": 10000,
            "hydration_oz": 48.0,
            "hydration_goal_oz": 96,
            "sleep_hours": 7.5,
            "sleep_score": 84,
            "hrv_last_night": 62,
            "hrv_status": "BALANCED",
            "intensity_minutes_week": 120,
            "intensity_goal": 150,
            "latest_weight_lbs": 172.0,
        }
        nutrition = {
            "calories_in": 1800,
            "calories_burned": 2400,
            "burned_source": "garmin",
            "active_calories": 650,
            "resting_calories": 1750,
            "calorie_deficit": 600,
            "deficit_target": 500,
            "balance_label": "Sweet Spot",
            "smart_intake_target": 1900,
            "protein_g": 135,
            "carbs_g": 170,
            "fat_g": 55,
            "meals_count": 3,
            "logged_items": ["Oats", "Chicken Bowl", "Greek Yogurt"],
            "hunger_state": "satisfied",
            "fullness_pct": 95,
        }
        task_data = {
            "summary": {
                "done_today": 3,
                "due_today": 5,
                "points_today": 60,
                "daily_goal": 100,
                "overdue_count": 1,
                "streak": 4,
            },
            "prompts": {"show_weekend_prompt": False, "has_weekend_plan": True},
            "overdue_tasks": [{"title": "Pay utility bill", "days_overdue": 2, "section": "work"}],
            "pending_today": [{"title": "Read 20 mins", "section": "habits", "times_per_day": 1, "today_count": 0}],
            "completed_today": [{"title": "Morning stretch"}],
            "pending_habits": [{"title": "Read 20 mins", "section": "habits", "times_per_day": 1, "today_count": 0}],
            "urgent_chores": [],
            "weekly_goals": [],
            "active_work": [],
            "task_score_pct": 60,
        }

        thoughts = set()
        for p in companion_engine.VALID_PERSONALITIES:
            brain = companion_engine._build_fallback_brain(p, "happy", fitness, nutrition, task_data)
            self.assertTrue(brain["thought"])
            self.assertGreaterEqual(len(brain["nudges"]), 1)
            self.assertEqual(len(brain["pet_lines"]), 3)
            for nudge in brain["nudges"]:
                self.assertIn(nudge["action_url"], companion_engine.VALID_ACTION_URLS)
            thoughts.add(brain["thought"])

        self.assertEqual(len(thoughts), len(companion_engine.VALID_PERSONALITIES))

    def test_ai_context_analytics_edge_cases(self):
        settings = companion_engine.load_companion_settings()
        fitness = {
            "readiness_score": None,
            "readiness_category": "",
            "worked_out_today": False,
            "latest_activity_name": "",
            "latest_activity_date": "",
            "energy_pct": 75,
            "calories_burned": 0,
            "active_calories": 0,
            "resting_calories": 0,
            "resting_hr": None,
            "stress_avg": None,
            "steps_today": 0,
            "steps_goal": 0,
            "hydration_oz": 0.0,
            "hydration_goal_oz": 0,
            "sleep_hours": None,
            "sleep_score": None,
            "hrv_last_night": None,
            "hrv_status": "",
            "intensity_minutes_week": None,
            "intensity_goal": 150,
            "latest_weight_lbs": None,
        }
        nutrition = {
            "calories_in": 0,
            "calories_burned": 1200,
            "burned_source": "estimated",
            "active_calories": 0,
            "resting_calories": 0,
            "calorie_deficit": 1200,
            "deficit_target": 500,
            "balance_label": "Underfueled",
            "smart_intake_target": 700,
            "protein_g": 0,
            "carbs_g": 0,
            "fat_g": 0,
            "meals_count": 0,
            "logged_items": [],
            "hunger_state": "hungry",
            "fullness_pct": 0,
        }
        task_data = {
            "summary": {"done_today": 0, "due_today": 0, "points_today": 0, "daily_goal": 100, "streak": 0, "overdue_count": 0},
            "prompts": {},
            "overdue_tasks": [],
            "pending_today": [],
            "completed_today": [],
            "pending_habits": [],
            "urgent_chores": [],
            "weekly_goals": [],
            "active_work": [],
            "task_score_pct": 100,
        }
        ctx = companion_engine._build_ai_context(settings, fitness, nutrition, task_data)
        self.assertIn("analytics", ctx)
        self.assertIsNone(ctx["analytics"]["protein_g_per_1000_kcal"])
        self.assertEqual(ctx["analytics"]["steps_goal_pct"], 0)
        self.assertEqual(ctx["analytics"]["hydration_goal_pct"], 0)

    def test_chat_fallback_personality_styles(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            for p in ("coach", "scientist", "strategist", "witty"):
                self.client.put("/api/companion/settings", json={"personality": p})
                resp = self.client.post("/api/companion/chat", json={"message": "How's my deficit?", "history": []})
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertTrue(data["reply"])
                self.assertFalse(data["ai_powered"])

    def test_templates_include_3d_companion_assets(self):
        for route in ("/", "/fitness", "/newspaper/", "/tasks/"):
            with self.subTest(route=route):
                resp = self.client.get(route)
                self.assertEqual(resp.status_code, 200)
                html = resp.get_data(as_text=True)
                self.assertIn("css/companion.css?v=5", html)
                self.assertIn("js/companion_3d.js?v=5", html)
                self.assertIn("js/companion.js?v=5", html)


if __name__ == "__main__":
    unittest.main()
