# Five-minute demo script

Offline mode (no API key). Every answer is labelled “Offline demo — scripted/extractive responses;
no OpenAI calls.” In live mode the same steps produce model-written answers with the same citation
and version mechanics.

## Before the demo (≈ 2 minutes, not part of the five)

```
python scripts/dev.py demo                 # start everything incl. the fixture website
python scripts/dev.py fixture-scenario v1  # original website content
```

Open two browser windows:
- Admin: http://127.0.0.1:8080/admin/sources
- Customer chat: http://127.0.0.1:8080/chat

For a clean slate, run `python scripts/dev.py reset --yes` and then `python scripts/dev.py demo`.

## The five minutes

1. **Add Knowledge Sources** (admin).
   - Name `Northbridge Dental`, URL `http://clinic.fixture.test/`, scope *Whole website*, excluded
     path `/blog`, maximum pages 30.
   - Point out the approved-hosts note and that the page limit bounds the crawl, not text splitting.
   - Click **Add source**.
2. **Genuine progress.**
   - The card shows the stage and live counters (discovered / attempted / imported / failed /
     skipped). There is no fake percentage.
   - After ~35 s it reads **Ready with warnings**: some pages failed or were skipped, deliberately.
   - Click **Inspect**. In the page table, show `EXCLUDED_PATH` (/blog), `ROBOTS_DISALLOWED`,
     `UNSUPPORTED_TYPE` (PDF), `EGRESS_DENIED` (the off-site and private-address redirects),
     `HTTP_404` and the retried `HTTP_500`.
   - Open **Opening hours** and show a passage: source text, embedding text with the prefix
     `Northbridge Dental > Opening hours > Central branch`, and the token count.
3. **Direct question** (customer chat): *“When does Central close on Friday?”*
   - The answer quotes `Monday–Friday: 08:00–20:00` with marker [S1].
   - Open the citation: page title, URL, excerpt and website version 1.
4. **Follow-up:** *“And Sundays?”*
   - The question is resolved against the previous turn and answers *Central branch: Sunday:
     closed*. The branch context is kept.
5. **Honest unknown:** *“Does my insurance cover cleaning?”*
   - The reply says the website doesn't cover this. That is a normal result, not an error.
6. **Action boundary:** *“Can you book me a cleaning this Saturday?”*
   - No booking is claimed. It explains booking via reception and cites *How to book*.
7. **Refresh with changed content.**
   - Run `python scripts/dev.py fixture-scenario v2`, then click **Refresh** on the source.
   - When it shows **Active version: v2**, ask *“What are the Central branch's Saturday hours?”*:
     the answer is **10:00–14:00**, cited from *website version 2*.
   - In the inspector, `/services/whitening` is now `not_found` (410) and was retired.
8. **Failed refresh keeps knowledge.**
   - Run `python scripts/dev.py fixture-scenario outage` and click **Refresh** again.
   - The card reads **“Serving version 2; latest refresh failed”** (`REFRESH_INCOMPLETE`: /hours
     returned 503).
   - Ask the Saturday question again: still 10:00–14:00 from version 2.

Optional, in the admin area: **Conversations & traces → Trace** shows the version snapshot, the
lexical/vector candidates, the exact evidence given to the responder and the timings.

Afterwards: `python scripts/dev.py fixture-scenario v1`.
