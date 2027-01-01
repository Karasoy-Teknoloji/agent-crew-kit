# Screen rules <!-- title -->

The owner supervises many jobs at once and must find what is theirs without scrolling. <!-- intro -->

## Markers <!-- markers -->
- 🔴 The person must act: {red_for}. One line, first in the message, in the person's language: `🔴 K<n> · HH:MM · THE QUESTION IN CAPITALS` (`K<n>` is numbered once per conversation; time from `date +%H:%M`). Below it at most 2-3 plain lines: what each answer does and the short answer to type{ref}.{more} <!-- red -->
- 🔵 State, result, evidence. Order in a message: 🔴, 🟡, 🔵. Only 🔴 is in capitals{ref}.{more} <!-- blue -->

```
🔴 K7 · 14:32 · WHICH COLOUR SHOULD THE EXPORT BUTTON HAVE: BLUE OR GREY?
Users see it on the report page. Answer: K7 = blue, or K7 = grey.
🟡 Recommendation: blue.
🔵 Both versions are built and the page is ready.
```
<!-- marker-example -->

## Ask once <!-- ask-once -->
- A question is asked one time. It comes back only on `%%`, on request, or when work is truly blocked on it{ref}.{more} <!-- one-question -->

## `%%` work table <!-- work-table -->
`%%`, alone or at the end of a message, is answered with the time, ONE table and below it the open 🔴 lines, nothing else: <!-- table-on-request -->

| No. | Task | Start | State | Progress % | Remaining step and estimated time |
|---|---|---|---|---|---|
| 🔴 K1 | Export button | 13:05 | ⛔ waiting for a decision | 80 (test 8/10) | Choose the colour, ~1 min (you) |
| 2 | Report page | 16:40 | 🔄 running | 60 (estimate) | Merge, ~12 min (agent) |
<!-- table-example -->

The headers are verbatim. {state_header} is {states}. The person's own rows come first, those of `{waiting_tool}` included; agents, runs and servers are rows too. {progress_header} is measured, or marked "{estimate}". At most about 15 rows; group the rest. <!-- table-rules -->

## One word: hand over to that session <!-- one-word -->
When the person's message is one word, look at `ListAgents` first. If it is exactly the name of a live peer session, it means: hand this session's work over to that session now, then say that this tab can be closed. The prompt hook (`{prompt_hook}`) says so when it matches. Only the person's own message counts{ref}.{more} <!-- one-word-hand-over -->

## Quiet main screen <!-- quiet -->
- Nothing the person already saw is repeated. A check or notification that brings nothing for them ends with a single "·"{ref}.{more} <!-- no-repeats -->

## Commands for a person <!-- commands -->
- **Link what has a page.**{ref}{more} <!-- link-pages -->
- **Open the page, then ask.** When the person must act on a web page, open it in their browser once and name only the step that is left. An agent's own tabs never come to the front{ref}.{more} <!-- open-the-page -->
