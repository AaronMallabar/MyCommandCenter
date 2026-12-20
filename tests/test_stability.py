import sys
import os
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core
from app import app
import fitness.garmin_client as gc
import fitness.routes as fitness_routes


class StabilityTests(unittest.TestCase):
    def setUp(self):
        with core._MODEL_COOLDOWN_LOCK:
            core._MODEL_COOLDOWNS.clear()

    def test_generate_gemini_content_cools_down_429_and_timeout_models(self):
        calls = []

        class FakeModels:
            def generate_content(self, model, contents, config=None):
                calls.append(model)
                if model == "gemini-4-hydrogen":
                    raise RuntimeError("429 RESOURCE_EXHAUSTED")
                if model == "gemini-3.6-flash":
                    raise TimeoutError("Request timed out")
                resp = MagicMock()
                resp.text = "ok"
                return resp

        fake_client = MagicMock()
        fake_client.models = FakeModels()

        res = core.generate_gemini_content(
            fake_client,
            "gemini-4-hydrogen",
            "hello",
            fallback_models=["gemini-3.6-flash", "gemini-2.5-flash"],
        )
        self.assertEqual(res.text, "ok")
        self.assertEqual(calls, ["gemini-4-hydrogen", "gemini-3.6-flash", "gemini-2.5-flash"])
        self.assertTrue(core.is_gemini_model_in_cooldown("gemini-4-hydrogen"))
        self.assertTrue(core.is_gemini_model_in_cooldown("gemini-3.6-flash"))

        # Next call should skip cooled-down models immediately
        calls.clear()
        res2 = core.generate_gemini_content(
            fake_client,
            "gemini-4-hydrogen",
            "hello again",
            fallback_models=["gemini-3.6-flash", "gemini-2.5-flash"],
        )
        self.assertEqual(res2.text, "ok")
        self.assertEqual(calls, ["gemini-2.5-flash"])

    def test_generate_gemini_content_respects_time_budget(self):
        calls = []

        class SlowModels:
            def generate_content(self, model, contents, config=None):
                calls.append(model)
                time.sleep(0.05)
                raise RuntimeError("503 UNAVAILABLE")

        fake_client = MagicMock()
        fake_client.models = SlowModels()

        with self.assertRaises(RuntimeError):
            core.generate_gemini_content(
                fake_client,
                "gemini-4-hydrogen",
                "hello",
                fallback_models=["gemini-3.6-flash", "gemini-3.5-flash", "gemini-2.5-flash"],
                max_total_seconds=0.04,
            )
        # Should stop after the first model exceeds the time budget
        self.assertEqual(calls, ["gemini-4-hydrogen"])

    def test_ai_insights_returns_stale_cache_and_refreshes_in_background(self):
        app.config["TESTING"] = True
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["logged_in"] = True

        orig_cache = dict(gc.ai_insights_cache)
        try:
            gc.ai_insights_cache = {
                "data": {
                    "headline": "Cached headline",
                    "metrics_signature": "old-sig",
                },
                "timestamp": time.time() - 99999,
            }
            with patch.object(fitness_routes, "get_sync_manager", return_value=MagicMock()), \
                 patch.object(fitness_routes, "compute_ai_metrics_signature", return_value="new-sig"), \
                 patch.object(fitness_routes, "_trigger_ai_insights_background_refresh") as mock_bg:
                resp = client.get("/api/ai_insights")
                self.assertEqual(resp.status_code, 200)
                payload = resp.get_json()
                self.assertEqual(payload["headline"], "Cached headline")
                self.assertTrue(payload["refreshing"])
                mock_bg.assert_called_once()
        finally:
            gc.ai_insights_cache = orig_cache


if __name__ == "__main__":
    unittest.main()
