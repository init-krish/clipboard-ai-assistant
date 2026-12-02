import unittest
from unittest.mock import patch, MagicMock

import main


class TestKeyPoolAndFailover(unittest.TestCase):
    def test_parse_reset_seconds(self):
        self.assertAlmostEqual(main.parse_reset_seconds("150ms"), 0.15)
        self.assertAlmostEqual(main.parse_reset_seconds("1.42s"), 1.42)
        self.assertAlmostEqual(main.parse_reset_seconds("2m30s"), 150.0)
        self.assertAlmostEqual(main.parse_reset_seconds("2m"), 120.0)
        self.assertAlmostEqual(main.parse_reset_seconds(""), 30.0)

    def test_extract_keys_dedup_and_env(self):
        cfg = {"api_keys": ["k1", " k2 ", "k1"], "api_key": "k3"}
        self.assertEqual(main.extract_keys_from_config(cfg), ["k1", "k2", "k3"])

    def test_failover_on_429(self):
        pool = main.KeyPool(["k_rate_limited", "k_good"])

        resp_429 = MagicMock()
        resp_429.status_code = 429
        resp_429.headers = {"retry-after": "10"}

        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.headers = {
            "x-ratelimit-remaining-tokens": "5000",
            "x-ratelimit-remaining-requests": "50",
            "x-ratelimit-reset-tokens": "1s",
        }
        resp_200.json.return_value = {
            "choices": [{"message": {"content": "42"}}]
        }

        with patch.object(
            main.requests.Session, "post", side_effect=[resp_429, resp_200]
        ) as mock_post:
            ans = main.query_llm_text("6 * 7", main.DEFAULT_CONFIG, pool)
            self.assertEqual(ans, "42")
            self.assertEqual(mock_post.call_count, 2)


if __name__ == "__main__":
    unittest.main()
