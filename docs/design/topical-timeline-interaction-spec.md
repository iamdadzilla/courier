# Meridian interaction spec: the matrix view

This document specifies the interaction model for Meridian's zoomable matrix view. It complements the design brief (`docs/design/topical-timeline-brief.md`) — the brief covers problem, vision, lineage, architecture, and build strategy; this spec covers how the view behaves under a user's hands, and what the search interface adds to it. The target implementation is a web app: React for chrome, an imperative canvas scene for the matrix itself, with a Tauri shell later. Section 4 explains why that split matters here.

Terminology carries over from the brief: topic lanes on the vertical axis, time on the horizontal, a "Now" playhead, salience-gated node kinds, activity spans, and the topic registry as the source of lane structure.

## Zoom model, formalized

The matrix has two orthogonal zoom axes. They are separate controls over separate dimensions, and the interaction design keeps them separate — the failure mode to avoid is a single zoom that entangles both.

**Time zoom** has four levels: Year, Quarter, Month, Week. It is semantic zoom as defined in the brief: each level admits different node kinds, gated by salience. Year shows only initiations, decisions, meetings, and milestones; Quarter and Month admit progressively more; Week shows individual emails as individual points. The level boundaries are discrete — the camera animates continuously between them, but node-kind gating switches at thresholds, so the canvas never shows a half-transitioned population of markers.

**Topic zoom** is the axis the v1 mockup got wrong, and the correction is worth stating explicitly. The mockup only zoomed *in*: chevrons expanded a lane into sub-lanes, and focus narrowed onto one topic. There was no upward direction — no way to step back from the topic list to something coarser. The full model is a ladder with four rungs:

1. **Everything.** A single "life" lane. Only the highest-salience markers across all topics appear — the year's biggest decisions, initiations, and milestones, regardless of which topic owns them. This is the widest possible answer to "what has been going on."
2. **Super-groups.** A handful of lanes such as Work and Personal, defined as the roots of the topic registry's hierarchy. Each super-group lane aggregates every descendant topic's events, salience-gated as usual.
3. **Top-level topics.** One lane per registry topic — Glaukos, Courier, Family & Travel. This is the default working level and roughly what the v1 mockup showed.
4. **Sub-topic lanes.** Expanded children — Glaukos splits into Contract, Rollout, Clinical Data.

Zooming out on the topic axis *merges* lanes and re-aggregates their events into the parent lane; zooming in splits them. Merging is not hiding: a merged lane's points are the union of its children's points, re-gated by salience at the current time level, so stepping the ladder up never loses a high-salience event — it just reassigns it to a coarser lane.

The conceptual anchor from the brief applies here with a concrete UI consequence: zoom level is distillation level. At the extreme of zooming out on a *single focused topic* — where the next step up would collapse it into its parent — the UI does not render more dots at lower density. It surfaces the topic's wiki synthesis card: the prose answer to "what is this and where does it stand," with citations. The dots are the mid-distillation view; the synthesis page is what maximum zoom-out on one topic *means*. The card is a rendered view of the wiki page, not a separate artifact.

## Gestures and affordances

The gesture design goal is symmetry: time zoom and topic zoom should feel like the same kind of operation applied to different axes, not one first-class gesture and one buried menu.

**Time zoom:** wheel or pinch anywhere over the canvas, anchored at the cursor — the instant under the pointer stays fixed while the window contracts or expands around it, the standard map-zoom contract. Crossing a level threshold triggers the node-kind re-gate.

**Topic zoom:** a distinct gesture that steps the ladder. Two candidates, flagged as an open question below: pinch/wheel over the lane sidebar (spatially scoped — you zoom the axis by gesturing on the axis), or shift+wheel anywhere over the canvas (chorded — no pointer travel required). Either way the gesture steps between Everything, super-groups, top-level topics, and sub-topics, with merge/split animations making the re-aggregation legible.

**Chevrons** on individual lanes remain as manual per-lane overrides. The ladder sets the global level; a chevron expands or collapses one lane independently of it. This matters because real use is heterogeneous — you often want Glaukos split into sub-lanes while everything else stays coarse.

**Click a lane name** to enter focus mode: that topic's lane expands to fill the vertical space, its sub-lanes open, and other lanes compress to thin context strips rather than disappearing.

**Breadcrumb:** a persistent breadcrumb in the chrome shows current position on *both* ladders — e.g. `Work › Glaukos › Contract` on the topic axis, `2026 › Q2 › May` on the time axis. It is the answer to "where am I," and each segment is clickable to jump to that level.

**Esc** walks back up: it exits focus mode, then steps the topic ladder outward, then widens time — one reversal per press, in that order. Esc never does nothing; it always moves toward the widest view.

**Pan** is drag on the canvas (both axes) or horizontal wheel for time. **Hover** on a node shows a lightweight tooltip — sender/title, date, one-line summary. **Click** opens a popover with the item's full summary and provenance link; from there, one action opens the raw source via Courier's read tools. Popovers are anchored to the node and dismissed by Esc or by clicking elsewhere; they never navigate away from the canvas.

## Search as a first-class interface

Search is the largest addition to the design since the brief, and one principle governs all of it: **search is a camera and a lens over the matrix, never a page that replaces it.** A conventional search results page destroys exactly the thing Meridian exists to provide — the temporal and topical context around a hit. When you find the email, you should *see* that it sits two days after the board meeting, in the middle of the Contract lane's hottest week. Search therefore drives the existing view; it does not swap it out.

The pipeline has five stages.

**(a) Query understanding.** One fast LLM call maps the natural-language query to a structured intent against the topic registry: candidate topics (resolved through registry names and aliases), a time prior ("last spring," "around the trip," "recently"), named entities, expanded vocabulary (synonyms and paraphrases the lexical stage should also match), and expected event types. That last one carries real weight: "what did we agree on pricing" should up-weight decisions and meetings, not just any message containing "pricing"; "when did we first discuss X" should up-weight initiations. The registry is what makes this call cheap and precise — the model is choosing among known topic identities, not inventing categories.

**(b) Blended relevance scoring.** Indexed items are scored by a blend of signals: topic match against the intent's candidate topics, embedding similarity between query and item summaries, lexical match on the expanded vocabulary, the event-type prior, and fit to the time prior. The output is not a ranked list first — it is a relevance field over (topic, time), the same coordinate space the matrix renders. The ranked list is a projection of that field, not the primary object.

**(c) Camera solve.** The key principle of the whole search design: **zoom level is confidence.** Given the relevance field, the camera solves for the tightest two-axis window — a time span and a set of lanes — containing roughly 90% of the relevance mass, and flies there. If the field is unimodal and sharp (the query clearly means one week in one sub-topic), the camera zooms deep and the answer is essentially framed for you. If the field is multimodal or diffuse (plausible hits in three topics across two years), the camera deliberately frames wider so all the candidate regions are visible at once. The system never guesses one mode and hides the others — a wide frame honestly showing three hot spots is a correct answer to an ambiguous query, and the user disambiguates by zooming, which is the interaction they already know.

**(d) Overlay rendering.** The relevance field renders as a set of overlays on the existing scene: graded heat bands along each lane, intensity proportional to relevance density, visually akin to the activity spans but in the search accent treatment; numbered ranked pins on the top hits, matching a slim results rail; dimming of non-relevant regions so the eye goes where the mass is; and edge indicators — small directional markers at the viewport edges — whenever meaningful relevance mass sits off-screen, so a zoomed-in view never silently hides a candidate. The results rail is the list-shaped escape hatch for users who want one: a synchronized ranked list in the chrome, where clicking an entry flies the camera to that item's position in the matrix. The rail and the canvas are two views of one result set; selection state is shared.

**(e) Answer cards.** When the wiki already holds the fact — the query is a question whose answer exists on a topic page — search returns the synthesized answer directly, as a card above the rail: the prose answer, plus its citation. The camera simultaneously flies to the cited item on the timeline. The pattern is *answer plus receipt*: the user gets the fact immediately and sees, in context, the source it came from. The card never appears without a citation; an uncitable answer is not shown (per the brief's provenance discipline).

**Lens semantics.** A search is a mode, not a moment. After the camera settles, the query remains active as a lens: the heat, pins, dimming, and rail persist while the user pans and zooms manually, so exploration happens *within* the result field. Manual camera movement never cancels the search. Esc clears the lens and returns the view to its normal appearance (and then continues its usual walk-up behavior on subsequent presses).

**Latency model.** Two stages. Stage one is instant: lexical and index-backed matching (topic names, aliases, stored summaries) paints a provisional heat field in under 100 ms, so the canvas responds at typing speed. Stage two is the smart pass: the query-understanding call and embedding scoring complete asynchronously in roughly one to two seconds, and the field re-flows — heat redistributes, pins re-rank, and the camera adjusts if the solve moved materially. The re-flow is animated and additive; it never blanks the provisional result.

**Architecture implications.** Two, both landing in the brief's existing structures. First, embeddings become a first-class ingest step: the 15-minute sweep computes a vector per indexed item alongside the event row, stored next to the index (sqlite-vec or equivalent inside `courier.db`). Backfill therefore includes embedding computation, which belongs in the token/cost accounting already flagged in the brief. Second, the JSON query API gains a `/search` endpoint beside `/timeline`, returning the structured intent, scored items, a suggested viewport, and an optional answer card. The renderer consumes that response the same way it consumes timeline data — the camera-solve output is a viewport suggestion the client animates to, keeping the renderer liftable per the brief's API-boundary seam.

## Renderer primitives this implies

Search is scoped now, before any rendering code exists, for a structural reason: it dictates canvas-layer primitives that are cheap to design in from day one and painful to retrofit into a renderer built for a static scene. Four of them:

- **A heat/overlay layer** — per-lane graded bands, pins, and dimming, composited over the base scene and independently fade-able as the lens activates and clears.
- **An animated camera** — two-axis fly-to with easing, driven by either user gestures or a search viewport suggestion, with level-threshold crossings (node re-gating, lane merge/split) sequenced inside the flight.
- **Lens/mode state** — the scene graph must know whether a query is active, since it changes hit-testing (pins above nodes), styling (dimming), and Esc behavior.
- **Lane merge/split transitions** — animated re-aggregation as the topic ladder steps, so users can track where events went when lanes collapse.

The chosen architecture supports this: React owns the chrome (breadcrumb, rail, cards, popover content) while an imperative Canvas2D/WebGL scene owns the matrix — the Figma/Mapbox pattern, where the document surface is a hand-rolled scene graph and the framework stops at its edge. All four primitives above belong to the canvas layer. React state never drives per-frame rendering; the two layers communicate through the lens state and camera position, treated as a narrow interface.

## Open questions

- Exact topic-zoom gesture: sidebar-scoped pinch/wheel (spatially discoverable) versus shift+wheel anywhere (faster, but invisible until learned). Prototype both.
- Super-group definition: curated registry roots (Jim maintains Work/Personal by hand) versus derived from hierarchy structure. Curated is the likely v1 answer, but it adds a registry convention.
- Relevance-score calibration: how the blend weights are set and evaluated, and what a test set of real queries against real history looks like.
- Answer-card trust UX: what the card shows when the wiki page is stale relative to newer indexed items — a staleness hint, a lint trigger, or both.
- Whether search history becomes saved lenses — named, re-runnable queries pinned to the chrome. Deliberately out of scope for v1; noted so the lens state isn't designed in a way that precludes it.
