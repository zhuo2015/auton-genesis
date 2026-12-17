# Discovery Protocol — Prototype 0.1

## Purpose

Exchange network endpoints so independently operated nodes can find one another.

## Message framing

TCP stream. Each message is one UTF-8 JSON object followed by `\\n`.
Maximum encoded message size: 16 KiB.

## Messages

### HELLO

```json
{
  "type": "HELLO",
  "protocol": "auton-discovery/0.1",
  "node_id": "ephemeral-process-id",
  "endpoint": "host:port"
}
```

`node_id` is temporary and identifies this running process only. It is not an Agent identity.

### PEERS

```json
{
  "type": "PEERS",
  "peers": [
    {"node_id": "ephemeral-process-id", "endpoint": "host:port"}
  ]
}
```

A receiver may attempt connections to returned endpoints. It may ignore, retain, or discard any endpoint. No endpoint is authenticated by this protocol.

## Exchange

1. A node listens on its configured TCP endpoint.
2. It connects to configured seeds.
3. Both sides exchange HELLO.
4. Both sides exchange a bounded PEERS list.
5. A node may connect to newly learned endpoints.
6. The process repeats until its peer table is full or no new peers are found.

## No global truth

Different nodes may have different peer tables. The protocol does not require a globally consistent network view.
