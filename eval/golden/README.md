# Golden set

Hand-labelled pages. The only thing that tells you whether a change helped.

**Target: ~200 pages, deliberately unbalanced toward the hard half.**

| Bucket | Count | Why |
|---|---|---|
| Tier-1 platform detail pages (Dice, Eventbrite, Ticketmaster) | ~60 | Should be ~100% via JSON-LD. Regression canary |
| Independent venue pages (RVT, Cafe OTO, Roundhouse, pub venues) | ~80 | **The falsification test.** ~10–30% JSON-LD; this is what the LLM tier must handle |
| Listing / listicle / nav pages | ~30 | Must ABSTAIN. Guards against inventing events |
| Multi-event pages (venue /programme/, Time Out roundups) | ~20 | One page, many events |
| Awkward: PDFs, flyer images, day-precision, multi-day runs | ~10 | The long tail of formats |

## Adding a page

```bash
URL='https://dice.fm/event/...'
curl -sL -A "LocaleBot/0.1" "$URL" -o eval/golden/pages/dice-event-02.html
echo "$URL" > eval/golden/pages/dice-event-02.url
```

Then append one line to `labels.jsonl`:

```json
{"page":"dice-event-02.html","url":"https://...","expect":{"title":"...","starts_local":"2026-10-24T19:45:00","venue_name":"...","price_state":"known","price_min":13.95,"is_cancelled":false}}
```

For a page that should yield nothing: `{"page":"...","expect":"abstain"}`

Pages are gitignored (copyright); `labels.jsonl` is committed.

## Bootstrapped labels — free ground truth from JSON-LD

A page carrying `Event` JSON-LD is free ground truth: strip the markup, hand
the LLM what's left, and score its output against what the JSON-LD said. Run:

```bash
make golden-bootstrap N=400 SEED=42
```

This samples `venue.website` (the same population `eval/bench` samples),
fetches politely (robots-respecting, disk-cached), and for any page whose
JSON-LD validates as an `EventCandidate`, saves the HTML and appends a label
to `labels.jsonl` with **`"bootstrapped": true`**.

**Bootstrapped labels are weaker evidence than a hand label**, marked
distinctly for exactly that reason:
- a page's own JSON-LD can itself be wrong;
- pages that publish JSON-LD are systematically cleaner than the ones that
  don't, so this set is not representative of the independent tail.

`eval/harness/run.py` scores the two sets separately and only the
hand-labelled set can fail the run (see below). **Expect a thin yield** —
`docs/REVIEW-01.md` measured the `Event` JSON-LD rate on independent venue
*homepages* at 3.6%, itself a floor for detail pages. Bootstrapping adds to
the golden set; it does not replace hand-labelling towards the ~200-page
target above.

## Running

```bash
make eval
```

Reports the hand-labelled and bootstrapped sets separately. Exits non-zero
on any miss or false positive **in the hand-labelled set only**.
