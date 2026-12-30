"""Fact bank: the ONLY source of claims about you that agents may use (CLAUDE.md hard rule 3).

File: data/facts.yaml (path in config/settings.toml [paths] facts). It lives in data/, so it is
gitignored: it holds personal details.

Each fact:
    id            unique, lowercase-with-dashes, e.g. "brown-vcl-ra". Agents cite this ID.
    text          the claim, written by you. Agents copy it verbatim; they never reword numbers.
    source        where it comes from: "project: ...", "role: ...", "funding: ...".
    allowed_uses  where it may appear: cv, outreach (one or both).
    status        pending (not usable) or approved (usable).

Why pydantic: it rejects a bad file loudly (typo'd field name, missing text, wrong status) instead
of letting an agent silently read half a fact. `extra="forbid"` is what catches unknown fields.

Why only approved facts are exposed to agents: `approved_facts()` is the one function later
stages call. A pending or TODO fact can't leak into a CV because agents never see it.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .config import facts_path

Use = Literal["cv", "outreach"]
Status = Literal["pending", "approved"]
TODO_MARK = "TODO"
_ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")      # unknown field -> error, not silently ignored

    id: str
    text: str
    source: str
    allowed_uses: list[Use] = Field(min_length=1)
    status: Status = "pending"
    inferred: str = ""            # drafted facts: what was guessed (shown to you before you approve)

    @field_validator("id")
    @classmethod
    def _id_format(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError(f"id {v!r} must be lowercase letters/digits joined by dashes, e.g. 'brown-vcl-ra'")
        return v

    @field_validator("text", "source")
    @classmethod
    def _not_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("allowed_uses")
    @classmethod
    def _no_duplicate_uses(cls, v: list) -> list:
        return list(dict.fromkeys(v))              # keep order, drop repeats

    @property
    def is_todo(self) -> bool:
        return TODO_MARK in self.text

    @model_validator(mode="after")
    def _approved_needs_real_text(self):
        # An approved fact with placeholder text would let "TODO: ..." reach a CV.
        if self.status == "approved" and self.is_todo:
            raise ValueError(f"fact {self.id!r} is approved but its text still contains {TODO_MARK}")
        return self


class FactBank(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facts: list[Fact] = []

    @model_validator(mode="after")
    def _unique_ids(self):
        seen, dupes = set(), []
        for f in self.facts:
            if f.id in seen:
                dupes.append(f.id)
            seen.add(f.id)
        if dupes:
            raise ValueError(f"duplicate fact ids: {', '.join(sorted(set(dupes)))}")
        return self

    def get(self, fact_id: str) -> Fact:
        for f in self.facts:
            if f.id == fact_id:
                return f
        raise KeyError(f"no fact with id {fact_id!r}")


class FactBankError(Exception):
    """Raised with a readable message when facts.yaml is invalid."""


# ---------- load / save ----------

@lru_cache(maxsize=4)
def _parse(text: str) -> dict:
    """The YAML as plain data, remembered by the file's text: fitting one CV loads the bank ~100 times.
    Callers never change it (FactBank.model_validate copies)."""
    return yaml.safe_load(text) or {}


def load(path: Path | None = None) -> FactBank:
    path = Path(path or facts_path())
    if not path.exists():
        return FactBank()
    try:
        return FactBank.model_validate(_parse(path.read_text(encoding="utf-8")))
    except yaml.YAMLError as e:
        raise FactBankError(f"{path}: not valid YAML: {e}") from e
    except ValidationError as e:
        raise FactBankError(f"{path}: {_pretty(e)}") from e


_HEADER = """\
# Fact bank. The ONLY source of claims about you that agents may use.
# Write each `text` yourself. Agents copy it verbatim and cite the id.
# status: pending -> not usable. approved -> usable (run: python -m jobsearch facts approve <id>).
# allowed_uses: cv, outreach. Check the file with: python -m jobsearch facts check
# Note: the app rewrites this file on `facts add` / `facts approve`; comments other than this header are not kept.
"""


def save(bank: FactBank, path: Path | None = None) -> None:
    path = Path(path or facts_path())
    data = {"facts": [f.model_dump() for f in bank.facts]}
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(_HEADER + body, encoding="utf-8")
    tmp.replace(path)                              # atomic: a crash never leaves a half-written file


# ---------- operations used by the CLI ----------

def add(fact_id: str, text: str, source: str, uses: list[str], path: Path | None = None) -> Fact:
    """New facts always start pending: approving is a separate, deliberate step."""
    bank = load(path)
    try:
        new = Fact(id=fact_id, text=text, source=source, allowed_uses=uses, status="pending")
        bank = FactBank(facts=[*bank.facts, new])  # re-validates, so a duplicate id is rejected
    except ValidationError as e:
        raise FactBankError(_pretty(e)) from e
    save(bank, path)
    return new


def approve(fact_id: str, path: Path | None = None) -> Fact:
    bank = load(path)
    try:
        f = bank.get(fact_id)
    except KeyError as e:
        raise FactBankError(str(e.args[0])) from e
    if f.is_todo:
        raise FactBankError(f"{fact_id}: text still contains {TODO_MARK}. Write the text in the file first.")
    f.status = "approved"
    save(bank, path)
    return f


def check(path: Path | None = None) -> list[str]:
    """Validate the file (raises FactBankError if invalid) and return non-fatal notes."""
    bank = load(path)
    notes = []
    for f in bank.facts:
        if f.is_todo:
            notes.append(f"{f.id}: text is still a TODO")
        elif f.status == "pending":
            notes.append(f"{f.id}: written but not approved yet")
    return notes


def approved_facts(use: str | None = None, path: Path | None = None) -> list[Fact]:
    """THE function later agents call. Only approved facts, optionally only those allowed for `use`."""
    return [f for f in load(path).facts
            if f.status == "approved" and (use is None or use in f.allowed_uses)]


def _pretty(e: ValidationError) -> str:
    """Turn pydantic's error list into one short line per problem, e.g. 'facts.2.text: must not be empty'."""
    lines = []
    for err in e.errors():
        where = ".".join(str(x) for x in err["loc"]) or "file"
        msg = err["msg"].removeprefix("Value error, ")
        lines.append(f"{where}: {msg}")
    return "; ".join(lines)
