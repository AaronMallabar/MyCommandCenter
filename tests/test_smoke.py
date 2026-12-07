import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as main_app


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.client = main_app.app.test_client()

    def test_unauthenticated_access(self):
        self.assertEqual(self.client.get("/login").status_code, 200)
        for path in ("/", "/fitness", "/newspaper/", "/tasks/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 302)
        for api_path in ("/api/companion", "/api/dashboard_bootstrap", "/newspaper/api/edition", "/tasks/api/state"):
            with self.subTest(api_path=api_path):
                self.assertEqual(self.client.get(api_path).status_code, 401)

    def test_authenticated_endpoints(self):
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True

        endpoints = [
            "/",
            "/fitness",
            "/api/home_summary",
            "/api/settings",
            "/api/companion",
            "/api/ai_insights",
            "/api/sync_status",
            "/api/dashboard_bootstrap",
            "/api/nutrition/logs",
            "/api/personal_bests",
            "/newspaper/",
            "/newspaper/api/edition",
            "/tasks/",
            "/tasks/api/state",
        ]
        for path in endpoints:
            with self.subTest(path=path):
                resp = self.client.get(path)
                self.assertEqual(resp.status_code, 200, f"{path} returned {resp.status_code}")


if __name__ == "__main__":
    unittest.main()
