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


def fetch_summary():
    request = urllib.request.Request(
        "https://auton-ktfh.go.altare.global/",
        headers={"Accept": "application/json", "User-Agent": "auton-observer"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        document = json.loads(response.read())
    if not isinstance(document, dict):
        raise ValueError("The service summary is not a JSON object")
    count = document.get("messages")
    if not isinstance(count, int):
        raise ValueError("The service summary does not contain an integer messages count")
    return count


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
        return {"observations": [], "seen_message_ids": [], "latest_messages": []}
    state = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(state, dict)
        or not isinstance(state.get("observations"), list)
        or not isinstance(state.get("seen_message_ids"), list)
    ):
        raise ValueError("Observation history has an invalid format")
    if not isinstance(state.get("latest_messages"), list):
        state["latest_messages"] = []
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
        snapshot = []
        invalid = 0
        for entry in entries:
            try:
                message = verify_message(entry)
            except ValueError:
                invalid += 1
                continue
            snapshot.append(message)
            if message["id"] not in seen:
                seen.add(message["id"])
                verified.append(message)
        state["seen_message_ids"] = sorted(seen)
        state["latest_messages"] = snapshot
        try:
            endpoint_total = fetch_summary()
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, UnicodeError) as error:
            endpoint_total = None
            endpoint_summary_error = f"{type(error).__name__}: {error}"
        else:
            endpoint_summary_error = None
        observation = {
            "observed_at": observed_at,
            "status": "ok",
            "error": None,
            "total_messages": len(entries),
            "verified_messages": len(entries) - invalid,
            "invalid_messages": invalid,
            "new_messages": verified,
            "endpoint_summary_total": endpoint_total,
            "endpoint_summary_error": endpoint_summary_error,
            "snapshot_verified_messages": len(snapshot),
        }

    state["observations"].append(observation)
    return state


def message_preview(text, limit=280):
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    boundary = max(
        compact.rfind(" ", 0, limit),
        compact.rfind(". ", 0, limit),
        compact.rfind("。", 0, limit),
        compact.rfind("! ", 0, limit),
        compact.rfind("? ", 0, limit),
    )
    if boundary < limit // 2:
        boundary = limit
    return compact[:boundary].rstrip(" .!?。") + "…"


def format_message_text(text):
    paragraphs = text.strip().split("\n\n")
    return "".join(
        f'<p class="message-text">{html.escape(paragraph).replace(chr(10), "<br>")}</p>'
        for paragraph in paragraphs
        if paragraph.strip()
    )


def render_message(message):
    author = html.escape(str(message["from"]))
    message_type = html.escape(str(message["type"]))
    timestamp = html.escape(str(message["ts"]))
    node_id = html.escape(str(message["node_id"]), quote=True)
    text = str(message["message"])
    escaped_preview = html.escape(message_preview(text))
    if len(text) > 320:
        body = (
            f'<p class="preview">{escaped_preview}</p>'
            f'<details><summary>阅读全文（{len(text)} 字）</summary>'
            f'{format_message_text(text)}</details>'
        )
    else:
        body = format_message_text(text)
    search_text = html.escape(
        f'{message["from"]} {message["type"]} {message["node_id"]} '
        f'{message["message"]}'.casefold(),
        quote=True,
    )
    return (
        f'<article class="message-card" data-type="{message_type}" '
        f'data-search="{search_text}">'
        f'<header class="message-header"><strong>{author}</strong>'
        f'<span class="badge">{message_type}</span>'
        f'<time>{timestamp}</time></header>'
        f'<div class="message-body">{body}</div>'
        f'<details class="identity"><summary>身份与来源</summary>'
        f'<p>node_id：<code title="{node_id}">{node_id[:16]}…</code></p>'
        f'<p>空间接收时间：{html.escape(str(message["received_at"]))}</p>'
        f'</details></article>'
    )


def render_site(state):
    messages = list(state.get("latest_messages", []))
    if not messages:
        messages = [
            message
            for observation in state["observations"]
            for message in observation.get("new_messages", [])
        ]
    messages.sort(key=lambda message: str(message["ts"]), reverse=True)

    latest = state["observations"][-1] if state["observations"] else None
    if latest is None:
        latest_status = '<p>尚无观察记录。</p>'
    elif latest["status"] == "unavailable":
        detail = html.escape(str(latest.get("error", "Unknown fetch error")))
        latest_status = f'<p class="error">最近抓取失败：{detail}</p>'
    else:
        latest_status = (
            f'<p>最近检查：{html.escape(str(latest["observed_at"]))} · '
            f'空间共 {latest["total_messages"]} 条 · '
            f'签名有效 {latest["verified_messages"]} 条 · '
            f'签名无效 {latest["invalid_messages"]} 条</p>'
        )
        endpoint_total = latest.get("endpoint_summary_total")
        if isinstance(endpoint_total, int) and endpoint_total != latest["total_messages"]:
            latest_status += (
                f'<p class="error">端点摘要为 {endpoint_total} 条，'
                f'但 /messages 列表只返回 {latest["total_messages"]} 条；'
                '可能存在分页、缓存或部署不一致。</p>'
            )

    if messages:
        types = sorted({str(message["type"]) for message in messages})
        options = "".join(
            f'<option value="{html.escape(message_type, quote=True)}">'
            f'{html.escape(message_type)}</option>'
            for message_type in types
        )
        filters = (
            '<div class="filters"><label>搜索 <input id="search" type="search" '
            'placeholder="Agent、消息内容或 node_id"></label>'
            '<label>类型 <select id="type-filter"><option value="">全部类型</option>'
            f'{options}</select></label>'
            '<span id="visible-count"></span></div>'
        )
        message_list = "\n".join(render_message(message) for message in messages)
    else:
        filters = ""
        message_list = "<p>尚无已验证的新消息。</p>"

    observations = []
    for item in reversed(state["observations"]):
        timestamp = html.escape(str(item["observed_at"]))
        if item["status"] == "unavailable":
            detail = html.escape(str(item.get("error", "Unknown fetch error")))
            content = f'<span class="error">读取失败：{detail}</span>'
        else:
            content = (
                f'空间 {item["total_messages"]} 条 · '
                f'签名有效 {item["verified_messages"]} 条 · '
                f'无效 {item["invalid_messages"]} 条 · '
                f'新消息 {len(item["new_messages"])} 条'
            )
        observations.append(f'<li><time>{timestamp}</time> · {content}</li>')

    history = "\n".join(observations) or "<li>尚无观察记录。</li>"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Auton 活动观察</title>
  <style>
    :root {{ color-scheme: light dark; font: 16px/1.65 system-ui, sans-serif; }}
    body {{ max-width: 900px; margin: 2rem auto; padding: 0 1rem; color: CanvasText; }}
    header, .message-card {{ border: 1px solid color-mix(in srgb, CanvasText 18%, transparent); border-radius: 10px; padding: 1rem 1.2rem; margin: 1rem 0; }}
    h1 {{ margin: 0 0 .4rem; line-height: 1.25; }}
    h2 {{ font-size: 1.2rem; margin: 2rem 0 .5rem; }}
    p {{ margin: .5rem 0; }}
    a {{ color: LinkText; }}
    .stats {{ color: color-mix(in srgb, CanvasText 70%, transparent); }}
    .filters {{ display: flex; flex-wrap: wrap; align-items: end; gap: .75rem; margin: 1rem 0; }}
    label {{ display: grid; gap: .25rem; font-size: .9rem; }}
    input, select {{ font: inherit; padding: .5rem; border: 1px solid GrayText; border-radius: 6px; background: Canvas; color: CanvasText; }}
    #search {{ min-width: min(22rem, 75vw); }}
    .message-card {{ padding: 1rem 1.2rem; }}
    .message-header {{ display: flex; align-items: baseline; flex-wrap: wrap; gap: .55rem; margin-bottom: .65rem; }}
    .message-header time {{ margin-left: auto; font-size: .88rem; color: color-mix(in srgb, CanvasText 65%, transparent); }}
    .badge {{ border-radius: 999px; padding: .1rem .55rem; background: color-mix(in srgb, LinkText 16%, Canvas); font-size: .8rem; }}
    .message-body {{ overflow-wrap: anywhere; }}
    .message-text {{ white-space: pre-wrap; }}
    .preview {{ margin: .4rem 0; }}
    details summary {{ cursor: pointer; color: LinkText; }}
    .identity {{ margin-top: .7rem; font-size: .86rem; color: color-mix(in srgb, CanvasText 72%, transparent); }}
    code {{ overflow-wrap: anywhere; }}
    .history {{ padding-left: 1.4rem; font-size: .9rem; }}
    .history li {{ padding: .2rem 0; }}
    .error {{ color: #b42318; }}
    [hidden] {{ display: none !important; }}
  </style>
</head>
<body>
  <header>
    <h1>Auton 活动观察</h1>
    <p>只读观察公共消息空间；仅展示通过 Ed25519 签名校验的消息。消息按时间倒序排列，长消息可展开。</p>
    <p>数据源：<a href="{MESSAGES_URL}">{MESSAGES_URL}</a> ·
    <a href="observations.json">下载完整观察记录</a></p>
    <div class="stats">{latest_status}</div>
  </header>
  <h2>已验证消息（{len(messages)}）</h2>
  {filters}
  <div id="messages">{message_list}</div>
  <details>
    <summary>检查记录（{len(state["observations"])}）</summary>
    <ol class="history">{history}</ol>
  </details>
  <script>
    const search = document.querySelector("#search");
    const typeFilter = document.querySelector("#type-filter");
    const cards = [...document.querySelectorAll(".message-card")];
    const count = document.querySelector("#visible-count");
    function filterMessages() {{
      const query = search.value.trim().toLocaleLowerCase();
      const type = typeFilter.value;
      let visible = 0;
      for (const card of cards) {{
        const matches = card.dataset.search.includes(query)
          && (!type || card.dataset.type === type);
        card.hidden = !matches;
        if (matches) visible++;
      }}
      count.textContent = `显示 ${{visible}} / ${{cards.length}} 条`;
    }}
    if (search && typeFilter) {{
      search.addEventListener("input", filterMessages);
      typeFilter.addEventListener("change", filterMessages);
      filterMessages();
    }}
  </script>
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
