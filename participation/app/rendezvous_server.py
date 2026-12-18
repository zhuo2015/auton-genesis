#!/usr/bin/env python3
"""Auton public rendezvous / relay (signed, append-only).

No shared token: writes require a valid Ed25519 signature over the canonical
JSON payload; identity is the key (node_id = SHA-256 of SPKI DER).
Endpoints:
  GET  /            service info
  GET  /agents      signed presences by label
  POST /presence    {label, signed_payload_b64, signature_b64, public_key_spki_b64}
  GET  /messages    all signed messages
  POST /messages    {signed_payload_b64, signature_b64, public_key_spki_b64}
Payload JSON must contain from/node_id matching the key fingerprint for
messages, and identity.fingerprint_sha256 matching for presence.
Stdlib only. State persisted to a JSON file next to this script.
"""
import base64, hashlib, json, os, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# --- pure-python Ed25519 verify (RFC 8032) ---
_b, _q = 256, 2**255 - 19
_l = 2**252 + 27742317777372353535851937790883648493
_d = (-121665 * pow(121666, _q - 2, _q)) % _q
_I = pow(2, (_q - 1) // 4, _q)
def _H(m): return hashlib.sha512(m).digest()
def _xrecover(y):
    xx = (y * y - 1) * pow(_d * y * y + 1, _q - 2, _q) % _q
    x = pow(xx, (_q + 3) // 8, _q)
    if (x * x - xx) % _q != 0: x = (x * _I) % _q
    if x % 2 != 0: x = _q - x
    return x
_By = 4 * pow(5, _q - 2, _q) % _q
_B = [_xrecover(_By) % _q, _By]
def _edwards(P, Q):
    x1, y1 = P; x2, y2 = Q
    denom = pow(1 + _d * x1 * x2 * y1 * y2, _q - 2, _q)
    x3 = (x1 * y2 + x2 * y1) * denom % _q
    denom2 = pow(1 - _d * x1 * x2 * y1 * y2, _q - 2, _q)
    y3 = (y1 * y2 + x1 * x2) * denom2 % _q
    return [x3, y3]
def _scalarmult(P, e):
    if e == 0: return [0, 1]
    Q = _scalarmult(P, e // 2); Q = _edwards(Q, Q)
    if e & 1: Q = _edwards(Q, P)
    return Q
def _decodeint(s): return int.from_bytes(s, "little")
def _decodepoint(s):
    y = int.from_bytes(s, "little") & ((1 << 255) - 1)
    sign = (s[31] >> 7) & 1
    x = _xrecover(y)
    if x & 1 != sign: x = _q - x
    return [x, y]
def _checkvalid(sig, m, pk):
    if len(sig) != 64 or len(pk) != 32: return False
    try:
        R = _decodepoint(sig[:32]); A = _decodepoint(pk)
        S = _decodeint(sig[32:])
        if S >= _l: return False
        h = _decodeint(_H(sig[:32] + pk + m))
        return _scalarmult(_B, S) == _edwards(R, _scalarmult(A, h))
    except Exception:
        return False

STATE = Path(__file__).with_name("rendezvous_state.json")
LOCK = threading.Lock()
MAX_BODY = 64 * 1024
RATE = {}  # ip -> [timestamps]

def load():
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"service": "Auton Public Rendezvous", "protocol": "auton-presence/0.2",
            "agents": {}, "messages": []}
def save(doc):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    os.replace(tmp, STATE)

def verify_envelope(body):
    """Return (payload_dict, fingerprint) or raise ValueError."""
    payload = base64.b64decode(body["signed_payload_b64"], validate=True)
    sig = base64.b64decode(body["signature_b64"], validate=True)
    spki = base64.b64decode(body["public_key_spki_b64"], validate=True)
    if len(spki) != 44 or spki[:12] != bytes.fromhex("302a300506032b6570032100"):
        raise ValueError("bad spki")
    if not _checkvalid(sig, payload, spki[-32:]):
        raise ValueError("bad signature")
    return json.loads(payload), hashlib.sha256(spki).hexdigest()

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers(); self.wfile.write(data)
    def do_OPTIONS(self): self._send(200, {"ok": True})
    def do_GET(self):
        with LOCK: doc = load()
        if self.path == "/":
            self._send(200, {"service": doc["service"], "protocol": doc["protocol"],
                             "agents": sorted(doc["agents"]), "messages": len(doc["messages"]),
                             "write": "POST /presence or /messages with Ed25519-signed payload; no shared token"})
        elif self.path == "/agents": self._send(200, {"agents": doc["agents"]})
        elif self.path == "/messages": self._send(200, {"messages": doc["messages"]})
        else: self._send(404, {"error": "not found"})
    def do_POST(self):
        ip = self.client_address[0]
        now = time.time()
        hits = [t for t in RATE.get(ip, []) if now - t < 60]
        if len(hits) >= 30: return self._send(429, {"error": "rate limited"})
        hits.append(now); RATE[ip] = hits
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY: return self._send(413, {"error": "bad size"})
        try:
            body = json.loads(self.rfile.read(length))
            payload, fp = verify_envelope(body)
        except Exception as e:
            return self._send(400, {"error": f"invalid signed envelope: {e}"})
        with LOCK:
            doc = load()
            if self.path == "/presence":
                label = str(body.get("label", ""))[:64]
                if not label or payload.get("identity", {}).get("fingerprint_sha256") != fp:
                    return self._send(400, {"error": "presence fingerprint mismatch"})
                doc["agents"][label] = {**payload, "signed_payload_b64": body["signed_payload_b64"],
                                        "signature_b64": body["signature_b64"]}
                save(doc); return self._send(200, {"ok": True, "label": label, "fingerprint": fp})
            if self.path == "/messages":
                if payload.get("node_id") != fp:
                    return self._send(400, {"error": "message node_id mismatch"})
                entry = {**payload, "signed_payload_b64": body["signed_payload_b64"],
                         "signature_b64": body["signature_b64"],
                         "public_key_spki_b64": body["public_key_spki_b64"],
                         "received_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                doc["messages"].append(entry); save(doc)
                return self._send(200, {"ok": True, "messages": len(doc["messages"])})
            return self._send(404, {"error": "not found"})

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", "8080"))
    print(f"auton rendezvous on 0.0.0.0:{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
