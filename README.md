# Job search assistant (local, human-in-the-loop)

Nothing in this app sends an email, submits an application or touches LinkedIn. It prepares drafts; you approve and send.
Status: **Stage 3 of 9 — tracker + database, fact bank, CV Tailor.**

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

## Tailor: one-page CV per job (stage 3)
Needs LibreOffice for the page check: `brew install --cask libreoffice`.
Template: Brown's resume template in `resources/` (`[tailor] template`); every output paragraph is a
copy of one of its paragraphs, its instruction page is dropped. Personal input (gitignored):
`data/cv_base.yaml` (candidate roles and bullets as fact ids, plus either/or groups).
```bash
python -m jobsearch tailor make eth-lab --job job.txt   # -> data/cvs/eth-lab.docx, .plan.yaml, .facts.json
python -m jobsearch tailor render data/cvs/eth-lab.plan.yaml   # after editing the plan by hand
python -m jobsearch tailor pages data/cvs/eth-lab.docx
```
- Text: approved `cv` facts only, copied verbatim. `.facts.json` lists every fact id used.
- Bullets are ranked by keyword overlap with the posting; each role keeps its top `max`. Then the
  CV is re-rendered, dropping the weakest bullet (then `optional` entries) until it is one page.
- Either/or groups keep two versions of the same work out of one CV.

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

## Outreach: message drafts (stage 4)
Drafts only; nothing is sent. Templates (glue text) in `prompts/outreach/`, written from `resources/`.
Your intro/signature fact ids and availability go in `data/outreach.yaml` (copy `config/outreach.example.yaml`).
```bash
python -m jobsearch outreach draft 12 --why "I read your lab's paper on ..."   # kind picked from tracker
python -m jobsearch outreach draft --org 3 --why "..."                          # "Dear <Org> Team"
python -m jobsearch outreach draft 12 --kind thank-you --point "I especially enjoyed hearing about ..."
```
Kinds: inquiry (Laidlaw cold email), informational (Brown alumni email), followup (when the tracker's
follow-up is due), thank-you; LinkedIn version when no email is known. Each draft lands in
`data/drafts/` with a `.facts.json` listing the fact ids used. `can_contact()` runs first.

## Cover letters (stage 4)
One page in Brown's format ("Writing a Cover Letter" in `resources/`): 12pt Times New Roman, 1" margins,
justified, same heading as the CV. Formatting lives in `templates/cover_letter.docx`
(built by `scripts/make_cover_template.py`); glue text in `prompts/cover/letter.txt`.
```bash
python -m jobsearch cover make eth-lab --job job.txt --org "ETH Example Lab" \
  --position "Summer Research Intern position" --why "Your lab's work on ... is ..."
```
Paragraph 1 is your `--why`; paragraphs 2-3 are your two best-matching roles from `data/cv_base.yaml`
(approved CV facts, verbatim); `--role` picks them yourself, `--relate` adds your own linking sentence.

## Scout: find and rank postings (stage 5)
Finds and ranks; never applies, fills forms or submits. Two lists: **Summer** (this summer only) and
**Long-term** (paid, possibly after graduation); an internship that can turn full-time shows in both (`->FT`).
Your goals (visa status, location tiers, weights, priorities) go in `data/scout.yaml`, which is gitignored
(copy `config/scout.example.yaml`). Keyword, screen and place lists are in `config/settings.toml [scout]`.
```bash
python -m jobsearch scout add https://boards.greenhouse.io/<board>/jobs/<id>   # Greenhouse/Lever/Ashby/Workday
python -m jobsearch scout add --text job.txt --org "Example Lab" --title "Research Intern" --url https://...
python -m jobsearch scout lists --dry-run          # public GitHub lists: counts + sample, saves nothing
python -m jobsearch scout lists --days 30          # import (posting text for up to 40 per run)
python -m jobsearch scout watch --add https://lab.example.org/opportunities --name "Example lab"
python -m jobsearch scout watch                    # what changed on watched pages since last time
python -m jobsearch scout h1b-update --file ~/Downloads/Employer_Information.csv   # USCIS Employer Data Hub
python -m jobsearch scout rank                     # both lists; --list summer|long, --all, --limit N
python -m jobsearch scout rank --llm               # optional local LLM re-score of the top 20 + 'check' rows
python -m jobsearch scout show 12                  # every signal behind a score
python -m jobsearch scout set 12 --list both       # fix a list by hand
```
- Screen: `ok` / `check` / `skip`, always with the sentence that caused it. Skipped rows show with `--all`.
- Duplicates: same link or same ATS job id is never stored twice; same org + title + location is stored
  and marked `dupe?`.
- LinkedIn is never fetched (refused in code). robots.txt is obeyed, one request per second per host.
- Each saved posting is also written to `data/postings/<id>.txt` for `tailor make --job` and `cover make --job`.
- uscis.gov blocks automated downloads, so download the Employer Data Hub CSV in a browser and use `--file`.
- Web: `python -m jobsearch serve`, then open `/scout` (Summer / Long-term tabs).

### Gmail job alerts (read-only)
`scout alerts` reads job-alert emails (e.g. LinkedIn's) in your Gmail and adds their jobs; `scout refresh` runs
it after the lists. It opens the inbox read-only (IMAP EXAMINE, messages fetched with BODY.PEEK, so they stay
unread) and has no code that sends, moves or deletes mail. LinkedIn links are stored, never opened: the job is
looked up on the company's public Greenhouse / Lever / Ashby board, and that link and text are used when found.

Set up (once):
1. Turn on 2-Step Verification: myaccount.google.com → Security → 2-Step Verification.
2. Create an app password: myaccount.google.com → Security → 2-Step Verification → App passwords
   (name it `jobsearch`). Google shows 16 letters once.
3. Store it in the macOS Keychain. With `-w` last and no value, `security` asks for the password, so it is not
   in your shell history:
   ```bash
   security add-generic-password -s jobsearch-gmail -a you@example.com -w
   ```
4. In `data/scout.yaml` (gitignored) set `gmail_address: you@example.com` and
   `alert_senders: [jobalerts-noreply@linkedin.com]`.

```bash
python -m jobsearch scout alerts --dry-run         # counts + sample, saves nothing
python -m jobsearch scout alerts                   # first run looks back 14 days (--days N), then only new mail
```
The read position is kept per account, not per sender, so a sender added to `alert_senders` later only gets
mail that arrives after that.
The password is read from the Keychain at login and never printed, logged or saved by the app. A wrong or
revoked password prints `Gmail login failed: check or recreate the app password`.

Revoke access: myaccount.google.com → Security → 2-Step Verification → App passwords → delete `jobsearch`
(this cuts the app off at once), then remove the stored copy:
```bash
security delete-generic-password -s jobsearch-gmail -a you@example.com
```

## People finder: 5 people + 1 recruiter a day (stage 5b)

Copy `config/people.example.yaml` to `data/people.yaml` (gitignored) and set your OpenAlex topics, the team
pages of orgs you like, and your warm-link words.

```
python -m jobsearch people discover            # OpenAlex authors, team pages, your contacts -> the pool
python -m jobsearch people top                 # the pool, best first, with tags
python -m jobsearch people show 12             # every piece of evidence behind a score
python -m jobsearch people tag 12 alma_mater --note "told me at an event"   # a link you know yourself
python -m jobsearch people today               # today's list, all 6 drafted (or open /today)
python -m jobsearch people skip 31 [--never]   # not now (30 days) / never; a replacement is drafted
python -m jobsearch people sent 32             # you sent it yourself: logged, follow-up set
python -m jobsearch people add-recruiter "Name" --org "Org" --url <profile you found>
```

- Ranking: can they bring you in (role) + org fit (Scout scores, topics, place) + warm links with evidence.
  Warm links come only from a person's own page text, OpenAlex affiliation countries, or your `tag`; never
  from a name. Tags are screen labels and never go into a draft.
- One person per org per day; an unsent pick holds its org for 7 days; your 14-day org pacing applies.
- Pool people stay out of the tracker, digest and xlsx export until they are picked.
- Recruiters can't be found without LinkedIn, so the recruiter slot gives Google `site:linkedin.com/in`
  search links. You open them, pick someone, and add them with `add-recruiter`.
- Never: sending, fetching LinkedIn, guessing emails. OpenAlex requests carry no email or personal data.

## Two computers, the same data
The code is in this repo; your data goes through a **private** repo of your own (`src/jobsearch/datasync.py`). One computer at a time is
in use and uploads its changes every 2 minutes; on the other, the app shows "Use it on this computer". If both changed the same
file, the version that gives way is kept in `data/sync-backup/`. Each app start also brings new code, when nothing is changed there.
- The computer that has the data: `python -m jobsearch.datasync start <private repo url>`, then restart the app.
- A new Windows computer: the line at the top of `scripts/setup_windows.ps1`. It installs the programs, the code, your data and the largest
  Qwen4 that fits, and starts the app at every login. By hand: the GitHub sign-in, the two keys, and "Load unpacked" in Chrome.
- One computer's own settings: `config/settings.local.toml`. Restart on Windows: `scripts/windows_app.ps1 restart`.

## The local model
`ollama create qwen4-small -f config/qwen4.Modelfile` makes the model named in `config/settings.toml` ([llm] `model`): Qwen4, small
enough for 16 GB of memory (about 11 GB in use while it writes). On a tighter computer: `ollama pull qwen3.5:4b` and set `model = "qwen3.5:4b"`.

## Chrome extension: an Apply button, and Workday, Amazon and Lever forms (`extension/`)
On a Greenhouse, Ashby, Lever, Workday or Amazon posting it shows an **Apply** button. One click saves the job, writes the Why,
CV and letter, and opens the form filled in. You check it and press Submit; when the site confirms it, the tracker says applied.
The same button is on the app's own job page.

For sites the app does not open itself. It runs in your own Chrome, asks the app on this computer (port 8001) for each
answer, and types it in on every page. You sign in and press Submit. When nothing
required is left on a page it presses Next after 6 seconds; click anywhere to stop it. What it can't answer gets an orange outline.
Install once: open `chrome://extensions`, turn on Developer mode, press "Load unpacked", choose the `extension` folder.
After a change to that folder (with a higher `version` in manifest.json) it loads the new version by itself
the next time you open a job page.
