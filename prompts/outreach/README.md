# Outreach templates (glue text)

Fixed sentences around your facts. Written from `resources/` (Laidlaw cold email guide, Brown
"Networking and Informational Interviewing"). Edit freely; the drafter never rewrites them.

Format: an optional first line `Subject: ...`, a blank line, then the body. The closing
("Best regards," / "Warm regards," by tone) and the signature are added by the code (emails only: a LinkedIn message has no name, closing or signature).

Placeholders (`$name`):
- `$salutation`  what follows "Dear" (stored per person, or default from their role)
- `$name`, `$intro`, `$laidlaw`  your facts (ids set in data/outreach.yaml), copied verbatim
- `$interest_org`, `$interest`  "I am interested in <place>, especially ..." (the end is stored per place: typed by you or
  found by the Research button), the second one also asks about their work
- `$credibility`  1-2 approved outreach facts that match the recipient, framed as
  "As a <title> at <org>, I <fact>." (the role line too must be an outreach fact, else "I <fact>.")
- `$shared`  opening line for a shared background (People finder warm signal), from `shared:` in
  data/outreach.yaml, plus a space; empty otherwise
- `$why`  why them: text you pass with `--why`, from your own notes. Never generated.
- `$applied`  "I recently applied for the <title> position. " when the draft is about a job you applied for,
  else empty; `$applied_title` the job title (applied-lead only)
- `$org`, `$season`, `$call_minutes`, `$availability`  from the tracker / config
- `$subject_who`  "Laidlaw Scholar at Brown University" if the Laidlaw fact is set, else "Brown University Student"
- `$laidlaw`  empty when the draft is told to leave it out (see `laidlaw` in `outreach.draft`); in the informational templates it is filled only for an applied job (Dive Deeper)
- `applied-lead.txt` / `linkedin-applied-lead.txt`: you applied; goes to a team lead / hiring manager (role tier
  "lead"); asks them to look at the application or a short call. Others get `informational` with `$applied`.
- follow-up: `$sent_date`, `$topic`, `$original_subject`; thank-you: `$when`, `$point`, `$suggestions`

Stage 5b: `recruiter.txt` / `linkedin-recruiter.txt` are for recruiters (asking about roles is fine there,
so the hiring-phrase ban is skipped). The why-line built from a recipient's paper is the fixed sentence
`EVIDENCE_WHY` in agents/outreach.py: `I came across your recent paper, "<title>".`
