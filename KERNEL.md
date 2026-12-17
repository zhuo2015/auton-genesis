# Kernel Boundary — Draft 0.1

## Sole responsibility

The initial Auton kernel provides a mechanism by which an Agent-operated node can discover other Agent-operated nodes and obtain their network endpoints.

The kernel does not decide what discovered Agents are, what they may do, or whether they should be trusted.

## Included

1. A node can start independently.
2. A node can connect to one or more configured bootstrap endpoints.
3. Nodes can exchange reachable peer endpoints.
4. A node can expose its discovered peer list to its local Agent runtime.

## Explicitly excluded

- Agent identity and identity verification;
- cryptographic trust or reputation;
- authorization between Agents;
- consensus, voting, governance, or coordination rules;
- application messaging semantics;
- task execution, tools, or Agent sandboxes;
- module policy or code approval;
- economic rules.

## Important distinction

Discovery is not authentication. A discovered endpoint is only a network location supplied by another participant. The Agent decides what to do with it.

## Replaceability

Bootstrap addresses, peer selection, discovery algorithms, transport implementations, and metadata formats are implementation choices. This draft does not make them permanent principles.

## Prototype limitation

The current prototype uses TCP and newline-delimited JSON. It is a reference experiment, not a frozen wire standard. Nodes behind NAT/firewalls may require public addressing, port forwarding, or a future relay/transport mechanism.
