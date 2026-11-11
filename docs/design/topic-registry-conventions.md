# Topic registry conventions

Status: **agreed 2026-11-11**. Phase 1 of Meridian ships the storage and MCP
tools; this document says how the registry is used. The choices marked
**Decided** were settled before ingest (phase 2) because they are expensive to
change once a backfill has run.

Companion docs: `topical-timeline-brief.md` (why), and
`topical-timeline-interaction-spec.md` (how the map behaves).

## Where the registry lives

Two places, with one owner each:

- **`courier.db` owns identity.** The `topics` table is the machine-readable
  registry: permanent topic ID, name, parent, aliases, status. Every event in
  the index points at a topic ID here. Courier's `topic_*` tools are the only
  writers.
- **The vault owns meaning.** Each topic has one wiki page holding the prose
  synthesis, with citations. The page carries the topic ID in its frontmatter,
  and the registry row carries the page's path in `wiki_path`.

The agent keeps the two in step: creating a topic creates both the row and the
page. Courier never reads the vault. If they drift, the registry row wins for
identity and the page wins for content.

## Topic IDs

- An ID is a lowercase slug taken from the name at creation: `northwind`,
  `northwind-contract`, `family-travel`.
- An ID never changes. Renaming a topic changes its name, not its ID, so links
  from wiki pages and events survive.
- Sub-topics get the parent's slug as a prefix (`northwind-contract`, not
  `contract`), so IDs stay readable and unique without depending on the tree.
  `topic_create` derives a slug from the name alone, so the caller passes the
  prefixed ID explicitly as `topic_id`. A later reparent leaves the ID alone,
  which is the accepted cost.

## Hierarchy

The topic zoom ladder in the interaction spec is the tree depth:

| Ladder rung | Registry meaning | Example |
|---|---|---|
| Everything | all roots merged | (no row) |
| Super-groups | root topics | `work`, `personal` |
| Topics | children of a root | `northwind`, `courier`, `health` |
| Sub-topics | grandchildren | `northwind-contract`, `northwind-rollout` |

- **Decided: the roots** are `work` and `personal`. A third root is cheap to
  add later; splitting a root after backfill is not.
- **Decided: maximum depth** is three levels (root, topic, sub-topic). A
  fourth level is allowed by the schema but should need a reason.
- A sub-topic earns its own lane when it has its own arc: a start, decisions,
  and an end that differ from its siblings'. "Northwind / Contract" qualifies;
  "Northwind / emails from Dana" does not (that is a participant layer).

## Minting and merging

- **Reuse before minting.** Ingest must try to resolve against existing names
  and aliases first. `topic_tag` rejects unknown topics, so a new topic is
  always a deliberate `topic_create`.
- **Decided: who may mint.** The agent may create sub-topics under an existing
  topic on its own, and must list every topic it created in its run summary.
  New topics directly under a root are proposed to Jim, not created.
- **Aliases absorb variation.** "Northwind rollout", "NWND pilot" and "the
  Northwind deployment" become aliases of one topic, not three topics.
- **Merging is the repair tool.** `topic_merge` moves every event to the
  survivor and keeps the old names as aliases, so old references still resolve.
  The weekly lint pass proposes merges; Jim approves them.
- **Archive, do not delete.** A finished topic is set to `archived`. Its events
  stay in the index and it stops appearing in default listings.

## Tagging an item

- An item may carry several topics. Tag the most specific topic that fits; the
  timeline rolls sub-topics up into their parents, so tagging both parent and
  child double-counts.
- **Salience** is a number from 0 to 1 and decides the zoom level at which an
  event appears. Proposed bands:

  | Band | Shown from | Meaning |
  |---|---|---|
  | 0.8 to 1.0 | Year | topic initiations, decisions, milestones, key meetings |
  | 0.5 to 0.8 | Month | substantive messages and meetings that moved the topic |
  | 0.2 to 0.5 | Week | ordinary correspondence |
  | below 0.2 | on demand | logistics, acknowledgements |

- **Event types.** `email` and `meeting` are the defaults. `initiation` marks
  the first item that establishes a topic. `decision`, `milestone` and
  `commitment` are used when the item contains one, and a `commitment` may
  carry a future date.
- Every summary must be supportable from the item itself. No summary is better
  than a guessed one.
- Re-tagging an item replaces its earlier tags, so a correction is just a
  second `topic_tag` call.

## Wiki page frontmatter

```yaml
---
topic_id: northwind-contract
title: Northwind / Contract
parent: northwind
aliases: [Northwind MSA, NWND contract]
status: active
---
```

- **Decided: vault location** is `Topics/<root>/<topic>.md`, with sub-topics
  as sibling files named `<topic> - <sub-topic>.md`.
- The page body is free prose with citations. A "Timeline" section, when it
  arrives in phase 3, is regenerated output and carries a do-not-edit banner.

## Seed topics

The seed list is drafted from the account's existing mail folders and names
real clients and prospects, so it is **not kept in this repository**. It lives
in the registry itself (`courier.db`) and in the vault.

Rules the seed list follows:

- A company is one topic directly under `work`, with a plain ID (`acme`, not
  `clients-acme`), so a prospect that becomes a client keeps its ID.
- Prospects sit under a single `prospects` topic until they earn their own
  lane; promotion is a reparent.
- Folders that describe a workflow state (action, waiting, read later, to do)
  or a mail category (newsletters, receipts, notices) are not topics. States
  become layers on the map; categories are filtered by triage before ingest.
- Sub-topics are not seeded. They are minted during ingest when an arc appears.
