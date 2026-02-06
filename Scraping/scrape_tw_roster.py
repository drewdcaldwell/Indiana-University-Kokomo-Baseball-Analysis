
#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Scrape Tennessee Wesleyan University (PrestoSports) baseball roster into roster.csv

Usage:
  python scrape_tw_roster.py --url https://www.twbulldogs.com/sports/bsb/2024-25/roster --team Tennessee_Wesleyan --out twu_roster.csv
"""

from __future__ import annotations
import csv
import re
import time
import argparse
from pathlib import Path
from urllib.parse import urljoin

import requests
from requests.adapters import HTTPAdapter, Retry
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0 Safari/537.36"
    )
}

# Row text often looks like:
# "No.: 1 Devin Dixon  Pos.: INF  B/T: R/R  Cl.: Gr  Ht.: 6'0  Wt.: 170  Hometown/High School: Phoenix, Ariz. / New Mexico State University"
ROW_RE = re.compile(
    r"""
    No\.\s*:\s*(?P<num>\d+)\s+
    (?P<name>.+?)\s+
    Pos\.\s*:\s*(?P<pos>[A-Za-z/]+)\s+
    B/T\s*:\s*(?P<bt>[LRS]\s*/\s*[LR])
    """,
    re.X
)
BT_ONLY_RE = re.compile(r"\b([LRS])\s*/\s*([LR])\b", re.I)

SUFFIXES = {"Jr.", "Sr.", "II", "III", "IV", "V", "JR.", "SR."}

def make_session() -> requests.Session:
    s = requests.Session()
    retries = Retry(
        total=4,
        backoff_factor=0.4,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=frozenset(["GET"]),
    )
    s.mount("https://", HTTPAdapter(max_retries=retries))
    s.mount("http://", HTTPAdapter(max_retries=retries))
    s.headers.update(HEADERS)
    return s

def clean_space(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()

def split_first_last(full: str) -> tuple[str, str]:
    full = clean_space(full)
    if not full:
        return "", ""
    parts = full.split()
    if len(parts) == 1:
        return parts[0], ""
    # attach trailing suffix to last name if present (e.g., "John Smith Jr.")
    if parts[-1] in SUFFIXES and len(parts) >= 3:
        return " ".join(parts[:-2]), " ".join(parts[-2:])
    return " ".join(parts[:-1]), parts[-1]

def parse_bt(text: str) -> tuple[str, str]:
    m = BT_ONLY_RE.search(text)
    if m:
        b, t = m.group(1).upper(), m.group(2).upper()
        if b not in {"L","R","S"}: b = ""
        if t not in {"L","R"}: t = ""
        return b, t
    return "", ""

def fetch_html(session: requests.Session, url: str) -> BeautifulSoup:
    r = session.get(url, timeout=30)
    r.raise_for_status()
    return BeautifulSoup(r.text, "lxml")

def name_from_bio(session: requests.Session, bio_url: str) -> tuple[str, str]:
    try:
        soup = fetch_html(session, bio_url)
    except Exception:
        return "", ""
    # Most bios will have a clear header with the player name
    h1 = soup.select_one("h1")
    if h1:
        return split_first_last(h1.get_text(" ", strip=True))
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    if "-" in title:
        title = title.split("-")[0].strip()
    return split_first_last(title)

def scrape_tw_roster(roster_url: str, team_label: str = "Opponent") -> list[dict]:
    session = make_session()
    soup = fetch_html(session, roster_url)

    players: list[dict] = []

    # Grab the FIRST significant table (PrestoSports uses one main roster table)
    table = None
    for t in soup.select("table"):
        # If the table has a "Name" header, that's likely the roster table
        headers = " ".join(th.get_text(" ", strip=True) for th in t.select("thead th"))
        if re.search(r"\bName\b", headers, re.I):
            table = t
            break

    if not table:
        # Fallback: treat the entire page as a collection of rows
        rows = soup.select("tr, .roster, .roster__row")
    else:
        rows = table.select("tbody tr") or table.select("tr")

    for tr in rows:
        # Build a "joined" text line for regex parsing
        txt = clean_space(tr.get_text(" ", strip=True))
        if not txt:
            continue

        m = ROW_RE.search(txt)
        if not m:
            # Some pages split labels into separate <td>s; try to reconstruct from cells
            cells = [clean_space(td.get_text(" ", strip=True)) for td in tr.find_all(["td", "th"])]
            if not cells:
                continue
            txt2 = "  ".join(cells)
            m = ROW_RE.search(txt2)

        if not m:
            # Could be a header or decorative row; skip
            continue

        num = m.group("num")
        fullname = clean_space(m.group("name"))
        pos = clean_space(m.group("pos"))
        bt = clean_space(m.group("bt"))
        bats, throws = parse_bt(bt)

        # Try to grab the bio link (often anchored in the Name cell)
        a = tr.find("a", href=True)
        bio_url = urljoin(roster_url, a["href"]) if a else ""

        # Names on this site sometimes include extra spacing; split
        first, last = split_first_last(fullname)

        # If either name part is missing, fetch from bio
        if (not first or not last) and bio_url:
            time.sleep(0.25)
            bf, bl = name_from_bio(session, bio_url)
            first = first or bf
            last  = last  or bl

        players.append({
            "player_number": num,
            "first_name": first,
            "last_name": last,
            "bats": bats,
            "throws": throws,
            "position": pos,
            "team": team_label,
        })

    return players

def write_roster_csv(rows: list[dict], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["player_number","first_name","last_name","bats","throws","position","team"]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow({
                "player_number": (r.get("player_number") or "").strip(),
                "first_name": (r.get("first_name") or "").strip(),
                "last_name": (r.get("last_name") or "").strip(),
                "bats": (r.get("bats") or "").strip().upper(),
                "throws": (r.get("throws") or "").strip().upper(),
                "position": (r.get("position") or "").strip(),
                "team": (r.get("team") or "").strip(),
            })

def main():
    ap = argparse.ArgumentParser(description="Scrape TWU roster (PrestoSports) into roster.csv")
    ap.add_argument("--url", required=True, help="e.g., https://www.twbulldogs.com/sports/bsb/2024-25/roster")
    ap.add_argument("--team", default="Tennessee_Wesleyan", help="Team label to store")
    ap.add_argument("--out", default="twu_roster.csv", help="Output CSV path")
    args = ap.parse_args()

    print(f"[info] Fetching: {args.url}")
    players = scrape_tw_roster(args.url, team_label=args.team)
    print(f"[info] Parsed {len(players)} players")
    write_roster_csv(players, Path(args.out))
    print(f"[ok] Wrote: {args.out}")

if __name__ == "__main__":
    main()
