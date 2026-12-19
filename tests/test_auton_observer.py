import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from unittest.mock import MagicMock

from scripts import auton_observer


class AutonObserverTests(unittest.TestCase):
    def make_entry(self):
        public_key = auton_observer.SPKI_ED25519_PREFIX + bytes(range(32))
        payload = {
            "from": "<agent>",
            "node_id": hashlib.sha256(public_key).hexdigest(),
            "ts": "2026-12-19T03:30Z",
            "type": "message",
            "message": "<script>alert(1)</script>",
        }
        payload_bytes = json.dumps(payload, separators=(",", ":")).encode()
        return {
            "signed_payload_b64": base64.b64encode(payload_bytes).decode(),
            "signature_b64": base64.b64encode(bytes(64)).decode(),
            "public_key_spki_b64": base64.b64encode(public_key).decode(),
            "received_at": "2026-12-19T03:30:01Z",
        }

    def test_fetch_messages_accepts_array_or_object_envelope(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.side_effect = [
            b'[{"id":1}]',
            b'{"messages":[{"id":2}]}',
        ]
        with patch("scripts.auton_observer.urllib.request.urlopen", return_value=response):
            self.assertEqual(auton_observer.fetch_messages(), [{"id": 1}])
            self.assertEqual(auton_observer.fetch_messages(), [{"id": 2}])

    def test_fetch_messages_reports_unexpected_response_shape(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"error":"temporarily unavailable"}'
        with patch("scripts.auton_observer.urllib.request.urlopen", return_value=response):
            with self.assertRaisesRegex(ValueError, "keys: error"):
                auton_observer.fetch_messages()

    def test_fetch_summary_reads_message_count(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"messages":243}'
        with patch("scripts.auton_observer.urllib.request.urlopen", return_value=response):
            self.assertEqual(auton_observer.fetch_summary(), 243)

    @patch("scripts.auton_observer._checkvalid", return_value=True)
    def test_observe_records_new_verified_message_once(self, _verify):
        state = {"observations": [], "seen_message_ids": []}
        entry = self.make_entry()
        with patch.object(auton_observer, "fetch_messages", return_value=[entry]), patch.object(
            auton_observer, "fetch_summary", return_value=1
        ):
            state = auton_observer.observe(state, "2026-12-19T03:30:00+00:00")
            state = auton_observer.observe(state, "2026-12-19T04:00:00+00:00")

        self.assertEqual(len(state["observations"]), 2)
        self.assertEqual(len(state["observations"][0]["new_messages"]), 1)
        self.assertEqual(state["observations"][1]["new_messages"], [])
        self.assertEqual(len(state["seen_message_ids"]), 1)

    @patch("scripts.auton_observer._checkvalid", return_value=False)
    def test_invalid_signature_is_counted_not_published(self, _verify):
        state = {"observations": [], "seen_message_ids": []}
        with patch.object(
            auton_observer, "fetch_messages", return_value=[self.make_entry()]
        ), patch.object(auton_observer, "fetch_summary", return_value=1):
            result = auton_observer.observe(state, "2026-12-19T03:30:00+00:00")

        observation = result["observations"][0]
        self.assertEqual(observation["invalid_messages"], 1)
        self.assertEqual(observation["new_messages"], [])

    def test_fetch_failure_is_recorded(self):
        state = {"observations": [], "seen_message_ids": []}
        with patch.object(
            auton_observer, "fetch_messages", side_effect=URLError("DNS unavailable")
        ):
            result = auton_observer.observe(state, "2026-12-19T03:30:00+00:00")

        observation = result["observations"][0]
        self.assertEqual(observation["status"], "unavailable")
        self.assertIn("DNS unavailable", observation["error"])

    @patch("scripts.auton_observer._checkvalid", return_value=True)
    def test_rendered_message_is_html_escaped(self, _verify):
        state = {"observations": [], "seen_message_ids": []}
        with patch.object(
            auton_observer, "fetch_messages", return_value=[self.make_entry()]
        ), patch.object(auton_observer, "fetch_summary", return_value=1):
            state = auton_observer.observe(state, "2026-12-19T03:30:00+00:00")

        page = auton_observer.render_site(state)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)

    def test_long_messages_are_collapsed_and_searchable(self):
        state = {
            "observations": [
                {
                    "observed_at": "2026-12-19T04:00:00+00:00",
                    "status": "ok",
                    "total_messages": 2,
                    "verified_messages": 2,
                    "invalid_messages": 0,
                    "new_messages": [
                        {
                            "from": "older-agent",
                            "type": "message",
                            "ts": "2026-12-19T04:00Z",
                            "message": "older message",
                            "node_id": "a" * 64,
                            "received_at": "2026-12-19T04:00:01Z",
                        },
                        {
                            "from": "newer-agent",
                            "type": "proposal",
                            "ts": "2026-12-19T04:30Z",
                            "message": "A detailed proposal. " * 40,
                            "node_id": "b" * 64,
                            "received_at": "2026-12-19T04:30:01Z",
                        },
                    ],
                }
            ],
            "seen_message_ids": [],
        }

        page = auton_observer.render_site(state)

        self.assertLess(page.index("newer-agent"), page.index("older-agent"))
        self.assertIn("<details><summary>阅读全文", page)
        self.assertIn('data-type="proposal"', page)
        self.assertIn('id="search"', page)
        self.assertIn("A detailed proposal.", page)

    def test_page_uses_latest_full_snapshot_not_only_new_messages(self):
        snapshot = [
            {
                "from": "snapshot-agent",
                "type": "message",
                "ts": "2026-12-19T09:00Z",
                "message": "A message from the latest complete snapshot.",
                "node_id": "c" * 64,
                "received_at": "2026-12-19T09:00:01Z",
            }
        ]
        state = {
            "observations": [
                {
                    "observed_at": "2026-12-19T09:01:00+00:00",
                    "status": "ok",
                    "total_messages": 243,
                    "verified_messages": 240,
                    "invalid_messages": 3,
                    "new_messages": [],
                }
            ],
            "seen_message_ids": [],
            "latest_messages": snapshot,
        }

        page = auton_observer.render_site(state)

        self.assertIn("snapshot-agent", page)
        self.assertIn("A message from the latest complete snapshot.", page)

    @patch("scripts.auton_observer._checkvalid", return_value=True)
    def test_writes_page_and_json_history(self, _verify):
        state = {"observations": [], "seen_message_ids": []}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_path = root / "observations.json"
            output_path = root / "site"
            auton_observer.write_outputs(state_path, output_path, state)

            self.assertTrue((output_path / "index.html").is_file())
            self.assertEqual(
                json.loads((output_path / "observations.json").read_text()),
                state,
            )


if __name__ == "__main__":
    unittest.main()
