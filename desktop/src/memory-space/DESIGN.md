# Memory space

What was said, read back: turn to the day, read the line, follow it to where it led, and be back in the conversation
with the draft as it was. This file is where the direction of the module is written down and changed. Record semantics,
scope and privacy stay with the backend contracts; global tokens, faces and curves with the workstation.

## 1. The board, further back

The space is not another sheet. It paints no ground: the workstation's slate, grid and frame stay where they are, and
the module draws only what changes on them.

- The header band is redrawn in place. The conversation's title slot carries the day being read and the talk it was in;
  the memory key keeps its pencil ring; the divergence meter, with the identity under it, chooses what is browsed (never
  what is being talked in).
- The red double rule stands at the same x as in the conversation. Her lines hang from it, yours keep to the right with
  their thin rule. Found lines, a kept line, archive records and kept voices hang from the same rule. There is one
  alignment, not one per view.
- The left margin holds the search where the session list keeps its own, and the ruler of days.
- Pencil red marks where you are and nothing else. Pink is hers: diaries as lozenges, notes as small squares.
- β is not a recolour by hand: every colour comes from the workstation's variables, plus the four named at the top of
  `MemorySpace.css`.

## 2. Three distances, one place

`Place` (`library.ts`) is where the reader is: a talk, a moment and, when there is one, a line, a diary or a record. Ids
only. The page, the ruler and the figure are three distances to the same place; none keeps a position of its own.

| | |
|---|---|
| Page (`Passage.tsx`) | One *sitting*: a stretch of a talk without four hours of silence. The line you came for stands at 36% of the height on every page |
| Ruler (`Rail.tsx`, `railScale.ts`) | Real time, today on top. Each sitting is a tick, longer when more was said. A long history folds, except the month being read |
| Figure (`funnel/`) | A light cone from the first day up to today's disc. Height is the square root of time, bearing is the subject. A young history has a small cone |

The figure is a thing with a volume: a translucent skin whose months take turns light and dark, lines that go behind it,
a matte table round the disc, one strong ring for today (β's red, SG's blue). It can be turned, tipped and brought nearer.
It has no plinth, no legend and no side drawings: what is on it can be read.

- Every point is something: a record on its subject's line at its own date, a sitting in the open by its weekday, her
  diary. No point is placed by a guess about which record came from which talk; that link is drawn (dotted, in pencil) only
  from the page, where the record itself has named its source.
- Pointing shows the words beside it, a click turns to them, points over each other are laid out as a list. A subject's name
  is a button that lays out what was noted under it, so the keyboard gets to the same places.
- A kept line and the one being read are joined by a pencil thread that takes a turn for every week between them.
- `layout.ts` says where things stand, `build.ts` what lines that makes, `figure.ts` how it stands and moves. Two painters
  draw it: `gl.ts`, and `ink.ts` on a 2D canvas where there is no graphics card, the context is lost, or frames stay slow.
  They share the camera, so nothing else knows which one is at work.
- It draws only while something moves. Left alone at full size it turns slowly; beside the page it never does. The first
  sight of a history draws it flat, day by day, then lets the first day sink away from the disc. Reduced motion skips both.

It is never the only way to anything: every sitting is also a tick on the ruler and a page, every record a row in the archive.

## 3. Coming in

1. From a chat mark: the line the record was taken from. No line left: the record itself, as a record. Record gone:
   somewhere recent. Never a neighbour of what was asked for. Several records: they are laid out to choose from.
2. Otherwise where this scope was left, for as long as the app runs.
3. Otherwise her newest diary if it is under two weeks older than the last talk, else the last talk but the one just left.
4. Otherwise what was noted down; otherwise one line saying that there is nothing yet.

The words come first. The figure, notes, voices and search never hold up the page.

## 4. What may stand beside what

- A line is on the day it was said by the clock of the computer reading it, as in the session list; a talk that went past
  midnight stays one page. A line without a time goes with the one before it, or with the day its talk was begun, and shows
  no hour.
- A diary sits after the last line of its range. Without a range it closes its talk and claims no line.
- "记下了 n 条" shows only on a line that a record names as its source. `← date` and `date →` show only between the
  sources of consecutive versions of one fact. Nearness in time is never offered as a source.
- Records speak about "你" and stay in the check layer: behind the note count, in the archive, or alone when they have no
  line left. They are never set as her words.
- Kept voices are a list on the page's own column: the ruler and the figure stay beside it with their days lit, and pointing
  at a line points at its day.
- A voice can be played where it was said if it was kept. Nothing is synthesised, and a missing file says so.
- A kept line stays at the head of the page while other days go by, with a tick for every day between; on the figure the
  thread between the two is drawn in pencil. It is a visit's work and is not saved.

## 5. Moving

- `←` `→` turn, `↑` `↓` move by line and on over the edge. Pointing at the ruler only looks: a click or Enter turns.
- Typing searches: your words, her Japanese, the stored translation, diaries, records. A line and its translation are one
  hit. Enter opens it; it is one action after the words.
- The arrow by a talk's title leaves for that conversation, at the line. Reading never changes the conversation behind the
  page. A talk of the other worldline is only read, so it has no arrow.
- `Esc` undoes one step: an open menu, an archive form, the results, the page a search or a link led to, the space.
  A step back restores the words, the chosen result, the scroll and the line.
- A page turns in the panel duration with a 16 px drift the way you went. The figure follows on a spring (β swings past a
  little). Under reduced motion both change at once and only fade.

## 6. The archive

Pin, correct, assign, create, rename and delete topics, confirm and ignore, retry failed jobs, delete a record or a
diary: all there, behind 档案, set on the same rule. `archiveState.ts` owns its rules (scope epochs, the guard on an
unsaved correction, focus after deletion). Destructive words keep their colour under the pointer.

What is erased leaves the page, the results and the figure before anything is read again.

## 7. Data and privacy

Everything is read from existing endpoints: the list and its `query` search, messages, chart, details, diaries, saved
voices. No request of the reading path writes. Nothing is stored in the browser: no words, queries, excerpts or places.
Every scope reads into a library of its own that is dropped, with its requests, when the scope changes.

The list returns the newest 200 talks. Older ones are found by search and then join the ruler; they cannot be leafed to
until the list pages.

## 8. Words

`copy.ts` is the only place for new words, and it is not the implementer's. `slots.ts` lists what is still to be
written: where it stands, when it shows, what it does, how long it may be. An unwritten label shows as a ruled blank.
None of them may ship.

## 9. Checks

`MemorySpace.test.tsx` states the behaviour above against a small fake backend (`testShelf.ts`), `library.test.ts` the
rules for sittings, diaries, hits and the ruler, `funnel/layout.test.ts` where things stand on the figure. Look at both worldlines, 1440×900 and 1080×640, 200% zoom, reduced
motion, and a library of one line, two months and three years before calling a change to this module done.
