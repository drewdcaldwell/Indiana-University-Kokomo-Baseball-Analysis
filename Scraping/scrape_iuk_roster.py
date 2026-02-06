#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Scrape a SIDEARM Sports college baseball roster into roster.csv

Usage:
  python scrape_roster.py --url https://iukcougars.com/sports/baseball/roster --team IU-Kokomo --out roster.csv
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

# parses "INF/OF 5'8\" 165 lbs L/R" -> position="INF/OF", bats="L", throws="R"
POS_HTWT_BT_RE = re.compile(
    r"""
    ^\s*
    (?P<pos>[A-Za-z/ \-]+?)                       # position(s)
    \s+\d+'\d+"                                   # height (best-effort)
    \s+\d+\s*lbs                                  # weight
    \s+(?P<bt>[LRS]\s*/\s*[LR])                   # B/T like L/R or S/R
    \s*$
    """,
    re.X
)
BT_ONLY_RE = re.compile(r"\b([LRS])\s*/\s*([LR])\b", re.I)

def parse_position_and_bt(block_text: str) -> tuple[str, str, str]:
    """
    Given card text like: 'INF/OF 5'8\" 165 lbs L/R'
    returns (position, bats, throws) or ("","","") if not matched.
    """
    text = " ".join(block_text.split())
    m = POS_HTWT_BT_RE.search(text)
    if m:
        pos = m.group("pos").strip()
        bt = m.group("bt").upper().replace(" ", "")
        bats, throws = bt.split("/")
        return pos, bats, throws
    # fallback: just B/T anywhere inside
    m2 = BT_ONLY_RE.search(text)
    if m2:
        bats = m2.group(1).upper()
        throws = m2.group(2).upper()
        return "", bats, throws
    return "", "", ""

def make_session() -> requests.Session:
    s = requests.Session()
    retries = Retry(
        total=4,
        backoff_factor=0.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=frozenset(["GET"])
    )
    s.mount("https://", HTTPAdapter(max_retries=retries))
    s.mount("http://", HTTPAdapter(max_retries=retries))
    s.headers.update(HEADERS)
    return s

def fetch_html(session: requests.Session, url: str) -> BeautifulSoup:
    r = session.get(url, timeout=30)
    r.raise_for_status()
    return BeautifulSoup(r.text, "lxml")

def clean_space(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()

def split_name(full: str) -> tuple[str, str]:
    full = clean_space(full)
    parts = full.split()
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return " ".join(parts[:-1]), parts[-1]

def name_from_bio(session: requests.Session, bio_url: str) -> tuple[str, str]:
    """
    Open player bio and pull name from the <h1> title (SIDEARM style).
    """
    try:
        soup = fetch_html(session, bio_url)
    except Exception:
        return "", ""
    # Most bios have: <h1 class="sidearm-roster-player-name">First Last</h1>
    h1 = soup.select_one("h1, .sidearm-roster-player-name")
    if h1:
        return split_name(h1.get_text(" ", strip=True))
    # final fallback: title tag
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    # often: "Asa Christie - 2026 - Baseball - Indiana University Kokomo"
    name = title.split("-")[0].strip() if "-" in title else title
    return split_name(name)

def scrape_sidearm_roster(roster_url: str, team_label: str = "Opponent") -> list[dict]:
    session = make_session()
    soup = fetch_html(session, roster_url)

    players: list[dict] = []

    # ---- Primary: card/grid layout (SIDEARM) ----
    cards = soup.select("ul.sidearm-roster-players > li, li.sidearm-roster-player")
    print(f"[info] Found {len(cards)} roster cards on listing page")
    for idx, li in enumerate(cards, start=1):
        # jersey number
        num_el = li.select_one(".sidearm-roster-player-jersey-number, .roster__jersey")
        num = clean_space(num_el.get_text()) if num_el else ""
        num = re.sub(r"[^\d]+", "", num)

        # name (use broad selectors)
        name_el = (
            li.select_one("a.sidearm-roster-player-name") or
            li.select_one(".sidearm-roster-player-name a") or
            li.select_one(".sidearm-roster-player-name") or
            li.select_one(".roster__name a, .roster__name")
        )
        full_name = clean_space(name_el.get_text() if name_el else "")
        first, last = split_name(full_name)

        # bio link (for fallbacks)
        name_a = None
        for cand in [ "a.sidearm-roster-player-name",
                      ".sidearm-roster-player-name a",
                      ".roster__name a",
                      "a[href*='/sports/baseball/roster/']" ]:
            name_a = li.select_one(cand)
            if name_a and name_a.has_attr("href"):
                break
        bio_url = urljoin(roster_url, name_a["href"]) if (name_a and name_a.has_attr("href")) else ""

        # position & B/T extracted from the block that looked like your CSV position column
        pos_block = li.select_one(".sidearm-roster-player-position, .roster__position, .text-muted, .roster__meta")
        pos_text = clean_space(pos_block.get_text()) if pos_block else ""
        position, bats, throws = parse_position_and_bt(pos_text)

        # If name missing, fetch from bio; if B/T missing, try bio too
        if (not first or not last) and bio_url:
            print(f"  - [{idx:02d}] #{num or '--'}: fetching name from bio …")
            time.sleep(0.3)
            bf, bl = name_from_bio(session, bio_url)
            first = first or bf
            last  = last  or bl

        if (not bats or not throws) and bio_url:
            print(f"  - [{idx:02d}] #{num or '--'} {first} {last}: fetching B/T from bio …")
            time.sleep(0.3)
            soup_bio = fetch_html(session, bio_url)
            # look for 'B/T' in definition lists or tables
            got_bt = ""
            for label in soup_bio.find_all(string=re.compile(r"\bB/T\b", re.I)):
                parent = label.parent
                if parent.name in {"th", "td"}:
                    td = parent.find_next("td")
                    if td:
                        got_bt = td.get_text(" ", strip=True)
                        break
                if parent.name == "dt":
                    dd = parent.find_next("dd")
                    if dd:
                        got_bt = dd.get_text(" ", strip=True)
                        break
            if not got_bt:
                got_bt = soup_bio.get_text(" ", strip=True)
            m = BT_ONLY_RE.search(got_bt)
            if m:
                bats = bats or m.group(1).upper()
                throws = throws or m.group(2).upper()

        players.append({
            "player_number": num,
            "first_name": first,
            "last_name": last,
            "bats": bats,
            "throws": throws,
            "position": position,
            "team": team_label,
        })

    # ---- Fallback: table layout (if no cards found at all) ----
    if not cards:
        print("[warn] No cards found; trying table layout …")
        table = None
        for t in soup.select("table"):
            header_text = " ".join(th.get_text(" ", strip=True) for th in t.select("thead th"))
            if re.search(r"\b(No\.?|Number)\b", header_text, re.I) or re.search(r"\bB/?T\b", header_text, re.I):
                table = t
                break
        if table:
            rows = table.select("tbody tr") or table.select("tr")
            for idx, tr in enumerate(rows, start=1):
                cells = [clean_space(td.get_text(" ", strip=True)) for td in tr.find_all(["td", "th"])]
                if len(cells) < 2:
                    continue
                num = re.sub(r"[^\d]+", "", cells[0])
                name = cells[1]
                first, last = split_name(name)
                position, bats, throws = "", "", ""

                # guess B/T from any cell text
                joined = " ".join(cells)
                _, bats, throws = parse_position_and_bt(joined)

                name_a = tr.find("a", href=True)
                bio_url = urljoin(roster_url, name_a["href"]) if name_a else ""

                if (not first or not last) and bio_url:
                    time.sleep(0.3)
                    bf, bl = name_from_bio(session, bio_url)
                    first = first or bf
                    last  = last  or bl

                if (not bats or not throws) and bio_url:
                    time.sleep(0.3)
                    bf, bt = "", ""
                    soup_bio = fetch_html(session, bio_url)
                    m = BT_ONLY_RE.search(soup_bio.get_text(" ", strip=True))
                    if m:
                        bats = bats or m.group(1).upper()
                        throws = throws or m.group(2).upper()

                players.append({
                    "player_number": num,
                    "first_name": first,
                    "last_name": last,
                    "bats": bats,
                    "throws": throws,
                    "position": position,
                    "team": team_label,
                })

    print(f"[info] Parsed {len(players)} players total")
    return players

def write_roster_csv(rows: list[dict], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["player_number", "first_name", "last_name", "bats", "throws", "position", "team"]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({
                "player_number": (r.get("player_number") or "").strip(),
                "first_name": (r.get("first_name") or "").strip(),
                "last_name": (r.get("last_name") or "").strip(),
                "bats": (r.get("bats") or "").strip().upper(),
                "throws": (r.get("throws") or "").strip().upper(),
                "position": (r.get("position") or "").strip(),
                "team": (r.get("team") or "").strip(),
            })

def main():
    ap = argparse.ArgumentParser(description="Scrape a SIDEARM Sports roster into roster.csv")
    ap.add_argument("--url", required=True, help="Roster URL, e.g., https://iukcougars.com/sports/baseball/roster")
    ap.add_argument("--team", default="Opponent", help="Team label (Home/Opponent)")
    ap.add_argument("--out", default="roster.csv", help="Output CSV path")
    args = ap.parse_args()

    print(f"[info] Fetching roster from: {args.url}")
    players = scrape_sidearm_roster(args.url, team_label=args.team)
    write_roster_csv(players, Path(args.out))
    print(f"[ok] Wrote: {args.out}")

if __name__ == "__main__":
    main()
