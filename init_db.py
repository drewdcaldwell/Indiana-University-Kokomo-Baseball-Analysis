# init_db.py

# # ############################################# # #
# Creating the Database Schema
# # ############################################# # #

import sqlite3
from pathlib import Path

DB_PATH = Path("baseball.db")

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS players (
  player_id      INTEGER PRIMARY KEY AUTOINCREMENT,
  team           TEXT NOT NULL,         -- e.g., 'Home', 'Opponent', 'Tennessee_Wesleyan'
  number         TEXT NOT NULL,         -- jersey number as string
  first_name     TEXT,
  last_name      TEXT,
  bats           TEXT,                  -- L/R/S
  throws         TEXT,                  -- L/R
  position       TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_players_team_number
ON players(team, number);

CREATE TABLE IF NOT EXISTS games (
  game_id        INTEGER PRIMARY KEY AUTOINCREMENT,
  game_date      TEXT NOT NULL,         -- ISO yyyy-mm-dd
  opponent       TEXT NOT NULL,
  venue          TEXT NOT NULL          -- Home/Away/Neutral
);

CREATE TABLE IF NOT EXISTS plate_appearances (
  pa_id          TEXT PRIMARY KEY,      -- UUID
  game_id        INTEGER NOT NULL REFERENCES games(game_id) ON DELETE CASCADE,
  inning_num     INTEGER NOT NULL,      -- 1.., extras = 10+
  half           TEXT NOT NULL,         -- 'Top' or 'Bot'
  batter_team    TEXT NOT NULL,
  batter_id      INTEGER REFERENCES players(player_id),
  pitcher_team   TEXT NOT NULL,
  pitcher_id     INTEGER REFERENCES players(player_id),

  start_balls    INTEGER DEFAULT 0,
  start_strikes  INTEGER DEFAULT 0,
  end_balls      INTEGER DEFAULT 0,
  end_strikes    INTEGER DEFAULT 0,

  start_on_first INTEGER DEFAULT 0,     -- 0/1
  start_on_second INTEGER DEFAULT 0,
  start_on_third INTEGER DEFAULT 0,
  start_outs     INTEGER DEFAULT 0,

  result         TEXT NOT NULL,         -- e.g., 'Single','K Swinging','Walk','In Progress', etc.
  rbi            INTEGER DEFAULT 0,
  batter_scored  INTEGER DEFAULT 0,     -- 0/1
  notes          TEXT,

  created_at     TEXT NOT NULL,         -- ISO datetime
  updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pitches (
  pitch_id       INTEGER PRIMARY KEY AUTOINCREMENT,
  pa_id          TEXT NOT NULL REFERENCES plate_appearances(pa_id) ON DELETE CASCADE,
  pitch_number   INTEGER NOT NULL,      -- 1..N within the PA
  pitch_type     TEXT,                  -- FB/SL/CH/CU/CT/SI/SF/KN/Other
  pitch_velocity INTEGER,               -- mph
  pitch_zone     TEXT,                  -- '1'..'9' or 'O'
  pitch_result   TEXT NOT NULL,         -- Ball/Called Strike/Swinging Strike/Foul/In Play
  is_strike      INTEGER DEFAULT 0,     -- convenience flags
  is_ball        INTEGER DEFAULT 0,
  is_in_play     INTEGER DEFAULT 0,
  created_at     TEXT NOT NULL
);

-- Optional: audit for runner movement (future enhancement)
-- CREATE TABLE runner_advances (...)
"""

def main():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.executescript(SCHEMA)
    print(f"[ok] Database initialized at {DB_PATH.resolve()}")

if __name__ == "__main__":
    main()