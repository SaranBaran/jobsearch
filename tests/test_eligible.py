"""Can the owner apply at all? Degree level, term and work permit, read from the posting (made-up wording)."""
import unittest

from jobsearch.agents import eligible
from jobsearch.config import settings

F1 = {"us_status": "f1", "work_authorized": []}


def warn(text, title="Research Intern", location="London", lst="summer", profile=F1):
    return eligible.warnings({"title": title, "text": text, "location": location}, lst, profile, settings["scout"])


class Degree(unittest.TestCase):
    def test_graduate_only(self):
        for t in ("Eligibility: master or Ph.D. student", "Level: Master's or PhD student, or equivalent experience",
                  "Internships are open to graduate-level candidates (or equivalent), pursuing research.",
                  "Currently pursuing a PhD in robotics.", "- PhD student in Machine Learning or a related field.",
                  "Are enrolled in a PhD in computer science", "- Current enrollment in a PhD program in vision.",
                  "Education: currently pursuing an M.S. or Ph.D. in Robotics.", "A PhD is required.",
                  "As a PhD research intern you will tackle open problems.",
                  "Currently working towards a M.S. or Ph.D. in robotics", "Currently studying for a PhD or Master’s in physics.",
                  "- Current graduate student in a quantitative discipline", "- Masters or PhD Degree in Mathematics.",
                  "Master’s degree in public health or a related field.", "• MSc in Computer Science",
                  "Ideal candidates will be in their penultimate year of their PhD studies.",
                  "Pursuing a Master's degree. Exceptional senior undergrads will be considered."):
            self.assertEqual(warn(t), [eligible.DEGREE], t)

    def test_graduate_title(self):
        for t in ("Research Scientist, PhD New College Grad 2027", "Summer Intern, MS/PhD, Research", "Postdoctoral Fellow"):
            self.assertEqual(warn("We study meshes.", title=t), [eligible.DEGREE], t)

    def test_open_to_undergraduates(self):
        for t in ("Currently pursuing a BS, MS, or PhD in Robotics.", "Enrolled in a Bachelor's degree or above.",
                  "You will work alongside PhD students and postdocs.", "A master's degree is a plus.",
                  "Preferably pursuing a Master's degree.", "No PhD required.", "PhD students are also strongly encouraged to apply.",
                  "A Master's degree is an added advantage.", "Our founder has a PhD in biology.",
                  "- Currently pursuing a Bachelor's degree\n- or currently pursuing a Master's degree",
                  "You have mastered Python and MS Office."):
            self.assertEqual(warn(t), [], t)
        self.assertEqual(warn("x", title="Research Intern, BS/MS"), [])


class Term(unittest.TestCase):
    def test_other_term(self):
        for t in ("Spring 2027\nAbout us", "Start: January 2027, or as soon as you can", "Start Date: February 2027",
                  "Position Start Date : March 1st, 2027", "Join our program for the spring of 2027.",
                  "Expected start date: early 2027."):
            self.assertEqual([w.split(":")[0] for w in warn(t)], ["Not summer"], t)
        self.assertEqual(len(warn("x", title="Research Intern (Fall 2027)")), 1)

    def test_summer_or_flexible(self):
        for t in ("Spring 2027 or Summer 2027", "Start date: ASAP", "Starting date: From February 2027",
                  "Start date: June 2027", "Expected graduation between Fall 2027 and Spring 2029.", "Start: May 2027"):
            self.assertEqual(warn(t), [], t)

    def test_job_during_term(self):
        """A working student is hired beside their studies, 15-20 hours a week: not a summer internship."""
        for t in ("Working Student - Robot Learning", "Werkstudent (m/w/d) 3D", "Werkstudent:in Research",
                  "Robotics Operator (20hrs / week)", "Research Assistant, 15-20 hours per week", "Data Analyst - Part-Time"):
            self.assertEqual([w.split(":")[0] for w in warn("We study meshes.", title=t)], ["Not summer"], t)
            self.assertEqual(warn("We study meshes.", title=t, lst="long"), [], t)

    def test_summer_job_with_other_words(self):
        for t in ("Working Student / Internship - Robot Models", "Research Intern (40 hours per week)", "Research Intern",
                  "Working Student, Summer 2027"):
            self.assertEqual(warn("We study meshes.", title=t), [], t)

    def test_long_list_has_no_season(self):
        self.assertEqual(warn("Start Date: February 2027", lst="long"), [])


class Permit(unittest.TestCase):
    def test_permit_needed_already(self):
        for t in ("Applicants must have valid UK work authorization for the duration of the internship.",
                  "Applicants must already have the right to work in the UK, without requiring visa sponsorship.",
                  "The right to work in France (we can't sponsor visas)",
                  "Please apply only if you have the required work authorization to complete the internship."):
            got = warn(t)
            self.assertEqual(len(got), 1, t)
            self.assertTrue(got[0].startswith("Needs a work permit you don't have"), got)

    def test_no_problem(self):
        for t in ("Our pay is competitive, and visa sponsorship is available.", "Visa fees covered.",
                  "We help with your work permit."):
            self.assertEqual(warn(t), [], t)
        need = "You must have valid work authorization."
        self.assertEqual(warn(need, location="New York, NY"), [])                    # F-1: CPT for internships
        self.assertEqual(warn(need, profile={"us_status": "f1", "work_authorized": ["london"]}), [])


if __name__ == "__main__":
    unittest.main()
