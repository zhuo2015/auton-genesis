# Protocol Notes — Prototype 0.1

This file documents the current experimental wire behavior.

- Transport: TCP.
- Framing: newline-delimited UTF-8 JSON.
- Message size: 16 KiB maximum.
- Message types: `HELLO`, `PEERS`.
- Unknown message types are ignored.
- Peer table is bounded locally.
- Peer entries expire locally after a configurable TTL.
- Node IDs are random per process and are not cryptographic identities.

No compatibility guarantee is made for this prototype. A future Agent-created implementation may replace this protocol.
