"""UI part 2: the Status page (coming up, applications, people)."""
from datetime import timedelta

from jobsearch import tracker
from jobsearch.agents import status
from tests.test_people_today import DAY1
from tests.test_web_c import WebBase


def D(n):
    return timedelta(days=n)



class Status(WebBase):
    def applied(self, at=DAY1, title="Applied Role"):
        oid = tracker.add_opportunity(self.conn, self.org_a, title, lists="summer")
        tracker.record_event(self.conn, "applied", opportunity_id=oid, at=at)
        return oid

    def job(self, title, deadline, row=None):
        oid = tracker.add_opportunity(self.conn, self.org_a, title, lists="summer", deadline=deadline.isoformat())
        if row:
            self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, first_shown, status) "
                              "VALUES (?, 'summer', 'x', ?)", (oid, row))
        self.conn.commit()
        return oid

    def test_coming_up_is_by_date_and_marks_overdue(self):
        pid = tracker.upsert_person(self.conn, "Fay Follow", self.org_a)
        late = tracker.upsert_person(self.conn, "Lou Late", self.org_a)
        tracker.add_followup(self.conn, DAY1 + D(3), person_id=pid)
        tracker.add_followup(self.conn, DAY1 - D(2), person_id=late)
        self.job("Picked", DAY1 + D(1), "ready")
        for title, days, row in (("Skipped", 1, "skipped"), ("Far", 30, "ready"), ("Never picked", 1, None)):
            self.job(title, DAY1 + D(days), row)
        rows = status.coming_up(self.conn, DAY1)
        self.assertEqual([(r["what"], r["days"]) for r in rows], [("Lou Late", -2), ("Picked", 1), ("Fay Follow", 3)])
        self.assertEqual([r["title"] for r in status.other_deadlines(self.conn, DAY1)], ["Never picked"])

    def test_application_state_follows_the_latest_result(self):
        a = self.applied(at=DAY1 - D(5))
        self.applied(title="Newer")
        pid = tracker.upsert_person(self.conn, "Sam Sent", self.org_a)
        tracker.record_event(self.conn, "sent", person_id=pid, at=DAY1)
        tracker.record_event(self.conn, "sent", person_id=pid, at=DAY1)
        rows = status.applications(self.conn)
        self.assertEqual([(r["title"], r["state"], r["contacted"]) for r in rows],
                         [("Newer", "waiting", 1), ("Applied Role", "waiting", 1)])
        for etype, state in (("rejected", "rejected"), ("call booked", "interview"), ("offer", "offer")):
            tracker.record_event(self.conn, etype, opportunity_id=a, at=DAY1)
            self.assertEqual(status.applications(self.conn)[1]["state"], state)

    def test_applying_twice_is_one_row(self):
        a = self.applied(at=DAY1 - D(5))
        tracker.record_event(self.conn, "applied", opportunity_id=a, at=DAY1)
        self.assertEqual([r["applied_on"] for r in status.applications(self.conn)], [(DAY1 - D(5)).isoformat()])

    def test_result_buttons(self):
        a = self.applied()
        c = self.client()
        page = c.get("/status").text
        self.assertIn("1 applied · 0 interviews · 0 offers · 0 rejected · 1 waiting", page)
        r = c.post(f"/jobs/{a}/result", data={"etype": "call booked"})
        self.assertEqual(r.headers["location"], "/status#applications")
        self.assertIn("1 applied · 1 interviews", c.get("/status").text)
        self.assertEqual(c.post(f"/jobs/{a}/result", data={"etype": "sent"}).status_code, 400)
        self.assertEqual(c.post(f"/jobs/{self.opp}/result", data={"etype": "offer"}).status_code, 404)  # never applied
        self.assertEqual(c.post("/jobs/9999/result", data={"etype": "offer"}).status_code, 404)

    def test_people_next_action_first_then_not_messaged(self):
        for name, days in (("Ann Later", 9), ("Bo Soon", 2)):
            pid = tracker.upsert_person(self.conn, name, self.org_a)
            tracker.record_event(self.conn, "sent", person_id=pid, at=DAY1 - D(20 - days))
            self.conn.execute("UPDATE follow_ups SET due_at = ? WHERE person_id = ?", ((DAY1 + D(days)).isoformat(), pid))
        re_ = tracker.upsert_person(self.conn, "Cy Replied", self.org_a)
        tracker.record_event(self.conn, "sent", person_id=re_, at=DAY1)
        tracker.record_event(self.conn, "replied", person_id=re_, at=DAY1)
        tracker.upsert_person(self.conn, "Di Never", self.org_a)
        self.conn.commit()
        got = status.people(self.conn)
        self.assertEqual([p["name"] for p in got["contacted"]], ["Bo Soon", "Ann Later", "Cy Replied"])
        self.assertIn("Di Never", [p["name"] for p in got["rest"]])
        page = self.client().get("/status").text
        self.assertIn("3 contacted · 1 replied", page)
        self.assertNotIn("Di Never", page)                      # only counted here; the People page lists everyone
        listed = self.client().get("/people").text
        self.assertLess(listed.index("Cy Replied"), listed.index("Di Never"))


del WebBase         # imported base class: don't run its tests here
