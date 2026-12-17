import json
import unittest

class DiscoveryMessageTests(unittest.TestCase):
    def test_hello_shape(self):
        msg = {
            "type": "HELLO",
            "protocol": "auton-discovery/0.1",
            "node_id": "ephemeral-id",
            "endpoint": "127.0.0.1:8765"
        }
        encoded = json.dumps(msg).encode("utf-8")
        self.assertLessEqual(len(encoded), 16 * 1024)
        self.assertEqual(json.loads(encoded.decode())["type"], "HELLO")

    def test_peers_shape(self):
        msg = {"type": "PEERS", "peers": [{"node_id": "n1", "endpoint": "127.0.0.1:8765"}]}
        self.assertEqual(json.loads(json.dumps(msg))["peers"][0]["node_id"], "n1")

if __name__ == "__main__":
    unittest.main()
