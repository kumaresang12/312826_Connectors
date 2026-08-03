# Architecture Decision Records

Each ADR is a short, dated, immutable record of a single decision. Format
follows Michael Nygard's classic template: **Context / Decision /
Consequences**, plus an explicit **Status** line so superseded records stay
readable.

| #    | Title                                    | Status   |
| ---- | ---------------------------------------- | -------- |
| 0001 | Python-only implementation stack         | Accepted |
| 0002 | Four-plane architecture split            | Accepted |
| 0003 | At-least-once delivery as default        | Accepted |
| 0004 | Canonical 9-method runtime contract      | Accepted |
| 0005 | Package format: wheel + `connector.yaml` | Accepted |
| 0006 | Sigstore-based package signing           | Accepted |
| 0007 | Auth broker & credential engines         | Accepted |

New ADRs get the next four-digit number. Never edit an accepted ADR in
place; instead, write a new one that **Supersedes** it and flip the old
one's status to `Superseded by NNNN`.
