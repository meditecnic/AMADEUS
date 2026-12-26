# Memory Design

> Status: **production direction, not visual acceptance**
> Updated: 2026-12-26
> Scope: `desktop/src/memory-space/`: the words page (原话) with the shape of time
> (light cone and its plate), the Archive (档案), Voices (声音), and their SG / β states.

This file is the short production summary of the Memory direction, and the
place to change it.

## 0. Authority and reading order

1. Product semantics, scope, privacy and Archive governance stay owned by the
   frozen Memory contracts and backend schemas. Nothing here renames an API.
2. Record taxonomy and SOUL identity formation are orthogonal.
3. This file owns layout, encoding, states and motion.
4. `docs/amadeus-ui-design-system.md` owns Workstation chrome, global tokens,
   fonts and focus language. Memory borrows that chrome's own hand: the pencil
   ring, the spine with nodes and dot leaders, the floor with end ticks.

## 1. Product thesis

> Memory is the workstation turned to its past. What was said comes first; the
> shape of time and the Archive are ways back to it.

- **原话** is where you read again: every day you talked, a page of what was
  said, and each line opened where it was said. Search, dates, the cone and a
  chat mark all land on a stored line, addressed by conversation id and message id.
- **档案** is where you see, find and change what she wrote down (records).
- **声音** lists lines of hers you kept.
- **时间的形状** (the cone) shows every conversation of the scope as a point:
  today is the disc, the first day the tip. It is a way to step back and land on
  a page again, never a door to pass first.

Nothing is inferred. A line is shown as stored, a count only once it has been
read, and a failure says what is unknown instead of showing zero or nothing.

## 2. Shell

- Memory opens over the whole workstation. The header band lifts away and is
  inert, and the workstation stays mounted underneath, so the draft, attachments,
  selection, scroll position, identity and worldline are untouched. On leaving,
  the door puts focus back on the composer line.
- The workstation's three columns stay where they were: the days stand where the
  session list was, the page where the conversation was, and the figure where her
  stage figure was.
- The band (60px) holds 回到对话 `Esc`, the tabs 原话｜档案｜声音 (the open one
  ringed in pencil), and the scope menu (identity · worldline). The scope menu is
  for browsing only, and the conversation never changes with it.
- Narrow windows: at 1239px and below, the days column is 216px and the figure
  `clamp(280px, 32vw, 400px)`. At 999px and below the figure folds away
  (退远看 still shows it). At 720px and below the days sit above the page.
- Leaving: `Esc` unwinds one layer at a time (scope menu → source → far view →
  out). In the Archive its own back comes first, behind the unsaved-draft guard.
  回到对话 and the header MEMORY key leave through the same guard.
- `/` focuses the find field. ← and → turn the page when the keys are not
  writing somewhere.

## 3. The words page

- **First screen**: the newest conversation of the scope, opened at its end,
  so a line is readable with no steps. A return visit in the same run opens on
  the page it left. That place is kept in memory only; no words, terms or ids
  are written to the browser's storage.
- **A page** is laid out like a notebook entry:
  - The date (EB Garamond, month and day unpadded), the weekday, how long ago
    in pencil, and the time, then 「title」.
  - Who spoke stands in the margin, left of the red margin rule. Her Chinese
    comes first with her Japanese under it, or her Japanese alone. Your words
    stand as you typed them. Each line's time is in pencil.
  - A long conversation shows five turns around the line it was opened for (two
    before, two after), or its first or last four turns. 前面/后面还有 n 句
    opens the rest in the source.
- **The source (原处)** is the whole conversation, read-only and turn-numbered,
  opened with the line a third of the way down. `Esc` returns to the page with
  the search words, the picked result and focus (on that line's 原处 control)
  as they were.
- **Find** waits 220ms after typing and never fires mid-IME-composition.
  - The store names the conversations whose title or words hold the term
    (`GET /api/conversations?query=`).
  - Each is read (four at a time, newest first) and matched here, ignoring case
    and width, so every result carries its line's own id.
  - Results read like the days: newest conversation first, its title row before
    its lines. Each row says whose words they were (你说/冈部说, 她说, 字幕, 标题).
  - Conversations that could not be read are counted as missed ("there may be
    more there"). When nothing matches, it says so.
- **Turning**: 更早 / 更晚 go by date within the scope. Focus stays on the
  page's turn control, so the next press turns again.

## 4. The shape of time

- The points are the scope's conversations (`talk:<id>`), placed by the
  coordinates of section 5. There are no topics, so every point is loose.
- The open page is selected and the search's conversations are marked. The day
  under the pointer or the keys in the days list is marked too (peek). Picking a
  point turns to that page.
- **退远看**: the figure takes the page's columns and turns freely. A pencil
  callout rides on the open page's point with its date, and stepped back also the
  title and the page's first line. **回到这一页** returns.
- **Kept** from the earlier chart: the cone's volume, light, depth and worldline
  materials (β's ember red).
- **Removed**: the zone frame, title block, light-cone diagram, legend and FIG
  footer, the t ruler, the base square under the apex, the bezel rings, rim
  ticks, and the 光锥/图版 toggle.
- `renderCapability.ts` decides when the cone falls back to the plate: a software
  renderer, reduced motion or no WebGL2. The plate then shows a one-line reason
  and a key to try 3D.

## 5. Coordinates

Implemented once in `chartCoordinates.ts` (pure functions, shared by the plate and
the cone). Positions depend only on dates and ids, so the same conversation is
always in the same place.

| Quantity | Rule |
|---|---|
| Origin | The first conversation in this scope |
| θ, distance from the tip | `θ = 9 + 6.2 × √(days since origin)`: each day covers the same area. On the cone, θ is also the height |
| Plate scale | `max(θ_today, θ at 42 days)` maps to 96% of the plate radius; a young chart is drawn at six weeks |
| φ, bearing | Loose points scatter in the widest gaps by id hash |
| Spacing | A point closer than 4.6 θ to an earlier one moves only around its ring; its date never moves and earlier points never move |
| Month rings | One per month start; the ring too close to today is skipped |

## 6. Materials

Geometry, layout and copy are identical across worldlines; only materials change.

| | STEINS;GATE | β |
|---|---|---|
| Accent (today's disc, selection) | `#cdd8da` (the workstation's) | `#e98a4f` |
| Pencil (rings, brackets, "how long ago") | `--log-pencil` | `--log-pencil` (β) |
| Margin rule | `--log-rule` | `--log-rule` (β) |
| Ground | The workstation's, lit where you read | The same, with an ember glow under the cone |

The fonts are the shipped self-hosted families: EB Garamond for dates, Noto Serif
SC/JP for titles and her Japanese, LXGW Neo XiHei for reading, and mono for
captions. No CDN fonts.

## 7. Archive

The Archive keeps its list/detail layout and governance; its redesign is a
separate task. Until then:

- Rows use dividers and space, not cards; raw ids and ISO timestamps stay folded.
- Governance actions live in the selected record.
- Loading, empty, filtered-empty, partial failure and delete sync stay honest. A
  count is shown only once its list has been read.
- A chat mark opens the Archive on the records it names (只看：…).

## 8. Motion

- **Entrance**: the ground fades in (480ms), the spine and margin rule draw down,
  the nodes and rows step in, and the lines fade in order.
- **Page turns** slide 22px in from the side travelled; the source comes 26px
  from the right.
- Pencil marks draw once. Nothing blinks, breathes or pulses.
- **Reduced motion**: only opacity fades of at most 120ms. No drawn strokes, no
  slides, and the plate is chosen by default.

## 9. Accessibility

- The page is an article named by its spoken date and title. Lines are a list
  with who and when in text. The line you came for is `aria-current`.
- A status region announces page turns and search counts.
- The figure is presentation-only: every point is also a day in the list, so
  3D never carries a route alone.
- Focus, selection, error and worldline never rely on colour alone.

## 10. Explicit bans

Never ship:

- a door to pass before a line can be read;
- inferred causes, summaries or counts not read from the store;
- lines whose meaning cannot be stated;
- colour-only encoding;
- edit or delete controls on the words page or the cone;
- achievements, completion meters, fake percentages or sci-fi HUD filler;
- raw UUIDs or ISO timestamps in the default reading layer;
- English-first product copy;
- copies of original game UI or materials.

## 11. Acceptance gates

1. **Five-second read**: whose words, which day, and how to go back.
2. **The vertical slice holds**: chat → Memory → a stored line → its source →
   Memory → chat, with the draft, attachments, selection, scroll position, focus,
   identity and worldline unchanged (`journeys/memory.journey.ts`).
3. Every mark on the cone can be explained by section 5.
4. SG and β are distinguishable in static captures and stay one product.
5. The populated, empty, loading, unavailable, error and deleted states use
   fixtures or governed data, labelled as such.
6. Keyboard, focus, announcements and reduced motion are checked in runtime.
7. Only explicit user acceptance closes a visual slice. Tests, builds and fixture
   screenshots prove integrity, not beauty.
