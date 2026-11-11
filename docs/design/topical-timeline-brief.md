# Meridian (working title): a topical timeline for Courier

**Definition:** a personal knowledge timeline — a matrix of topic × time over email, calendar, and meetings, zoomable in both axes, extending into the future.

This document records the conclusions of a design conversation about whether and how to build this on top of Courier. It is written for Jim first, and secondarily as the seed of a possible public design essay.

A companion artifact, `docs/design/topical-timeline-mockup.html`, is an interactive fake-data mockup of the UI described in sections 3 and 4. Open it alongside this brief — it makes the two-axis zoom argument faster than prose does. The interaction model for the matrix view — zoom formalization, gestures, search, and the layer system — is specified separately in `docs/design/topical-timeline-interaction-spec.md`.

"Meridian" is a working codename, not a commitment. Nothing here is scoped for immediate build; the build-strategy section lays out what a real build would actually look like.

## Problem

Email threading is a disaster as a memory index, for reasons that are structural, not incidental. Subject-line threading breaks the moment a subject drifts, a message gets forwarded into a new context, or a side conversation forks off the main one. Topics don't respect thread boundaries in either direction: a single topic — a vendor contract, a hire, a product launch — cuts across a dozen threads with different subjects, while a single thread subdivides into multiple topics as it runs long. Threading was never a topic model; it's an artifact of reply-chain bookkeeping.

Lexical search doesn't fix this, because it solves the wrong retrieval problem. Human memory is episodic, not keyword-indexed. Nobody remembers "the email with the word 'indemnification' in it" — they remember *around the board meeting, before the trip*, a location in time anchored to other things that were happening. Full-text search assumes you remember the vocabulary of the fact you've forgotten. That's backwards.

The deeper issue is that email-centric information organization is historically contingent, not natural. Email became the hub of personal and professional information because it was the transport layer everything else piggybacked on — attachments, calendar invites, decisions, commitments, all arriving as messages — not because the inbox is a good model of memory. A calendar- or date-centric organization tracks much closer to how memory actually indexes: we place things in time relative to other things, not relative to a sender or a subject line.

Jim's concrete pain, stated plainly: *I know a fact is somewhere in my email and can't find it.* Not "I can't remember the fact" — the fact is known to exist, its location is unknown, and every current retrieval path (search, threading, folders) is built on the wrong axis.

## Vision

One zoomable timeline of everything: a single canvas where the vertical axis is topic — organized as a hierarchy of lanes — and the horizontal axis is time. Every discrete item, whatever its source, is a point at (time, topic): an email, a calendar event, a meeting, a milestone. The full structure is a sparse matrix; most topic-time cells are empty, and the interesting shape of the data is exactly where they aren't.

A "Now" playhead sits mid-canvas, dividing past from future. Left of it is what happened — the record. Right of it is what's known or expected: scheduled meetings, known milestones, commitments detected in mail ("I'll send the draft by Friday," "renewal is due in Q3"). It isn't a historical archive with a calendar bolted on; it's one continuous structure with a past half and a future half.

Within a topic lane, activity spans render as translucent horizontal bands wherever that topic ran hot — a density cue distinct from individual point markers, so a burst of activity in March is visible without reading a single item. Meetings are drawn as first-class, specially marked nodes, distinct from email points, because a meeting is a different kind of event — synchronous, higher information density, often decision-bearing — and should read that way at a glance. Topic initiations — the first item that establishes a topic as a topic — are visually obvious rather than just another point in the lane, because "when did this start" is one of the most common things memory wants to anchor against.

## Two zoom mechanisms

This is the part of the design that has to be stated precisely, because it's the load-bearing mechanic and it's easy to conflate the two axes into "one zoom slider."

**Time-axis zoom is aggregation plus salience filtering — semantic zoom, not just density zoom.** Zooming the time axis doesn't merely shrink or grow the same dots; it changes what *kind* of node is shown. At year zoom, the canvas shows only topic initiations, decisions, meetings, and milestones — the handful of events per topic that matter at a year's remove. At month zoom, more detail surfaces: more meetings, more decision points, the shape of a topic's arc. At week zoom, individual emails appear as individual points. This is not a LOD trick where the same objects shrink; the objects shown are literally different at each level, because at year-zoom granularity a routine status email is noise and a decision is signal, and the reverse is never true.

**Topic-axis zoom is hierarchy collapse and expand.** Lanes are hierarchical. A lane like "Northwind" (a vendor/project topic) can split into child lanes — Contract, Rollout, Clinical Data — when expanded, and collapsing it re-aggregates those children back into a single lane at whatever salience level the time axis is currently showing. Topic zoom is orthogonal to time zoom: you can be zoomed into a single week with a collapsed, coarse topic hierarchy, or zoomed out to a year with a fully expanded set of sub-lanes.

**Conceptually, zoom level is a distillation level, not just a display level.** Fully zoomed out on a topic, you're looking at that topic's wiki synthesis page — the compressed prose answer to "what is this and where does it stand." Mid-zoom, you're looking at events: the meetings, decisions, and milestones that make up the topic's arc. Fully zoomed in, you're looking at raw source material — actual emails, actual meeting transcripts. The timeline is a navigable interface onto one distillation pipeline, not three separate views that happen to share an axis.

## The map metaphor

The map metaphor is governing, not decorative. The design already speaks map vocabulary everywhere it gets specific — camera, fly-to, pins, heat, lens, edge indicators; even the codename is a line on a map. That isn't an accident of phrasing to be cleaned up later. It's the correct frame, and taking it seriously generates design decisions rather than just describing them.

The correspondence runs deep. The base map — the geography — is topic × time. And the defining property of geography is that position is *derived, never assigned*. Nothing on a map is where it is because someone filed it there; it's where it is because that's where it is. Meridian holds the same property: an item's time coordinate comes from its header, and its topic coordinate comes from its content, resolved against the registry at ingest. Ingest is geocoding — the way an address string becomes a lat/long, a message becomes a (topic, time) coordinate. No human ever places an item.

The consequence is the strongest claim in this document: **filing dies.** Folders and tags are hand-geocoding — a human reading each item and assigning it a position in a retrieval structure. They exist for one historical reason: retrieval used to require pre-computed structure, because the only way to find something later was to have put it somewhere meaningful earlier. Once position is derived and any attribute of an item is projectable onto the map on demand, every filing scheme anyone has ever maintained — by sender, by project, by year, by "waiting on reply" — becomes a *layer you toggle*, not a structure you maintain. The organizing labor drops to zero because the organization was always latent in the items themselves; filing was just the manual extraction of it.

Gmail made half this bet in 2004: search obviates folders. It was right, and it stopped short. Search gives you retrieval without browsability — you can find anything you can name, but you can't *look around*; there is no there to look around in. The map closes that gap. It provides what folders actually offered — browsable structure, a place where things are — with none of the filing labor, because the structure is computed rather than curated.

Taken to its end, even triage is a layer: "needs attention" is just the inbox projected onto the map — a filter over the same geography, toggleable like any other. That is stated here as a horizon, not a scope commitment — but it's worth naming, because it means the map is not necessarily a companion view to an email client. It could eventually be the client.

## Lineage and novelty

None of the pieces here are new in isolation — the claim being made is about synthesis, not invention.

**David Gelernter's Lifestreams** (Yale, mid-1990s) proposed the time-ordered stream — not the folder, not the desktop icon grid — as the natural organizational unit for personal information, explicitly extended into the future as well as the past. It's the earliest clear articulation of "chronology, not categorization, as the primary axis." It failed for a specific reason: there was no machine understanding of what was *in* the stream, so a time-ordered stream of everything was just chronological soup — every item weighted equally, no way to tell a decision from a newsletter. The idea was right and thirty years premature.

**Fernanda Viégas's Themail** (~2006) visualized personal email archives as columns of keywords over time, letting you see a correspondence's vocabulary shift and thicken across years. It's the closest prior art to the visual language proposed here — time on one axis, semantic content on the other. It was capped by what was extractable at the time: TF-IDF keyword weights. Keywords are not topics. "Contract," "meeting," and "attached" all score high without telling you anything about what happened.

**Andrej Karpathy's LLM Wiki pattern** (a 2025 gist) is the piece that makes the other two buildable now. Raw sources are kept immutable; an LLM maintains a markdown wiki over them — one page per entity, an index page, and citations back to the raw sources for every claim. Three operations drive it: *ingest* (a new source triggers updates to whichever pages it's relevant to), *query* (answers get filed back into the wiki so exploration compounds instead of evaporating), and *lint* (a periodic pass checking for contradictions, staleness, and orphaned pages). The human curates sources and direction; the LLM does bookkeeping — the division of labor Karpathy calls out explicitly.

The claim this brief is making: Meridian completes a thirty-year-old idea with the layer that was always missing. Lifestreams had the axis but no content understanding; Themail had a real visualization but a shallow content model; the LLM Wiki pattern supplies what both lacked — stable, LLM-maintained topic identities with provenance-linked synthesis — but Karpathy's own implementation is a static wiki with no timeline at all. The visualization half of this idea has prior art going back three decades. The system underneath — the thing that makes the visualization trustworthy instead of decorative — doesn't.

## Architecture

Bespoke-first, built directly on Courier's existing stack, in four pieces.

**Raw sources stay in place.** The mailbox and calendar are accessed through Courier's existing JMAP and CalDAV clients — no copying email bodies or calendar data into files. They remain the immutable source of truth; citations in the wiki and event index are email/thread IDs and calendar event IDs, resolvable on demand via Courier's existing read tools. Meeting transcripts (Granola) and recordings (Zoom) are read the same way, via their MCP connections, without duplication.

**The wiki is the canonical topic registry**, living in the Obsidian Knowledge vault Courier already writes into. One markdown page per topic is one stable identity; frontmatter carries a permanent topic ID, aliases, and a parent topic — wikis solved aliasing decades ago (redirects, disambiguation pages), no need to re-solve it. The registry is human-editable — Jim can rename, merge, split, or correct a page directly, which is exactly what keeps it from drifting — and git-versioned, so a bad edit, human or automated, is diffable and revertible.

**An append-only event index lives in `courier.db`**, alongside the existing `watermarks`, `triage`, `contact_signals`, and `session_state` tables. Each row is (item id, source, item type, timestamp, topic id, salience, event type) — the sparse matrix from section 3, stored as data rather than implied by folder structure. It's the queryable spine the timeline renders from: Karpathy's `log.md` promoted to a first-class, queryable table.

**Compiled views sit on top of both:** the zoomable matrix UI, and a regenerated "Timeline" section in each topic's wiki page — following the pattern `roadmap.py` already establishes in this codebase, regenerated output rather than source, banner-marked as such, safe to rebuild because durable state lives in the registry and the index.

**The operational loop** rides Courier's existing 15-minute watermark sweep: new mail is read, tagged against the registry, and two writes happen per relevant item — a prose update to the wiki page, a structured row in the event index. The existing triage engine is the automated curation gate, the piece Karpathy does by hand. Urgent, needs-reply, and actionable mail from known contacts gets full wiki ingest; FYI mail gets lightweight index-tagging only (in the matrix, visible on the timeline, no wiki rewrite); bulk mail never touches the wiki. A weekly lint routine checks contradictions, staleness, orphans, and merge candidates.

Two disciplines are non-negotiable from day one, not deferred as future hardening. Provenance is mandatory — no claim goes into a wiki page without a citation to its source, or pages drift into plausible fiction within months. And lint is scheduled, not aspirational — a lint pass that runs only "when someone remembers to" never runs. The judgment layer — reading mail, deciding relevance, writing synthesis — is the connected agent, via MCP; Courier's job is strictly to store and serve.

## Data model sketch

Two tables, concrete but intentionally brief — this is a sketch, not a migration.

```
topics
  id            text primary key   -- permanent topic ID
  name          text
  aliases       text[]             -- alternate names/phrasings
  parent_id     text nullable      -- references topics.id, for hierarchy
  created       timestamp
  status        text               -- e.g. active | merged | archived
```

```
events
  account_id    text               -- multi-account from day one, per existing schema
  item_id       text               -- email/thread id, calendar event id, meeting id
  source        text               -- email | calendar | meeting
  item_type     text               -- e.g. message, invite, transcript
  occurred_at   timestamp
  topic_id      text               -- references topics.id
  salience      real | text        -- 0.0-1.0, or low | med | high
  event_type    text               -- email | meeting | decision | initiation | milestone | commitment
  summary       text               -- short synthesis, citation-bearing
  created_at    timestamp          -- when this row was written, vs. occurred_at
```

Future items — the right half of the playhead — come from two places: calendar events already on the books, and commitments detected in mail (a promised deliverable, a stated deadline) that get written as `event_type = commitment` with a future `occurred_at`.

Activity spans (the translucent bands from section 3) can either be derived at query time from event density in a topic/time window, or stored explicitly at ingest as their own rows. This is flagged as an open design choice, not resolved here — see Open Questions.

## Build strategy

Bespoke-first. Two seams are kept clean because they're cheap to keep clean now and expensive to retrofit later:

1. **A source-agnostic index schema.** The `source` and `item_type` columns exist precisely so the event index is never email-specific — a future source (Slack, a document store, anything else) is another enum value, not a schema change.
2. **A timeline JSON query API boundary.** The renderer never touches `courier.db` directly; it calls a query surface that returns JSON, keeping the UI layer liftable onto a different frontend, host, or backend without knowing anything about SQLite.

Explicitly not in scope: a provider abstraction (nothing here generalizes beyond Fastmail/JMAP/CalDAV), multi-tenancy, or auth — a personal system for one account, matching Courier's existing scope discipline.

Phased build:

1. **Registry + index schema + MCP tools.** Stand up the `topics` and `events` tables and the minimal tool surface: `topic_tag`, `topic_list`, `topic_merge`, `topic_timeline`.
2. **Ingest on the 15-minute sweep, plus a bounded backfill.** Six to twelve months of history, or just the slice of mail adjacent to one already-known topic (Northwind) — bounded so extraction quality can be tuned before spending full-history tokens on a scheme that might need reworking.
3. **Prove the chronology in markdown first.** Compiled Timeline sections inside wiki pages, no UI yet — this is where bad tagging is obvious, since a topic page with the wrong events is immediately legible as wrong in a way a half-built visualization would hide.
4. **The zoomable matrix UI, last**, as a thin renderer over an index already proven correct by step 3.

Go/no-go gates after roughly three months of real use: did topic identity hold stable — did "Northwind" stay one coherent identity instead of fragmenting? Is the wiki compounding, or turning to sludge? Does Jim actually open the timeline, unprompted, because it answers a question faster than search would have? And the gate the map metaphor adds: did Jim stop filing? If after three months he still reaches for labels in Fastmail, the layer system has failed at its job — a failure measurable by his own behavior, no judgment call required.

## Endgame

This is a personal-need project first. Any productization downstream would be for prestige, not revenue — worth saying plainly so the roadmap doesn't quietly bend toward a market that was never the point.

Karpathy's LLM Wiki pattern is the relevant precedent for what "prestige" looks like here: it earned its influence as a pattern described in a gist, not as a shipped product. Nobody needed to buy it; people needed to understand it, and built their own. The prestige artifact this project could produce is the same shape: a working bespoke system, a demo that makes the two-axis zoom viscerally obvious inside thirty seconds, and a definitive write-up naming the pattern and tracing its lineage honestly — Lifestreams to Themail to the LLM Wiki to this. Ship the pattern, not the platform.

## Open questions

- Extraction prompt design and topic-vocabulary bootstrapping: should ingest propose new topics against the existing registry first (bias toward reuse, risk of over-merging), or mint new topics freely (risk of fragmentation)?
- Backfill scope and token cost: how much history is worth backfilling before diminishing returns set in, and how is that cost estimated in advance?
- Span derivation: are activity spans computed at query time from event density, or written explicitly at ingest? (Flagged in the data model section — genuinely unresolved.)
- Hierarchy depth conventions: how many levels of topic/sub-topic nesting before lanes stop being a useful navigation aid and start being clutter?
- Renderer technology: SVG or canvas, once the index reaches ten thousand-plus nodes — where's the actual performance cliff?
- Meeting transcript chunking and citation: what's the citable unit inside a Granola/Zoom transcript — the whole meeting, a timestamp range, a speaker turn?
- Whether embeddings should assist the lint pass as a merge-suggester — flagging likely-duplicate topics for human review rather than the lint pass relying on prose comparison alone.
