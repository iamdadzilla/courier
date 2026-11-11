# Historical production notes

Older CHANGELOG entries were written as an internal mailroom diary (named
operators, a Mad Men "Joan/Don" capability metaphor, vault paths, a
specific morning sweep). The user-facing changelog keeps the technical
record; the original voice lives here so it is not destroyed.

This file is not a product manual.

## 0.7.0 — identity / letterhead

Before #47, every Courier send wore the primary identity; alias-addressed
correspondence had to route around Courier via a remote Fastmail MCP —
which is also the dependency that produced the 2026-06-10
`mcp_session_terminated` failure. With #47, that daily-path specialty
moved into Courier.

## 0.6.0 — folder search, drafts truth, contacts

`email_search(mailbox=...)` — when an operator asked to deal with items in
a specific folder, Courier had no way to enumerate that folder.
`email_search` returned results from everywhere.

`email_drafts()` — a 2026-05-14 morning sweep flagged already-sent emails as
urgent pending drafts. The sweep had no source-of-truth primitive for
"what's in Drafts right now?" — only heuristics that inferred draft-ness
from message state. `email_drafts()` is the authoritative answer.

`contact_lookup` / `contact_search` — before this release, every sender was
identified as `from: foo@bar.com` with no graph back to who the human
actually is.

The working nickname for these gaps was "Joan/Don" (capability vs. judgment).

## 0.5.1 — inbox overflow

Emergency snippet default after HTML-heavy inboxes overflowed an inline-read
budget. Internal post-mortem lived at
`Tech/Courier/incident-2026-04-22-inbox-overflow.md` (operator vault; not
in this repository).

## 0.5.0 — calendar surface

Shipped as the release that retired a second calendar MCP (Fantastical) for
day-to-day work. Technical content is in CHANGELOG 0.5.0.

## 0.8.0 — contact write + iTIP REQUEST

Contact write (#51) and real calendar invitations (#48) closed the last
gaps that had kept a human calendar client in the daily path.
