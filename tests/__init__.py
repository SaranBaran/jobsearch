"""Tests never use the owner's personal CV template: render tests run on Brown's public template
(or a synthetic one built in the test)."""
from jobsearch.config import settings

settings.setdefault("tailor", {})["own_template"] = ""
