"""Common form questions in the wordings real forms use, answered from made-up answers."""
import unittest
from pathlib import Path

from jobsearch import db, tracker
from jobsearch.agents import extension as ext, formfill as ff, formrules

A = {"preferred_name": "Al", "sponsorship": "Yes", "us_authorized": "Yes", "us_unrestricted": "No", "uk_authorized": "No", "other_authorized": "No",
     "ethnicity": "Indigenous", "veteran": "Not a veteran", "gpa": "3.92", "graduation": "May 2030", "graduation_year": "2030",
     "languages": "Klingon (native), English (C2), German (B1)", "disability_physical": "No", "disability_mental": "Yes", "neurodiverse": "Yes",
     "salary": "Open", "salary_ok": "Yes", "in_person": "Yes", "consent": "Yes", "ai_notes": "Yes", "worked_before": "No", "applied_before": "No",
     "relatives": "No", "knows_someone": "Yes", "contact_name": "Bo Example", "sms": "Yes", "offers": "None at the moment", "start_date": "05/15/2027",
     "availability": "May 15, 2027", "location": "Springfield, OH, United States", "country": "United States", "state": "Ohio", "study_level": "Undergraduate",
     "completed_level": "High school", "address": "1 Example Street", "first_name": "Alex", "email": "a@example.org", "phone": "+1 000", "full_name": "Alex Example"}
YN = ["Yes", "No"]


def say(label, options=None, kind=None, **kw):
    """What goes into the form: the option's own words, the text, or None."""
    more = {k: kw.pop(k) for k in list(kw) if k in ("required", "multi", "hint", "max")}
    f = {"label": label, "kind": kind or ("menu" if options else "text"), "options": options, **more}
    r = ext.reply(f, {**A, **kw}, learned={}, why="", project="", org="Org A")
    if r and "pick" in r:
        got = [options[i] for i in r["pick"]]
        return got if len(got) > 1 else got[0]
    return r and next(iter(r.values()))


class Rules(unittest.TestCase):
    def check(self, rows, **kw):
        for label, options, want in rows:
            self.assertEqual(say(label, options, **kw), want, label)

    def test_sponsorship(self):
        self.check([(x, YN, "Yes") for x in (
            "Will you now or in the future require sponsorship for employment visa status (e.g., H-1B visa status)?", "Do you need visa sponsorship?",
            "Will you now or at any point in the future require employer visa sponsorship (e.g., H-1B, TN, O-1)?", "Do you require a visa for the country in which you are applying for a role?",
            "Will you now or in the future require Org A to sponsor you in the UK?", "Will you require immigration sponsorship now or in the future?")])

    def test_permits(self):
        self.check([("Are you legally authorized to work in the United States?", YN, "Yes"), ("Do you have lawful authorization to work in the U.S.?", YN, "Yes"),
                    ("Are you authorized to work in Germany?", YN, "No"), ("Do you currently have the legal right to work in Singapore?", YN, "No"),
                    ("Do you have the legal right to work in the UK without sponsorship?", YN, "No"), ("Do you have a current UK work permit?", YN, "No"),
                    ("Are you authorized to work in the United States without restrictions?", YN, "No"),
                    ("Are you legally eligible to work in the United States today and in the future?", ["Yes, I am legally eligible", "No, I require sponsorship"], "No, I require sponsorship"),
                    ("Are you authorized to work in the country for which you applied?", YN, None),
                    ("Are you authorized to work in the US or Canada?", YN, None),
                    ("Are you authorized to work in the US, or will you require sponsorship?", YN, None)])
        for country, want in (("us", "Yes"), ("other", "No"), ("", None)):
            self.assertEqual(say("Are you authorized to work in the country for which you applied?", YN, job_country=country), want)
        self.assertIsNone(say("Are you authorized to work in Germany?", YN, other_authorized=""))          # nothing is assumed

    def test_a_general_answer_never_overrides_or_overstates(self):
        self.assertEqual(say("Will you require sponsorship to work in the U.S.?", YN, us_sponsorship="No"), "No")
        self.assertEqual(say("Will you require sponsorship to work in the U.S.?", YN, us_sponsorship="No", sponsorship=""), "No")
        uk = "Are you entitled to work in the UK without sponsorship?"
        self.assertIsNone(say(uk, YN, uk_authorized="Yes"))              # a visa may be what allows it
        self.assertEqual(say(uk, YN), "No")

    def test_country_of_a_job(self):
        for place, want in (("London, United Kingdom", "other"), ("Berlin", "other"), ("Pittsburgh, PA", "us"), ("NYC", "us"), ("Chicago, IL; West Lafayette, IN", "us"),
                            ("Zürich, Switzerland", "other"), ("Canada; Santa Clara, CA; United States", ""), ("Remote", ""), ("Nowhereville", ""), ("", ""), (None, "")):
            self.assertEqual(formrules.job_country(place), want, place)

    def test_race_without_her_choice_is_declined(self):
        self.check([("Race", ["White", "Two or More Races", "Other", "Decline To Self Identify"], "Decline To Self Identify"),
                    ("Race", ["White", "Asian", "Other"], "Other"), ("What is your Race/Ethnicity?", ["White", "Indigenous or Native American", "Prefer not to say"], "Indigenous or Native American"),
                    ("VeteranStatus", ["I don't wish to answer", "I identify as one or more of the classifications", "I am not a protected veteran"], "I am not a protected veteran")])

    def test_disability_by_what_is_asked(self):
        self.check([("I have a physical disability:", YN, "No"), ("Do you consider yourself as Neurodiverse?", YN, "Yes"),
                    ("Do you have a disability or chronic condition (physical, visual, auditory, cognitive, mental, emotional, or other)?", YN, "Yes"),
                    ("Do you consider yourself to have a disability?", YN, None), ("Do you need disability accommodations for the interview?", YN, None)])

    def test_gpa_and_graduation(self):
        g = "What is your GPA?"
        self.check([(g, ["3.6 - 4.0", "3.1 - 3.5", "3.0 or under"], "3.6 - 4.0"), (g, ["4.0 or higher", "3.5 - 3.99", "2.99 or below"], "3.5 - 3.99"),
                    (g, ["3.9 +", "3.7 - 3.89", "below 3.0"], "3.9 +"), (g, ["4.0", "3.9", "3.8"], "3.9"), ("CGPA", None, "3.92"), ("What is your cumulative graduate GPA?", None, None),
                    ("When do you graduate?", ["Sept - Dec 2029", "Jan - April 2030", "Already Graduated", "Other"], "Other"),
                    ("Expected graduation date", ["August 2029 - December 2029", "January 2030 - July 2030"], "January 2030 - July 2030"),
                    ("What is your expected (or actual) graduation year?", ["2029", "2030"], "2030"), ("High school graduation year", ["2029", "2030"], None),
                    ("What is your current level of study?", ["Undergraduate", "Masters"], "Undergraduate"),
                    ("Please select your highest completed level of education.", ["High School Diploma or GED", "Bachelor's Degree"], "High School Diploma or GED")], required=True)

    def test_nom_next_to_prenom_is_the_last_name(self):
        ask = lambda *labels: [ff.answer_for(f["label"], {"first_name": "Alex", "last_name": "Example", "full_name": "Alex Example"})
                               for f in formrules.surname([{"label": x} for x in labels])]
        self.assertEqual(ask("Prénom*", "Nom*"), ["Alex", "Example"])
        self.assertEqual(ask("Nom*"), ["Alex Example"])

    def test_languages(self):
        cefr, words = ["C2", "C1", "B2", "B1", "A"], ["Basic", "Conversational", "Professional Working Proficiency", "Full Professional Proficiency", "Native/Bilingual"]
        self.check([("How would you describe your german language skills?", cefr, "B1"), ("How would you describe your english language skills?", cefr, "C2"),
                    ("English proficiency level", words, "Full Professional Proficiency"), ("German proficiency level", words, "Conversational"),
                    ("What is your level of English (spoken and written)?", ["Beginner (A1-A2)", "Intermediate (B1-B2)", "Advanced (C1-C2)", "Fluent", "Native"], "Fluent"),
                    ("What is your level in French?", ["Mother tongue", "Fluent", "Beginner"], "Beginner"), ("What is your level in French?", ["Mother tongue", "Fluent"], None), ("What is your level in French?", ["Fluent", "None"], "None"),
                    ("Are you fluent in Dutch or a native?", YN, "No"), ("Are you fluent in English?", YN, "Yes"), ("Is English your primary language?", YN, None),
                    ("Which languages do you speak?", None, A["languages"]), ("What programming languages do you know?", None, None)])

    def test_money_office_and_dates(self):
        self.check([("What are your salary expectations?", None, "Open"), ("What is your target annual salary (*gross*)?", None, "Open"), ("What is your current salary?", None, None),
                    ("The base salary is $1. Does this align with your compensation expectations?", YN, "Yes"),
                    ("This role requires a hybrid work schedule, with 3 days per week in the office. Are you willing to work on this schedule?", YN, "Yes"),
                    ("Are you willing to relocate to Berlin?", YN, "Yes"), ("This role requires you to work fully on-site. Are you willing to do that?", YN, "Yes"),
                    ("Are you able to commit to a full-time, on-site internship from June to December?", YN, None),
                    ("Can you confirm you are legally authorized to work in the UK onsite?", YN, "No"), ("Which office is your preference?", ["A", "B"], None),
                    ("What is your earliest possible starting date?", None, "05/15/2027"), ("When can you start?", None, "May 15, 2027")])
        offered = ["Within two weeks of accepting.", "More than 30 days, but within 60 days of accepting.", "More than 60 days after accepting."]
        for today, want in (("2026-12-31", offered[2]), ("2027-04-30", None)):
            self.assertEqual(formrules.later_than(offered, "05/15/2027", today), [2] if want else [], today)

    def test_required_boxes_are_ticked_and_others_are_not(self):
        for label, options in (("Privacy Statement", ["I Agree"]), ("Data Consent", ["I agree", "No, I do not agree"]), ("Personal Data", ["I accept and agree to it"]),
                               ("I hereby certify that all information in my application is true", ["I agree"]), ("Privacy Policy", ["Acknowledge & Confirm"])):
            self.assertEqual(say(label, options, required=True), options[0], label)
            self.assertIsNone(say(label, options), label)
        for label in ("I consent to marketing emails", "Consent to keep my data for future opportunities", "I agree to a non-compete agreement"):
            self.assertIsNone(say(label, ["I agree"], required=True), label)
        self.assertEqual(say("Do you consent to the use of an AI interview assistant to help with note-taking?", ["Yes, I consent.", "No, I've updated it."], required=True), "Yes, I consent.")

    def test_worked_applied_and_people_she_knows(self):
        self.check([("Have you worked at Org A before?", YN, "No"), ("Have you worked at Org A?", ["I am a previous employee", "I have never worked there"], "I have never worked there"),
                    ("Have you previously applied to work at Org A?", YN, "No"), ("Do you have any relatives currently working for Org A?", YN, "No"),
                    ("Do you know any current or former employee of Org A?", YN, "Yes"), ("If yes, name the employee you know", None, "Bo Example"),
                    ("Were you referred by an employee you know?", YN, None), ("Tell us about a project you worked on before", None, None)])

    def test_messages_offers_names_and_places(self):
        four = ["Yes - I consent to receiving SMS text messages", "No - I do not consent to receiving SMS text messages",
                "Yes - I consent to receiving WhatsApp messages", "No - I do not consent to receiving WhatsApp messages"]
        self.assertEqual(say("Phone", four, kind="choice", multi=True), [four[0], four[2]])
        self.assertEqual(say("Phone", four, kind="choice"), four[0])          # only one can be chosen: texts
        self.check([("Would you like to receive communications via SMS and/or WhatsApp?", YN, "Yes"), ("Preferred First Name", None, "Al"), ("Preferred Name*", None, "Al"),
                    ("Do you have any existing interview processes, offers or pressing deadlines?", None, "None at the moment"), ("Do you have other offers?", YN, "No"),
                    ("Prénom", None, "Alex"), ("Adresse e-mail", None, "a@example.org"), ("Téléphone", None, "+1 000"), ("Legal Full Name", None, "Alex Example"),
                    ("City and State", None, A["location"]), ("Please select your current location.", ["Albania", "United States"], "United States"),
                    ("Which U.S. State or Canadian Province do you reside in?", ["Ohio", "Utah"], "Ohio"), ("Address Line 1", None, "1 Example Street")])

    def test_yes_alone_never_answers_a_question_that_wants_an_explanation(self):
        self.assertIsNone(say("Are you willing to relocate? If yes, please explain.", kind="long"))
        self.assertEqual(say("Are you willing to relocate?", kind="long"), "Yes")

    def test_wrong_answers_seen_on_real_forms(self):
        for label in ("Is there any other context you'd like to share about your U.S. immigration sponsorship needs?",
                      "What is the earliest date you could realistically start this internship onsite in Exampletown?",
                      "Your view: What do you believe are the most pressing problems? If hybrid, on-site or remote matters, say so."):
            for kind in ("text", "long"):
                self.assertNotEqual(say(label, kind=kind), "Yes", label)
        self.assertEqual(say("Do you require sponsorship?"), "Yes")
        self.assertIsNone(say("We have a hybrid culture. Are you able to work out of our office?", ["Yes, I am local and can come in.", "No, but I would relocate"]))
        self.assertEqual(say("Are you able to work out of our hybrid office?", ["Yes, I am local and can come in.", "I need to relocate but can come in.", "No, I cannot."]),
                         "I need to relocate but can come in.")
        self.check([("If you do not currently reside near the location of this role, are you willing to relocate?", YN, "Yes"),
                    ("Will you require immigration sponsorship in the future to maintain authorization to work in the United States?", YN, "Yes")], us_sponsorship="Yes")
        for label in ("You must maintain the strict confidentiality of all information. I acknowledge this.", "I acknowledge my continuing legal obligations to my employers",
                      "I affirm that I am strictly prohibited from using any information", "Do you acknowledge and agree to comply with our AI policy?"):
            self.assertIsNone(say(label, ["I agree", "Yes"][:1], required=True), label)
        self.check([("This is a 4-month hybrid internship. Does this timeline align with your availability?", YN, None), ("Have you previously worked in the legal tech industry?", YN, None),
                    ("Have you previously worked for an Org A client?", YN, None), ("Which state do you currently reside in?", None, "Ohio")])

    def test_more_wordings_of_known_answers(self):
        more = {"grad_student": "No", "cs_degree": "Yes", "in_us": "Yes", "heard": "Through alumni", "school": "Example University", "discipline": "Computer Science"}
        self.check([("Are you currently enrolled in a university in a PhD program?", YN, "No"), ("Are you currently on a PhD programme?", YN, "No"),
                    ("What degree are you currently pursuing?", ["Bachelor's", "Master's", "PhD"], "Bachelor's"), ("Highest degree (achieved OR in progress)", ["Associates", "Bachelors", "Masters"], "Bachelors"),
                    ("Are you currently pursuing a degree in Computer Science, Computer Engineering, or a related field?", YN, "Yes"),
                    ("Are you currently enrolled in a PhD program in Computer Science or a related field?", YN, "No"),
                    ("Are you currently based in the United States?", YN, "Yes"), ("Do you currently reside within the continental United States?", YN, "Yes"),
                    ("How did you first learn about Org A?", ["Employee referral", "Company website"], "Company website"), ("How did you find us?", None, "Through alumni"),
                    ("Are you open to relocation for this role?", YN, "Yes"), ("If you do not reside near the location in which this role is located, are you willing to relocate?", YN, "Yes"),
                    ("What university are you currently attending?", ["Uni A", "Other"], "Other"), ("Current School Name", ["Example University", "Other"], "Example University"),
                    ("Which college did you attend?", ["Example University (OH)", "Other"], "Example University (OH)"),
                    ("What is your latest field of study?", ["Mathematics", "Computer Science"], "Computer Science")], **more)
        self.assertEqual(say("GDPR Notice", ["Acknowledge/Confirm"], required=True), "Acknowledge/Confirm")

    def test_disability_dates_experience_and_other_citizenships(self):
        more = {"disability": "Yes", "months": "3.5 months (May 15 to September 1)", "end_date": "09/01/2027", "summer_weeks": "Yes", "full_time_years": "0", "other_citizenship": "No",
                "sanctioned_country": "No", "citizenship": "United States"}
        self.check([("Do you consider yourself to have a disability?", YN, "Yes"), ("Voluntary Self-Identification of Disability", ["Yes, I have a disability", "No, I do not", "I do not want to answer"], "Yes, I have a disability"),
                    ("I have a physical disability:", YN, "No"), ("Latest internship completion date possible", None, "09/01/2027"),
                    ("Internship Duration", ["3 months", "4 months", "12 months"], "3 months"), ("How long can you work as an intern?", ["At least for 3 months", "At least for 6 months"], "At least for 3 months"),
                    ("How many months would you be available for the internship?", None, more["months"]), ("Internship Duration", ["6 months", "12 months"], None),
                    ("Are you available for at least a 12 week internship in Summer 2027?", YN, "Yes"),
                    ("How much full-time professional software engineering experience do you have (excluding internships)?", ["0 years", "Less than 1 year", "1–2 years"], "0 years"),
                    ("Do you currently hold any other (dual) nationality or citizenships?", ["I do not hold any other nationality", "British"], "I do not hold any other nationality"),
                    ("Have you previously held any other (dual) nationality or citizenships?", ["I have not previously held any other", "British"], "I have not previously held any other"),
                    ("Do you hold dual citizenship?", ["Yes", "No", "I do not wish to answer"], "No"), ("Nationality", ["British", "American"], "American"),
                    ("Is your most recent country of citizenship one of the following countries: North Korea; Syria; Iran; or Cuba?", YN, "No"),
                    ("Are you able to start on the 1st of February for a duration of 5 months?", YN, None)], **more)

    def test_gpa_only_where_the_form_insists(self):
        self.assertIsNone(say("What is your GPA?", required=False))
        self.assertEqual(say("What is your GPA?", required=True), "3.92")
        self.assertIsNone(say("What was your high school GPA?", required=True))

    def test_study_and_place_questions_from_new_forms(self):
        more = {"start_date": "05/15/2030", "school_start_year": "2026", "school_start_month": "September", "graduation": "May 2030", "final_year": "Yes", "grad_student": "No", "python": "Yes",
                "still_enrolled": "Yes", "school_country": "United States", "had_internship": "Yes", "in_person": "Yes", "all_locations": "Yes", "sponsorship": "Yes"}
        now = "require immigration sponsorship by our company to maintain your employment eligibility (e.g., H-1B or any immigration work authorization)?"
        self.check([("Start date year*", None, "2026"), ("Start date month", ["August", "September"], "September"), ("When is your earliest possible starting date?", None, "05/15/2030"),
                    ("I'm a current student aiming to complete my degree in either Fall 2029 or Spring 2030.", YN, "Yes"), ("I'm a current student aiming to complete my degree in either Fall 2028 or Spring 2029.", YN, None),
                    ("Are you currently enrolled in a graduate program (e.g., Master’s, PhD) or entering your final year of an undergraduate program?", YN, "Yes"),
                    ("Are you proficient with Python coding?", YN, "Yes"), ("Will you remain enrolled as a student throughout the whole internship period?", YN, "Yes"),
                    ("Where is your university based?", ["Austria", "United States"], "United States"),
                    ("Where is your university based?", ["Austria", "Germany", "Non-EU/EFTA"], "Non-EU/EFTA"), ("Where is your university based?", ["Austria", "Germany"], None),
                    ("Have you previously completed at least 1 internship or have relevant full-time experience?", YN, "Yes"),
                    ("This role is in person SF, is that do-able?", YN, "Yes"), (f"Will you in the future {now}", YN, "Yes"),
                    (f"Will you now {now}", YN, "No"), ("Will you now or in the future require sponsorship?", YN, "Yes"),
                    ("What type of internship are you planning to do?", ["Mandatory", "Voluntary"], "Voluntary")],
                   **more, sponsorship_now="No", internship_type="Voluntary")
        self.assertIsNone(say(f"Will you now {now}", YN, **more))
        self.assertEqual(say("Select all locations you would be open to being placed for an in-person internship", ["Town A", "Town B"], "choice", multi=True, **more), ["Town A", "Town B"])

    def test_one_place_is_chosen_in_the_owners_order(self):
        order = {"all_locations": "Yes", "location_order": "Boston; New York; West Coast; closest to Philadelphia"}
        self.check([("Please indicate your preferred office location", ["Chicago", "New York", "Boston", "San Francisco"], "Boston"),
                    ("What is your preferred work location?", ["Chicago", "NYC", "London"], "NYC"),
                    ("Please select your top preferred location *", ["Austin, TX", "Chicago, IL", "Seattle, WA"], "Seattle, WA"),
                    ("First Preferred Location", ["Paris", "London", "Zurich"], "London"),
                    ("Which office is your preference?", ["Austin", "Washington, DC", "Chicago"], "Washington, DC"),
                    ("Preferred location", ["Cambridge, UK", "New York"], "New York"),
                    ("Preferred location", ["Remote", "Toronto", "Denver"], "Toronto"),
                    ("Preferred location", ["Example Town", "Chicago"], None),                 # how far is that? the owner's
                    ("Preferred location", ["Example Town", "Boston"], "Boston"),
                    ("Second Preferred Location", ["Paris", "Boston"], None),
                    ("Which office are you currently based in?", ["Boston", "Paris"], None)], **order)
        self.assertEqual(say("Which office are you applying to?", ["London", "New York", "Either"], job_location="London, UK", **order), "London")   # the posting decides
        self.assertEqual(say("Location preference", ["Chicago", "Boston"], "choice", multi=True, **order), ["Chicago", "Boston"])                    # tick all: every place
        self.assertIsNone(say("Preferred location", ["Boston", "Chicago"], all_locations="Yes"))
        self.assertIsNone(say("Preferred location", all_locations="Yes", location_order=order["location_order"]))                                   # a text box

    def test_short_experience_questions(self):
        mine = {"coding_agents": "Yes. I made a tool.", "ml_training": "Yes, a small model.", "python": "Yes"}
        self.check([("Are you proficient with using coding agents for development (tool a, tool b, etc.)? Briefly describe your experience.", None, "Yes. I made a tool."),
                    ("Have you trained ML models in PyTorch, Tensorflow, JAX, or similar? Briefly describe your experience.", None, "Yes, a small model."),
                    ("Are you proficient with Python coding?", YN, "Yes"), ("Have you trained a team before?", None, None)], **mine)

    def test_gpa_in_words_outside_the_us(self):
        """3.92 is a bad mark on scales where 1 is best."""
        g = "What is your current grade average (e.g. GPA or Notendurchschnitt)?"
        self.assertEqual(say(g, required=True, job_country="other"), "3.92 out of 4.0 (US GPA)")
        self.assertEqual(say(g, required=True, job_country="us"), "3.92")

    def test_salary_as_a_number(self):
        pay = {"salary": "Open", "salary_us": "90000", "salary_other": "40000"}
        f = {"label": "What is your target annual salary?", "kind": "text", "number": True}
        tell = lambda f, **more: ext.reply(f, {**A, **pay, **more}, learned={}, why="", project="", org="")
        self.assertEqual(tell(f, job_country="us"), {"text": "90000"})
        self.assertEqual(tell(f, job_country="other"), {"text": "40000"})
        self.assertIsNone(tell(f, job_country=""))                                     # which country? then it is the owner's
        self.assertEqual(tell({**f, "number": False}, job_country="us"), {"text": "Open"})
        self.assertIsNone(tell({**f, "label": "What is your expected salary per hour?"}, job_country="us"))
        self.assertEqual(tell({"label": "How many months can you work as an intern?", "kind": "text", "number": True}, months="3.5 months"), {"text": "3.5"})
        self.assertEqual(tell({"label": "Number", "kind": "text", "tel": True}, phone="+1 555 0100"), {"text": "+1 555 0100"})
        self.assertIsNone(tell({"label": "Emergency contact number", "kind": "text", "tel": True}, phone="+1 555 0100"))

    def test_where_the_transcript_is_kept(self):
        self.assertEqual(ff.transcript_path().name, "transcript.pdf")

    def test_files(self):
        self.assertEqual([formrules.file_for(x) for x in ("Resume/CV*", "Cover Letter", "Lettre de motivation", "Undergraduate Transcript", "Transcript of records", "Graduate Transcript", "Other")],
                         ["cv", "letter", "letter", "transcript", "transcript", None, None])


class AboutTheJob(unittest.TestCase):
    def setUp(self):
        self.c = db.connect(":memory:")
        db.migrate(self.c)
        self.org = tracker.get_or_create_org(self.c, "Org A")
        self.opp = tracker.add_opportunity(self.c, self.org, "Intern")
        self.c.execute("UPDATE opportunities SET location = 'Berlin' WHERE id = ?", (self.opp,))

    def person(self, name, **kw):
        cols = {"name": name, "org_id": self.org, "in_tracker": 1, "status": "sent", **kw}
        self.c.execute(f"INSERT INTO people ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", tuple(cols.values()))

    def facts(self):
        return formrules.about_job(self.c, self.opp)

    def test_nobody_and_nothing(self):
        self.assertEqual(self.facts(), {"job_country": "other", "job_location": "Berlin", "applied_before": "No", "knows_someone": "No"})
        self.person("Cold Message", relationship="LinkedIn")                 # wrote once, no answer: not someone she knows
        self.person("Org A", relationship="Other", status="replied")         # the place itself
        self.assertEqual(self.facts()["knows_someone"], "No")

    def test_people_she_knows(self):
        self.person("Re Plied", relationship="LinkedIn", status="replied")
        self.person("Al Umna", relationship="Alumni list, Brown")
        got = self.facts()
        self.assertEqual((got["knows_someone"], got["contact_name"]), ("Yes", "Re Plied, Al Umna"))

    def test_an_earlier_application(self):
        other = tracker.add_opportunity(self.c, self.org, "Another role")
        self.c.execute("UPDATE opportunities SET status = 'applied' WHERE id = ?", (other,))
        self.assertEqual(self.facts()["applied_before"], "Yes")
        self.c.execute("UPDATE opportunities SET status = 'new' WHERE id = ?", (other,))
        self.c.execute("UPDATE opportunities SET status = 'applied' WHERE id = ?", (self.opp,))
        self.assertEqual(self.facts()["applied_before"], "No")               # this application itself


if __name__ == "__main__":
    unittest.main()
