# Job search assistant (local, human-in-the-loop)

Nothing in this app sends an email, submits an application or touches LinkedIn. It prepares drafts; you approve and send.
Status: **Stage 2 of 9 — tracker + database, fact bank.**

## Set up (once)
```bash
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e .                     # installs the approved dependencies from pyproject.toml
python -m jobsearch init             # creates data/app.db
```

## Run
```bash
# Put your file at data/networking_tracker.xlsx first (data/ is gitignored)
python -m jobsearch import-xlsx data/networking_tracker.xlsx   # prints which columns it could not map
python -m jobsearch list
python -m jobsearch digest
python -m jobsearch mark 3 sent                # also: replied, "call booked", applied, rejected, offer
python -m jobsearch can-contact 1              # pacing check for org id 1
python -m jobsearch export-xlsx data/networking_tracker_out.xlsx
python -m jobsearch serve                      # http://127.0.0.1:8000  (localhost only)
```

## Fact bank (`data/facts.yaml`, gitignored)
The only source of claims about you. Agents use **approved** facts only, copy the text verbatim and cite the id.
```bash
python -m jobsearch facts check                 # validate + list what is still TODO
python -m jobsearch facts list --status pending
python -m jobsearch facts add my-id --source "project: X" --text "Your own sentence." --use cv
python -m jobsearch facts approve my-id         # refused while the text still contains TODO
```

## Test
```bash
python -m unittest discover -s tests -v
```
Tests use a made-up spreadsheet. **They have not seen your real file**, so your first import is the real test.

## Behaviors worth knowing
- Re-importing is safe (no duplicates) and never moves a status backwards.
- Slash dates like 03/04/2026 are read month-first (US template). 29.11.2026 (dots) is day-first. Change `_DATE_FORMATS` in `src/jobsearch/io/xlsx_map.py` if wrong.
- Unmapped columns are kept and written back on export. Export writes a new workbook: values and header order, not your cell styling.
- "Sent" creates a follow-up reminder after 10 days. Pacing blocks a second message at the same org for 14 days. Both in `config/settings.toml`.
