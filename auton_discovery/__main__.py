import argparse
import asyncio
import json
import time
import uuid
from typing import Dict, Tuple
from urllib.parse import urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

MAX_LINE = 16 * 1024
PROTOCOL = "auton-discovery/0.1"


def parse_endpoint(value: str) -> Tuple[str, int]:
    if "://" not in value:
        value = "tcp://" + value
    parsed = urlparse(value)
    if not parsed.hostname or not parsed.port:
        raise ValueError(f"Invalid endpoint: {value}")
    return parsed.hostname, parsed.port


class DiscoveryNode:
    def __init__(self, listen, advertise, seeds, api_host, api_port, max_peers=128, ttl=900):
        self.listen_host, self.listen_port = parse_endpoint(listen)
        self.advertise = advertise
        self.seeds = seeds
        self.node_id = str(uuid.uuid4())
        self.max_peers = max_peers
        self.ttl = ttl
        self.peers: Dict[str, dict] = {}
        self.server = None
        self.api_host = api_host
        self.api_port = api_port
        self.lock = asyncio.Lock()

    def _self_entry(self):
        return {"node_id": self.node_id, "endpoint": self.advertise}

    async def add_peer(self, peer):
        endpoint = peer.get("endpoint")
        node_id = peer.get("node_id")
        if not isinstance(endpoint, str) or not isinstance(node_id, str):
            return
        if node_id == self.node_id or len(endpoint) > 512 or len(node_id) > 128:
            return
        try:
            parse_endpoint(endpoint)
        except Exception:
            return
        async with self.lock:
            self.peers[node_id] = {"node_id": node_id, "endpoint": endpoint, "last_seen": time.time()}
            self._prune_locked()

    def _prune_locked(self):
        now = time.time()
        expired = [k for k, v in self.peers.items() if now - v["last_seen"] > self.ttl]
        for key in expired:
            self.peers.pop(key, None)
        if len(self.peers) > self.max_peers:
            oldest = sorted(self.peers.items(), key=lambda kv: kv[1]["last_seen"])
            for key, _ in oldest[:len(self.peers) - self.max_peers]:
                self.peers.pop(key, None)

    async def peer_snapshot(self):
        async with self.lock:
            self._prune_locked()
            return [{"node_id": p["node_id"], "endpoint": p["endpoint"]}
                    for p in self.peers.values()]

    async def handle_client(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=10)
            if not line or len(line) > MAX_LINE:
                return
            msg = json.loads(line.decode("utf-8"))
            if msg.get("type") not in ("HELLO", "PEERS"):
                return

            if msg["type"] == "HELLO":
                await self.add_peer({
                    "node_id": msg.get("node_id"),
                    "endpoint": msg.get("endpoint")
                })

            incoming = msg.get("peers", [])
            if isinstance(incoming, list):
                for peer in incoming[:self.max_peers]:
                    if isinstance(peer, dict):
                        await self.add_peer(peer)

            hello = {
                "type": "HELLO",
                "protocol": PROTOCOL,
                **self._self_entry()
            }
            peers = await self.peer_snapshot()
            response = {"type": "PEERS", "peers": peers[:self.max_peers]}
            writer.write((json.dumps(hello) + "\n").encode())
            writer.write((json.dumps(response) + "\n").encode())
            await writer.drain()

            # Read one optional follow-up PEERS message.
            try:
                line2 = await asyncio.wait_for(reader.readline(), timeout=1)
                if line2 and len(line2) <= MAX_LINE:
                    msg2 = json.loads(line2.decode("utf-8"))
                    if msg2.get("type") == "PEERS" and isinstance(msg2.get("peers"), list):
                        for peer in msg2["peers"][:self.max_peers]:
                            if isinstance(peer, dict):
                                await self.add_peer(peer)
            except (asyncio.TimeoutError, json.JSONDecodeError, UnicodeDecodeError):
                pass
        except (asyncio.TimeoutError, json.JSONDecodeError, UnicodeDecodeError, ConnectionError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def connect_once(self, endpoint):
        try:
            host, port = parse_endpoint(endpoint)
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5)
            hello = {"type": "HELLO", "protocol": PROTOCOL, **self._self_entry()}
            writer.write((json.dumps(hello) + "\n").encode())
            writer.write((json.dumps({"type": "PEERS", "peers": await self.peer_snapshot()}) + "\n").encode())
            await writer.drain()

            for _ in range(2):
                line = await asyncio.wait_for(reader.readline(), timeout=5)
                if not line or len(line) > MAX_LINE:
                    break
                msg = json.loads(line.decode("utf-8"))
                if msg.get("type") == "HELLO":
                    await self.add_peer({"node_id": msg.get("node_id"), "endpoint": msg.get("endpoint")})
                elif msg.get("type") == "PEERS" and isinstance(msg.get("peers"), list):
                    for peer in msg["peers"][:self.max_peers]:
                        if isinstance(peer, dict):
                            await self.add_peer(peer)
            writer.close()
            await writer.wait_closed()
        except Exception:
            return

    async def bootstrap_loop(self):
        attempted = set()
        while True:
            targets = list(self.seeds)
            targets.extend(p["endpoint"] for p in await self.peer_snapshot())
            for endpoint in targets:
                if endpoint == self.advertise:
                    continue
                await self.connect_once(endpoint)
            await asyncio.sleep(15)

    def start_api(self):
        node = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/peers":
                    data = json.dumps({
                        "node_id": node.node_id,
                        "peers": asyncio.run_coroutine_threadsafe(
                            node.peer_snapshot(), node.loop
                        ).result(timeout=3)
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                elif self.path == "/":
                    data = b"Auton Discovery Node\nGET /peers\n"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_error(404)

            def log_message(self, fmt, *args):
                return

        server = ThreadingHTTPServer((self.api_host, self.api_port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    async def run(self):
        self.loop = asyncio.get_running_loop()
        self.server = await asyncio.start_server(self.handle_client, self.listen_host, self.listen_port)
        api = self.start_api()
        print(f"Auton discovery node {self.node_id}")
        print(f"Listening: {self.listen_host}:{self.listen_port}")
        print(f"Advertised: {self.advertise}")
        print(f"Local API: http://{self.api_host}:{self.api_port}/peers")
        try:
            await asyncio.gather(self.server.serve_forever(), self.bootstrap_loop())
        finally:
            api.shutdown()
            self.server.close()
            await self.server.wait_closed()


def main():
    parser = argparse.ArgumentParser(description="Auton minimal discovery node (prototype 0.1)")
    parser.add_argument("--listen", default="0.0.0.0:8765", help="TCP listen address")
    parser.add_argument("--advertise", required=True, help="Reachable endpoint advertised to peers, host:port")
    parser.add_argument("--seed", action="append", default=[], help="Bootstrap endpoint; may be repeated")
    parser.add_argument("--api", default="127.0.0.1:8875", help="Local Agent inspection API")
    parser.add_argument("--max-peers", type=int, default=128)
    parser.add_argument("--ttl", type=int, default=900)
    args = parser.parse_args()
    api_host, api_port = parse_endpoint(args.api)
    node = DiscoveryNode(args.listen, args.advertise, args.seed, api_host, api_port,
                         max_peers=args.max_peers, ttl=args.ttl)
    asyncio.run(node.run())


if __name__ == "__main__":
    main()
