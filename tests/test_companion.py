import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as main_app
from companion import engine as companion_engine
from companion import history_tools


class CompanionTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_settings_file = companion_engine.SETTINGS_FILE
        self.orig_cache_file = companion_engine.AI_CACHE_FILE
        self.orig_memory_file = companion_engine.MEMORY_FILE
        self.orig_garmin_dir = companion_engine.GARMIN_CACHE_DIR
        self.orig_food_logs = companion_engine.FOOD_LOGS_FILE
        self.orig_tasks_dir = companion_engine.TASKS_CACHE_DIR
        self.orig_newspaper_dir = companion_engine.NEWSPAPER_CACHE_DIR

        companion_engine.SETTINGS_FILE = os.path.join(self.tmpdir.name, "settings.json")
        companion_engine.AI_CACHE_FILE = os.path.join(self.tmpdir.name, "ai_cache.json")
        companion_engine.MEMORY_FILE = os.path.join(self.tmpdir.name, "memory.json")
        companion_engine.GARMIN_CACHE_DIR = os.path.join(self.tmpdir.name, "garmin_cache")
        companion_engine.FOOD_LOGS_FILE = os.path.join(self.tmpdir.name, "food_logs.json")
        companion_engine.TASKS_CACHE_DIR = os.path.join(self.tmpdir.name, "tasks")
        companion_engine.NEWSPAPER_CACHE_DIR = os.path.join(self.tmpdir.name, "newspaper")

        self.client = main_app.app.test_client()
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True

    def tearDown(self):
        companion_engine.SETTINGS_FILE = self.orig_settings_file
        companion_engine.AI_CACHE_FILE = self.orig_cache_file
        companion_engine.MEMORY_FILE = self.orig_memory_file
        companion_engine.GARMIN_CACHE_DIR = self.orig_garmin_dir
        companion_engine.FOOD_LOGS_FILE = self.orig_food_logs
        companion_engine.TASKS_CACHE_DIR = self.orig_tasks_dir
        companion_engine.NEWSPAPER_CACHE_DIR = self.orig_newspaper_dir
        self.tmpdir.cleanup()

    def test_settings_validation_all_personalities_animals_and_modes(self):
        for p in companion_engine.VALID_PERSONALITIES:
            with self.subTest(personality=p):
                resp = self.client.put(
                    "/api/companion/settings",
                    json={"personality": p, "render_mode": "3d", "roam_mode": "sidebars"},
                )
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertEqual(data["settings"]["personality"], p)
                self.assertEqual(data["settings"]["render_mode"], "3d")
                self.assertEqual(data["settings"]["roam_mode"], "sidebars")
                self.assertIn(data["active_personality"], companion_engine.CONCRETE_PERSONALITIES)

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
                self.assertIn(data["active_animal"], companion_engine.CONCRETE_ANIMALS)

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

    def test_random_identity_resolution_deterministic_per_seed(self):
        self.client.put(
            "/api/companion/settings",
            json={"animal": "random", "personality": "random"},
        )
        r1 = self.client.get("/api/companion?seed=alpha123").get_json()
        r2 = self.client.get("/api/companion?seed=alpha123").get_json()
        self.assertEqual(r1["settings"]["animal"], "random")
        self.assertEqual(r1["settings"]["personality"], "random")
        self.assertEqual(r1["active_animal"], r2["active_animal"])
        self.assertEqual(r1["active_personality"], r2["active_personality"])
        self.assertIn(r1["active_animal"], companion_engine.CONCRETE_ANIMALS)
        self.assertIn(r1["active_personality"], companion_engine.CONCRETE_PERSONALITIES)

        seen_animals = set()
        seen_pers = set()
        for i in range(25):
            st = self.client.get(f"/api/companion?seed=seed_{i}").get_json()
            seen_animals.add(st["active_animal"])
            seen_pers.add(st["active_personality"])
        self.assertGreater(len(seen_animals), 1)
        self.assertGreater(len(seen_pers), 1)

    def test_memory_crud_and_chat_auto_memory(self):
        # Initially empty
        r0 = self.client.get("/api/companion/memory")
        self.assertEqual(r0.status_code, 200)
        self.assertEqual(r0.get_json()["memories"], [])

        # Add via POST
        r_add = self.client.post("/api/companion/memory", json={"text": "Target bedtime 10:30pm"})
        self.assertEqual(r_add.status_code, 201)
        mems = r_add.get_json()["memories"]
        self.assertEqual(len(mems), 1)
        mem_id = mems[0]["id"]

        # Chat explicit "Remember that ..." works even without GEMINI_API_KEY
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            r_chat = self.client.post(
                "/api/companion/chat",
                json={"message": "Remember that my left knee is sore this week", "history": []},
            )
            self.assertEqual(r_chat.status_code, 200)
            cdata = r_chat.get_json()
            self.assertEqual(cdata["remembered"], "my left knee is sore this week")
            self.assertEqual(cdata["memories_count"], 2)

        # Delete first memory
        r_del = self.client.delete(f"/api/companion/memory/{mem_id}")
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(len(r_del.get_json()["memories"]), 1)

    def test_quick_water_endpoint(self):
        resp = self.client.post("/api/companion/quick_water", json={"ounces": 16, "seed": "w1", "page": "fitness"})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertAlmostEqual(data["water"]["hydration_oz"], 16.0, places=1)
        self.assertAlmostEqual(data["companion"]["stats"]["hydration_oz"], 16.0, places=1)

        resp2 = self.client.post("/api/companion/quick_water", json={"ounces": 16, "seed": "w1", "page": "fitness"})
        self.assertEqual(resp2.status_code, 200)
        self.assertAlmostEqual(resp2.get_json()["water"]["hydration_oz"], 32.0, places=1)

    def test_7day_trends_and_page_context_in_ai_context(self):
        today = date.today()
        yday = today - timedelta(days=1)
        steps_dir = os.path.join(companion_engine.GARMIN_CACHE_DIR, "steps")
        os.makedirs(steps_dir, exist_ok=True)
        with open(os.path.join(steps_dir, f"{yday.strftime('%Y-%m')}.json"), "w", encoding="utf-8") as f:
            json.dump({yday.isoformat(): {"totalSteps": 9500, "stepGoal": 10000}}, f)

        trends = companion_engine._load_7day_trends(today)
        self.assertEqual(trends["avg_steps_7d"], 9500)

        settings = companion_engine.load_companion_settings()
        fitness = companion_engine._load_fitness_state(today.isoformat())
        nutrition = companion_engine._load_today_nutrition(today.isoformat(), 500, fitness)
        task_data = companion_engine._load_tasks_state()
        ctx = companion_engine._build_ai_context(
            settings,
            fitness,
            nutrition,
            task_data,
            memories=[{"id": "1", "text": "Knee sore"}],
            trends_7d=trends,
            page_context="tasks:today",
        )
        self.assertEqual(ctx["page_context"], "tasks:today")
        self.assertEqual(ctx["memories"], ["Knee sore"])
        self.assertEqual(ctx["trends_7d"]["avg_steps_7d"], 9500)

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
            "overdue_tasks": [{"id": "t1", "title": "Pay utility bill", "days_overdue": 2, "section": "work"}],
            "pending_today": [{"id": "t2", "title": "Read 20 mins", "section": "habits", "times_per_day": 1, "today_count": 0}],
            "completed_today": [{"title": "Morning stretch"}],
            "pending_habits": [{"id": "t2", "title": "Read 20 mins", "section": "habits", "times_per_day": 1, "today_count": 0}],
            "urgent_chores": [],
            "weekly_goals": [],
            "active_work": [],
            "task_score_pct": 60,
        }

        thoughts = set()
        for p in companion_engine.CONCRETE_PERSONALITIES:
            brain = companion_engine._build_fallback_brain(p, "happy", fitness, nutrition, task_data)
            self.assertTrue(brain["thought"])
            self.assertGreaterEqual(len(brain["nudges"]), 1)
            self.assertEqual(len(brain["pet_lines"]), 3)
            for nudge in brain["nudges"]:
                self.assertIn(nudge["action_url"], companion_engine.VALID_ACTION_URLS)
            thoughts.add(brain["thought"])

        self.assertEqual(len(thoughts), len(companion_engine.CONCRETE_PERSONALITIES))

    def test_chat_fallback_personality_styles(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            for p in ("coach", "scientist", "strategist", "witty", "clippy"):
                self.client.put("/api/companion/settings", json={"personality": p})
                resp = self.client.post("/api/companion/chat", json={"message": "How's my deficit?", "history": []})
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertTrue(data["reply"])
                self.assertFalse(data["ai_powered"])

    def test_templates_include_v7_companion_assets(self):
        for route in ("/", "/fitness", "/newspaper/", "/tasks/"):
            with self.subTest(route=route):
                resp = self.client.get(route)
                self.assertEqual(resp.status_code, 200)
                html = resp.get_data(as_text=True)
                self.assertIn("css/companion.css?v=7", html)
                self.assertIn("js/companion_3d.js?v=7", html)
                self.assertIn("js/companion.js?v=7", html)

    def _seed_sample_history(self):
        garmin_dir = companion_engine.GARMIN_CACHE_DIR
        acts_dir = os.path.join(garmin_dir, "activities")
        weight_dir = os.path.join(garmin_dir, "weight")
        os.makedirs(acts_dir, exist_ok=True)
        os.makedirs(weight_dir, exist_ok=True)

        with open(os.path.join(garmin_dir, "excluded_activities.json"), "w", encoding="utf-8") as f:
            json.dump(["999"], f)

        with open(os.path.join(acts_dir, "2026-10.json"), "w", encoding="utf-8") as f:
            json.dump({
                "2026-10-12": [
                    {
                        "activityId": 101,
                        "activityName": "October Gravel Ride",
                        "activityType": {"typeKey": "cycling"},
                        "startTimeLocal": "2026-10-12 08:00:00",
                        "distance": 32186.9,
                        "duration": 3600,
                        "elevationGain": 304.8,
                        "calories": 850,
                        "averageHR": 148,
                        "averagePower": 225,
                    },
                    {
                        "activityId": 999,
                        "activityName": "Excluded Duplicate Ride",
                        "activityType": {"typeKey": "cycling"},
                        "startTimeLocal": "2026-10-12 09:00:00",
                        "distance": 50000,
                        "duration": 5000,
                    },
                ],
            }, f)

        with open(os.path.join(acts_dir, "2026-11.json"), "w", encoding="utf-8") as f:
            json.dump({
                "2026-11-20": [
                    {
                        "activityId": 102,
                        "activityName": "Turkey Trot 5K",
                        "activityType": {"typeKey": "running"},
                        "startTimeLocal": "2026-11-20 08:30:00",
                        "distance": 5000.0,
                        "duration": 1320,
                        "elevationGain": 40.0,
                        "calories": 380,
                        "averageHR": 165,
                    }
                ]
            }, f)

        with open(os.path.join(garmin_dir, "personal_bests_details.json"), "w", encoding="utf-8") as f:
            json.dump({
                "101": {"power": {"1200": {"value": 268}, "5": {"value": 640}}, "pace": {}, "is_bike": True},
                "102": {"power": {}, "pace": {"5k": {"value": 1315}, "1mi": {"value": 405}}, "is_run": True},
            }, f)

        with open(os.path.join(weight_dir, "2026-11.json"), "w", encoding="utf-8") as f:
            json.dump({f"2026-11-{d:02d}": {"weight": 80000 - d * 100} for d in range(1, 26)}, f)

        with open(companion_engine.FOOD_LOGS_FILE, "w", encoding="utf-8") as f:
            json.dump([
                {"date": "2026-11-18", "name": "Salmon Bowl", "calories": 650, "protein_g": 45},
                {"date": "2026-11-19", "name": "Chicken Burrito", "calories": 720, "protein_g": 52},
            ], f)

        os.makedirs(companion_engine.TASKS_CACHE_DIR, exist_ok=True)
        with open(os.path.join(companion_engine.TASKS_CACHE_DIR, "tasks.json"), "w", encoding="utf-8") as f:
            json.dump([
                {
                    "id": "ch1",
                    "title": "Change furnace filter",
                    "section": "house",
                    "status": "active",
                    "last_completed_date": "2026-11-01",
                    "total_completions": 4,
                    "streak": 4,
                    "best_streak": 4,
                }
            ], f)
        with open(os.path.join(companion_engine.TASKS_CACHE_DIR, "completions.json"), "w", encoding="utf-8") as f:
            json.dump({"2026-11-01": {"counts": {"ch1": 1}, "points": 25, "completed_count": 1}}, f)

        ed_dir = os.path.join(companion_engine.NEWSPAPER_CACHE_DIR, "editions")
        os.makedirs(ed_dir, exist_ok=True)
        with open(os.path.join(ed_dir, "2026-11-20.json"), "w", encoding="utf-8") as f:
            json.dump({
                "date": "2026-11-20",
                "lead_story": {"headline": "Clean Fusion Milestone", "summary": "Net energy gain repeated."},
                "morning_briefing": ["Fusion milestone confirmed"],
                "deep_dives": [{"title": "Battery Chemistry 2026"}],
            }, f)

    def test_all_six_history_tools_and_security_guardrails(self):
        self._seed_sample_history()
        dirs = companion_engine._get_history_dirs()
        today = date(2026, 12, 8)

        # 1. Workouts (>45d triggers monthly rollup, excludes id 999)
        wk = history_tools.query_workouts({"start_date": "2026-10-01", "end_date": "2026-12-08"}, dirs, today)
        self.assertEqual(wk["total_workouts"], 2)
        self.assertIn("monthly_rollup", wk)
        self.assertAlmostEqual(wk["total_distance_mi"], 23.1, places=1)

        # 2. Personal bests
        pbs = history_tools.query_personal_bests({"period": "lifetime", "sport": "all"}, dirs, today)
        self.assertEqual(pbs["run"]["fastest_5k"]["time"], "21:55")
        self.assertEqual(pbs["bike"]["power_curve_watts"]["20m"]["watts"], 268)

        # 3. Health history (>21d uses trend_buckets)
        hlth = history_tools.query_health_history({"metric": "weight", "start_date": "2026-11-01", "end_date": "2026-12-08"}, dirs, today)
        self.assertEqual(hlth["days_with_data"], 25)
        self.assertIn("trend_buckets", hlth)
        self.assertLess(hlth["net_change"], 0)

        # 4. Nutrition history (range + keyword search)
        nut_kw = history_tools.query_nutrition_history({"start_date": "2026-11-01", "end_date": "2026-12-08", "food_keyword": "salmon"}, dirs, today)
        self.assertEqual(nut_kw["total_occurrences"], 1)
        self.assertEqual(nut_kw["last_eaten_date"], "2026-11-18")

        # 5. Task history
        tsk = history_tools.query_task_history({"keyword": "furnace", "start_date": "2026-10-01", "end_date": "2026-12-08"}, dirs, today)
        self.assertEqual(tsk["matching_tasks"][0]["last_completed_date"], "2026-11-01")

        # 6. Newspaper archive + path traversal protection
        np_ok = history_tools.query_newspaper_archive({"date_str": "2026-11-20"}, dirs, today)
        self.assertTrue(np_ok["found"])
        self.assertEqual(np_ok["edition"]["lead_headline"], "Clean Fusion Milestone")

        np_bad = history_tools.query_newspaper_archive({"date_str": "../../.env"}, dirs, today)
        self.assertIn("error", np_bad)

        # Dispatcher caps at 3 calls and ignores unknown tools
        results, labels = history_tools.execute_history_tool_calls(
            [
                {"tool": "read_env_secret", "args": {}},
                {"tool": "query_personal_bests", "args": {}},
                {"tool": "query_workouts", "args": {}},
                {"tool": "query_task_history", "args": {"keyword": "furnace"}},
                {"tool": "query_nutrition_history", "args": {}},
            ],
            dirs,
            today,
        )
        self.assertEqual(len(results), 3)
        self.assertEqual(labels, ["Personal Bests", "Workouts", "Task History"])

    def test_chat_one_hop_vs_two_hop_tool_routing(self):
        self._seed_sample_history()
        from newspaper import engine as np_engine

        # 1-hop fast path (everyday question)
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False):
            with mock.patch.object(
                np_engine,
                "_call_gemini_json",
                return_value=({"reply": "Your deficit is right on pace today!", "mood": "happy", "remember": None}, "mock"),
            ) as mock_call:
                resp = self.client.post("/api/companion/chat", json={"message": "How is my deficit today?", "history": []})
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertEqual(mock_call.call_count, 1)
                self.assertEqual(data["looked_up"], [])
                self.assertEqual(data["reply"], "Your deficit is right on pace today!")

        # 2-hop lookup path (historical question)
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False):
            with mock.patch.object(
                np_engine,
                "_call_gemini_json",
                side_effect=[
                    ({"tool_calls": [{"tool": "query_task_history", "args": {"keyword": "furnace"}}]}, "mock"),
                    ({"reply": "You last changed the furnace filter on 2026-11-01.", "mood": "happy", "remember": None}, "mock"),
                ],
            ) as mock_call:
                resp = self.client.post("/api/companion/chat", json={"message": "When did I last change the furnace filter?", "history": []})
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertEqual(mock_call.call_count, 2)
                self.assertEqual(data["looked_up"], ["Task History"])
                self.assertIn("2026-11-01", data["reply"])

        # Offline fallback historical lookup
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            resp = self.client.post("/api/companion/chat", json={"message": "When did I last change the furnace filter?", "history": []})
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()
            self.assertEqual(data["looked_up"], ["Task History"])
            self.assertIn("2026-11-01", data["reply"])


if __name__ == "__main__":
    unittest.main()
