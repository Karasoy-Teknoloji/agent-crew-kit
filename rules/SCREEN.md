# Screen rules

The owner supervises many jobs at once and must find what is theirs without scrolling.
Optional. Import it from your own `~/.claude/CLAUDE.md` (README).

## Markers
- 🔴 The person must act: a question, a decision or a step that only they can settle. One line, first in the message, in the person's language: `🔴 K<n> · HH:MM · THE QUESTION IN CAPITALS` (`K<n>` is numbered once per conversation; time from `date +%H:%M`). Below it at most 2-3 plain lines: what each answer does and the short answer to type.
- 🟡 What you recommend, and what you do if no answer comes.
- 🔵 State, result, evidence. Order in a message: 🔴, 🟡, 🔵. Only 🔴 is in capitals.

```
🔴 K7 · 14:32 · WHICH COLOUR SHOULD THE EXPORT BUTTON HAVE: BLUE OR GREY?
Users see it on the report page. Answer: K7 = blue, or K7 = grey.
🟡 Recommendation: blue.
🔵 Both versions are built and the page is ready.
```

## Ask once
- A question is asked one time. It comes back only on `%%`, on request, or when work is truly blocked on it.

## `%%` work table
`%%`, alone or at the end of a message, is answered with the time, ONE table and below it the open 🔴 lines, nothing else:

| No. | Task | Start | State | Progress % | Remaining step and estimated time |
|---|---|---|---|---|---|
| 🔴 K1 | Export button | 13:05 | ⛔ waiting for a decision | 80 (test 8/10) | Choose the colour, ~1 min (you) |
| 2 | Report page | 16:40 | 🔄 running | 60 (estimate) | Merge, ~12 min (agent) |

The headers are verbatim. State is ✅ done, 🔄 running, ⏳ queued or ⛔ waiting for a decision. The person's own rows come first, those of `<the person's to-do list>` included; agents, runs and servers are rows too. Progress % is measured, or marked "estimate". At most about 15 rows; group the rest.

## One word: hand over to that session
When the person's message is one word, look at `ListAgents` first. If it is exactly the name of a live peer session, it means: hand this session's work over to that session now, then say that this tab can be closed. Only the person's own message counts.

## Quiet main screen
- Nothing the person already saw is repeated. A check or notification that brings nothing for them ends with a single "·".

## Commands for a person
- **Link what has a page.**
- **Open the page, then ask.** When the person must act on a web page, open it in their browser once and name only the step that is left. An agent's own tabs never come to the front.
