"""H-1B sponsor history: public USCIS H-1B Employer Data Hub counts per employer.

uscis.gov blocks automated downloads (HTTP 403), so the usual path is: download the CSV in your
browser from the Employer Data Hub, then `scout h1b-update --file <path>`. Both the newer
(tab-separated, often UTF-16) and the older comma-separated layouts are read.
A missing match never means "does not sponsor"; it only means no data.
"""
from __future__ import annotations

import csv
import io
import re
import sqlite3
from pathlib import Path

from .scout_fetch import FetchError

_SUFFIX = r"\b(inc|llc|l l c|corp|corporation|co|company|ltd|limited|lp|llp|plc|gmbh|the|pc)\b"


def norm_employer(name: str) -> str:
    s = re.sub(r"[^\w\s]", " ", (name or "").lower())
    s = re.sub(_SUFFIX, " ", s)
    return " ".join(s.split())


def decode(data: bytes) -> str:
    """USCIS exports are often UTF-16 with a BOM; fall back to UTF-8 / Latin-1."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _int(v) -> int:
    try:
        return int(str(v).replace(",", "").strip() or 0)
    except ValueError:
        return 0


def load_csv(conn: sqlite3.Connection, text: str, fiscal_year: str, source: str) -> int:
    """Sum initial + continuing approvals per normalized employer; replaces those years' rows.
    Returns the number of employers stored."""
    first = text.splitlines()[0] if text else ""
    delim = "\t" if first.count("\t") > first.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    heads = reader.fieldnames or []
    name_col = next((h for h in heads if "employer" in h.lower()), None)
    fy_col = next((h for h in heads if "fiscal" in h.lower()), None)
    appr_cols = [h for h in heads if "approval" in h.lower()]
    if not name_col or not appr_cols:
        raise ValueError("not a USCIS H-1B Employer Data Hub file (no Employer / Approval columns)")
    totals: dict[tuple[str, str], int] = {}
    for row in reader:
        name = norm_employer(row.get(name_col) or "")
        if not name:
            continue
        fy = str(row.get(fy_col) or fiscal_year).strip() if fy_col else fiscal_year
        totals[(name, fy)] = totals.get((name, fy), 0) + sum(_int(row.get(c)) for c in appr_cols)
    # Reloading the same file replaces its rows; other files for the same year are kept and add up.
    for fy in {fy for _, fy in totals}:
        conn.execute("DELETE FROM h1b_sponsors WHERE fiscal_year = ? AND source = ?", (fy, source))
    conn.executemany("INSERT INTO h1b_sponsors (name_norm, fiscal_year, approvals, source) VALUES (?,?,?,?)",
                     [(n, fy, a, source) for (n, fy), a in totals.items()])
    conn.commit()
    return len({n for n, _ in totals})


def _fy_from(name: str) -> str:
    m = re.search(r"(20\d\d)", name)
    return m.group(1) if m else "unknown"


def update(conn: sqlite3.Connection, fetcher, urls: list[str] | None, files: list[Path] | None) -> dict:
    loaded, failed = {}, []
    for url in urls or []:
        try:
            text = fetcher.get_text(url)
            n = load_csv(conn, text, _fy_from(url), url)
            loaded[_fy_from(url)] = n
        except (FetchError, ValueError) as e:
            failed.append((url, str(e)))
    for f in files or []:
        try:
            text = decode(Path(f).read_bytes())
            fy = _fy_from(Path(f).name)
            n = load_csv(conn, text, fy, Path(f).name)
            years = [r[0] for r in conn.execute("SELECT DISTINCT fiscal_year FROM h1b_sponsors")]
            key = fy if fy in years else (max(years) if years else fy)
            loaded[key] = n
        except (OSError, ValueError) as e:
            failed.append((str(f), str(e)))
    return {"loaded": loaded, "failed": failed}


def approvals_for(conn: sqlite3.Connection, org_name: str) -> tuple[int, str] | None:
    """(approvals in the latest fiscal year with data for this employer, 'FY2025 (USCIS)') or None."""
    n = norm_employer(org_name)
    if not n:
        return None
    # Latest real year first ("unknown" only if nothing else); all files for that year added up.
    r = conn.execute("SELECT fiscal_year, SUM(approvals) FROM h1b_sponsors WHERE name_norm = ? "
                     "GROUP BY fiscal_year ORDER BY (fiscal_year GLOB '[0-9]*') DESC, fiscal_year DESC LIMIT 1",
                     (n,)).fetchone()
    if r is None:
        return None
    return int(r[1]), f"FY{r[0]} (USCIS)"
