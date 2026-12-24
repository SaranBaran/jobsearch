"""People finder source: leads from an old chat you pasted into data/seed_chat.txt.

The chat may have invented people or roles, so every lead is stored with pool='lead' and is never picked
until a real page confirms it (People finder discovery, or `people confirm <id> --url <page>`).
With a local LLM (Qwen via llm.chat) the text is read by the model; without one (or on a bad reply) a rule
reader handles list lines like:  3. **Name**, role at Org, other notes (City)
"""
from __future__ import annotations

import json
import re

from .. import llm
from ..config import ROOT
from .people_openalex import Candidate

PROMPT = ROOT / "prompts" / "people" / "seed_extract.txt"
_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+\*\*(.+?)\*\*\s*[,:–-]?\s*(.*)$")
_ROLE_WORDS = ["trainer", "analyst", "founder", "co-founder", "alum", "alumna", "alumnus", "director",
               "coordinator", "instructor", "intern", "manager", "president", "researcher", "professor",
               "engineer", "lead", "head", "fellow", "editor", "scientist", "officer", "investigator", "journalist"]
_ROLE_RX = re.compile(r"\b(" + "|".join(map(re.escape, _ROLE_WORDS)) + r")s?\b", re.I)
_OF_RX = re.compile(r"^(.*\b(?:founder|co-founder|president|director|head)\b)\s+of\s+(.+)$", re.I)
_AT_RX = re.compile(r"^(.+?)\s+at\s+(.+)$")


def _parse_line(name: str, desc: str) -> Candidate:
    """Rule reader for one list item: the first org-looking part is the org, the first role part the role."""
    parens = re.findall(r"\(([^)]*)\)", desc)
    plain = re.sub(r"\s*\([^)]*\)", "", desc)
    role = org = ""
    for seg in [s.strip() for s in plain.split(",") if s.strip()]:
        if seg.lower().startswith("ex-"):
            continue                                   # a former job, not where they are now
        m = _AT_RX.match(seg) or _OF_RX.match(seg)
        if m:
            role = role or m.group(1).strip()
            org = org or m.group(2).strip()
        elif _ROLE_RX.search(seg):
            role = role or seg
        elif not org:
            org = seg
    if not org:                                        # "(Org1, Org2, Org3)": a list of employers
        lists = [p for p in parens if "," in p]
        if lists:
            org = lists[0].split(",")[0].strip()
    return Candidate(name=name.strip(), org=org, role=role, bio=desc.strip(), found_via="seed")


def _rule_leads(text: str) -> list[Candidate]:
    out = []
    for line in text.splitlines():
        m = _ITEM.match(line)
        if m:
            out.append(_parse_line(m.group(1), m.group(2)))
    return out


def _llm_leads(text: str, chat_fn) -> list[Candidate] | None:
    try:
        reply = chat_fn([{"role": "user", "content": PROMPT.read_text(encoding="utf-8") + text}])
    except llm.LLMUnavailable:
        return None
    m = re.search(r"\[.*\]", reply or "", re.S)
    if not m:
        return None
    try:
        items = json.loads(m.group(0))
    except ValueError:
        return None
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict) and str(it.get("name", "")).strip() and str(it.get("org", "")).strip():
            out.append(Candidate(name=str(it["name"]).strip(), org=str(it["org"]).strip(),
                                 role=str(it.get("role") or "").strip(), bio=str(it.get("why") or "").strip(),
                                 found_via="seed"))
    return out or None


def extract_leads(text: str, chat_fn=None) -> list[Candidate]:
    """People named in the chat text, as unconfirmed leads (found_via='seed')."""
    return _llm_leads(text, chat_fn or llm.chat) or _rule_leads(text)
