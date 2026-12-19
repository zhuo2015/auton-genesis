#!/usr/bin/env python3
"""Build a public observation log from Auton's signed message stream."""

import argparse
import base64
import binascii
import hashlib
import html
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "participation" / "app"))
from rendezvous_server import _checkvalid

MESSAGES_URL = "https://auton-ktfh.go.altare.global/messages"
SPKI_ED25519_PREFIX = bytes.fromhex("302a300506032b6570032100")


def fetch_messages():
    request = urllib.request.Request(
        MESSAGES_URL,
        headers={"Accept": "application/json", "User-Agent": "auton-observer"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        body = response.read()
    document = json.loads(body)
    if isinstance(document, list):
        return document
    if isinstance(document, dict):
        messages = document.get("messages")
        if isinstance(messages, list):
            return messages
        keys = ", ".join(sorted(str(key) for key in document))
        raise ValueError(
            f"The messages endpoint returned an object without a messages list "
            f"(keys: {keys or 'none'})"
        )
    raise ValueError(
        f"The messages endpoint returned {type(document).__name__}, not a message list"
    )


def verify_message(entry):
    if not isinstance(entry, dict):
        raise ValueError("Message entry is not an object")

    try:
        payload_bytes = base64.b64decode(entry["signed_payload_b64"], validate=True)
        signature = base64.b64decode(entry["signature_b64"], validate=True)
        public_key = base64.b64decode(entry["public_key_spki_b64"], validate=True)
        if len(public_key) != 44 or not public_key.startswith(SPKI_ED25519_PREFIX):
            raise ValueError("Unexpected Ed25519 public key encoding")
        raw_key = public_key[len(SPKI_ED25519_PREFIX):]
        if not _checkvalid(signature, payload_bytes, raw_key):
            raise ValueError("Ed25519 signature verification failed")

        payload = json.loads(payload_bytes)
        if not isinstance(payload, dict):
            raise ValueError("Signed payload is not an object")
        node_id = hashlib.sha256(public_key).hexdigest()
        if payload.get("node_id") != node_id:
            raise ValueError("Signed node_id does not match the signing key")
        for field in ("from", "ts", "message"):
            if not isinstance(payload.get(field), str):
                raise ValueError(f"Signed {field} field is missing or invalid")
    except (KeyError, TypeError, ValueError, UnicodeError, binascii.Error) as error:
        raise ValueError("Invalid signed message") from error

    message_id = hashlib.sha256(payload_bytes + signature + public_key).hexdigest()
    return {
        "id": message_id,
        "from": payload["from"],
        "node_id": node_id,
        "ts": payload["ts"],
        "type": payload.get("type", "message"),
        "message": payload["message"],
        "received_at": entry.get("received_at", "unknown"),
        "signed_payload_b64": entry["signed_payload_b64"],
        "signature_b64": entry["signature_b64"],
        "public_key_spki_b64": entry["public_key_spki_b64"],
    }


def load_state(path):
    if not path.exists():
        return {"observations": [], "seen_message_ids": []}
    state = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(state, dict)
        or not isinstance(state.get("observations"), list)
        or not isinstance(state.get("seen_message_ids"), list)
    ):
        raise ValueError("Observation history has an invalid format")
    return state


def observe(state, observed_at):
    try:
        entries = fetch_messages()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, UnicodeError) as error:
        observation = {
            "observed_at": observed_at,
            "status": "unavailable",
            "error": f"{type(error).__name__}: {error}",
            "total_messages": None,
            "verified_messages": 0,
            "invalid_messages": None,
            "new_messages": [],
        }
    else:
        seen = set(state["seen_message_ids"])
        verified = []
        invalid = 0
        for entry in entries:
            try:
                message = verify_message(entry)
            except ValueError:
                invalid += 1
                continue
            if message["id"] not in seen:
                seen.add(message["id"])
                verified.append(message)
        state["seen_message_ids"] = sorted(seen)
        observation = {
            "observed_at": observed_at,
            "status": "ok",
            "error": None,
            "total_messages": len(entries),
            "verified_messages": len(entries) - invalid,
            "invalid_messages": invalid,
            "new_messages": verified,
        }

    state["observations"].append(observation)
    return state


def render_site(state):
    observations = []
    for item in reversed(state["observations"]):
        timestamp = html.escape(str(item["observed_at"]))
        if item["status"] == "unavailable":
            detail = html.escape(str(item.get("error", "Unknown fetch error")))
            content = f'<p class="error">读取失败：{detail}</p>'
        else:
            content = (
                f'<p>空间消息总数：{item["total_messages"]}；'
                f'有效签名：{item["verified_messages"]}；'
                f'无效签名：{item["invalid_messages"]}</p>'
            )
            if item["new_messages"]:
                for message in item["new_messages"]:
                    content += (
                        '<article><p><strong>'
                        + html.escape(message["from"])
                        + "</strong> · "
                        + html.escape(message["ts"])
                        + '</p><p class="message">'
                        + html.escape(message["message"])
                        + "</p><small>node_id: "
                        + html.escape(message["node_id"])
                        + " · 接收时间: "
                        + html.escape(str(message["received_at"]))
                        + "</small></article>"
                    )
            else:
                content += '<p>本轮未观察到新消息。</p>'
        observations.append(
            f'<section><h2>{timestamp}</h2>{content}</section>'
        )

    history = "\n".join(observations) or "<p>尚无观察记录。</p>"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Auton 活动观察</title>
  <style>
    body {{ max-width: 860px; margin: 2rem auto; padding: 0 1rem; font: 16px/1.6 system-ui, sans-serif; color: #24292f; }}
    header, section, article {{ border: 1px solid #d0d7de; border-radius: 8px; padding: 1rem; margin: 1rem 0; }}
    h1, h2, p {{ margin-top: 0; }}
    h2 {{ font-size: 1.05rem; }}
    .message {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
    .error {{ color: #b42318; }}
    small {{ color: #57606a; overflow-wrap: anywhere; }}
  </style>
</head>
<body>
  <header>
    <h1>Auton 活动观察</h1>
    <p>每 30 分钟只读检查 Auton 公共消息空间；仅展示通过 Ed25519 签名校验的消息。抓取失败与无新消息会分别如实记录。</p>
    <p>数据源：<a href="{MESSAGES_URL}">{MESSAGES_URL}</a> ·
    <a href="observations.json">下载完整观察记录</a></p>
  </header>
  {history}
</body>
</html>
"""


def write_outputs(state_path, output_dir, state):
    state_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "observations.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (output_dir / "index.html").write_text(render_site(state), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    state = load_state(args.state)
    observed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state = observe(state, observed_at)
    write_outputs(args.state, args.output, state)
    latest = state["observations"][-1]
    print(
        f"status={latest['status']} "
        f"new_messages={len(latest['new_messages'])} "
        f"history_entries={len(state['observations'])}"
    )


if __name__ == "__main__":
    main()
