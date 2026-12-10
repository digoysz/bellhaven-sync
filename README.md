# bellhaven-sync

Keeps the CRM in line with Bellhaven Senior Living's public website: scrape every community,
match each one to its CRM account, propose fixes, and let a reviewer approve them.
**Nothing is written to the CRM without an approval.**

```
scrape.py   website -> locations.json            (homepage + paginated directory + detail pages)
match.py    locations + CRM (read only) -> proposals in state.db
app.py      Streamlit review app: evidence, Approve / Reject; approved changes go to the API
state.py    SQLite record of every proposal and decision (makes re-runs safe)
crm.py      API client (token from .env)
.github/workflows/daily.yml, crontab.txt   daily schedule (not live)
```

## Run it
```
pip install -r requirements.txt
copy .env.example .env        # then paste your API token into .env
python scrape.py              # 35 communities
python match.py               # queues proposals
streamlit run app.py          # review and approve
```

## Write-up

**Matching approach.** A facility is identified by its **building, not its name**: names change when
a community is acquired or rebranded, the address does not. I normalize addresses (case,
punctuation, Street->ST, West->W, Pike->PK, ...) and match on street + 5-digit zip; when that
finds nothing, I fall back to a very similar name in the same city (this caught a PO Box address
and a mistyped zip). Name similarity is shown as evidence, not used as the key. Two scraping
traps mattered: one community (Findlay) appears only on the homepage, not in the directory, and
the About page explains why accounts still sit under Harborview and Cedar Trail (acquisitions).

Each location then gets one **surviving** account. When several accounts share the building, the
survivor is the copy that may legally become the Bellhaven account (already under Bellhaven, or
movable under the SOP), preferring revenue history, then the correct parent, then the closest
name. The other copies become duplicates (`duplicate_of_account` = survivor, Inactive), except a
former-owner copy with revenue **and** AR > 0, which keeps its history and gets
`chow_current_account` = survivor. For the survivor itself:
- wrong/no parent, and revenue = 0 or AR = 0 -> re-parent directly (e.g. Lima, Findlay);
- wrong parent with revenue **and** AR > 0 -> SOP: leave it untouched, create a new account under
  Bellhaven, link old -> new via `chow_current_account` (Tiffin, Marietta);
- name or address differs from the website -> update it (only real differences: spelling variants
  such as "Lane" vs "Ln" are the same address and are not proposed).

Websites with no account get a new account. Accounts under the Bellhaven parent that are no
longer on the website get `Needs Review` + a note (the API has no delete, and a human should
confirm a closure). One case is different: Sandusky left the website but the same building now
sits under Millstone; the old account has revenue and AR, so it is linked to Millstone's account
via `chow_current_account` and otherwise left as is.

Judgment calls: Kettering had three zero-revenue copies under three parents; I kept the one whose
name was closest and retired the others. "Union Square Senior Living" (Juniper Point, New Albany)
and "Amberly Manor" (Colorado Springs) look like Bellhaven sites by name but are at different
addresses, so they were treated as other operators' facilities and new accounts were created.
Care types differ only in vocabulary ("Memory Support" = "Memory Care"), so they were not changed.

**Safe re-runs.** Every proposal has a stable key (hash of type, account, location and proposed
values). Approved and rejected keys are never proposed again; retired accounts (duplicates, old
CHOW accounts) and already-flagged accounts are skipped. A second run right after review produces
no new proposals. The app re-checks the SOP against live data before a re-parent, and a split
that fails halfway resumes without creating a second account.

**How AI was used.** I used Claude as a pair programmer, as the brief encourages. It explored the
site and API with me, proposed the matching rules and the judgment calls above, wrote most of the
code and tested the rules on mock data. I agreed the design, ran everything locally, reviewed
each proposal against its evidence before approving it, accepted the judgment calls, and verified
the results in the CRM browser: first a single field update, then an SOP split, then the rest,
and finally a re-run to confirm nothing was re-proposed.

**What I'd build next.** Move contacts to the new account after an SOP split; a shared database
and a hosted review app so the daily job and reviewers see the same state; Slack/email alerts
when a run finds new proposals; a "changed since last run" diff on the website itself; and
reviewer notes on reject.

**Time spent:** about 2 hours elapsed across two sittings, of which roughly 1h20m was focused
work: ~35 min to build and run the pipeline, ~45 min reviewing the proposals and decisions,
recording the demo and submitting.
