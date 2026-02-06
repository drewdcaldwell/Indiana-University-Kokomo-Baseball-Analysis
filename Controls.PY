# controls.py
import streamlit as st
import pandas as pd
import sqlite3
from pathlib import Path
from datetime import datetime, date
import uuid

# --------------------- App config ---------------------
DB_PATH = Path("baseball.db")
ROSTER_CSV = Path("roster.csv")
st.set_page_config(page_title="Cougar Tracker Pro", layout="wide")

# --------------------- DB helpers ---------------------
def get_conn():
    if not DB_PATH.exists():
        st.error("Database not found. Expected: baseball.db")
        st.stop()
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def q(conn, sql, params=()):
    cur = conn.execute(sql, params)
    return [dict(r) for r in cur.fetchall()]

def exec1(conn, sql, params=()):
    conn.execute(sql, params)
    conn.commit()

def has_column(conn, table: str, col: str) -> bool:
    try:
        cols = q(conn, f"PRAGMA table_info({table})")
        return any(c["name"].lower() == col.lower() for c in cols)
    except Exception:
        return False

# --------------------- Data helpers ---------------------
def upsert_player(conn, team, number, first_name="", last_name="", bats="", throws="", position=""):
    exec1(conn, """
        INSERT INTO players(team, number, first_name, last_name, bats, throws, position)
        VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(team, number) DO UPDATE SET
          first_name=excluded.first_name,
          last_name=excluded.last_name,
          bats=CASE WHEN excluded.bats<>'' THEN excluded.bats ELSE players.bats END,
          throws=CASE WHEN excluded.throws<>'' THEN excluded.throws ELSE players.throws END,
          position=CASE WHEN excluded.position<>'' THEN excluded.position ELSE players.position END
    """, (team.strip(), str(number).strip(), first_name.strip(), last_name.strip(),
          bats.strip().upper(), throws.strip().upper(), position.strip()))
    

# --- DB migration for stolen_bases (safe to run once on startup) ---
def ensure_stolen_bases_table(conn):
    """
    Creates 'stolen_bases' if it does not exist.
    Keeps it minimal but rich enough for later expansions.
    """
    exec1(conn, """
        CREATE TABLE IF NOT EXISTS stolen_bases (
            sb_id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_id INTEGER NOT NULL,
            pa_id TEXT,                         -- nullable: allow logging between pitches if desired
            inning_num INTEGER NOT NULL,
            half TEXT NOT NULL,                 -- 'Top' or 'Bot'
            runner_team TEXT NOT NULL,
            runner_id INTEGER NOT NULL,         -- FK players.player_id (runner)
            base_attempted TEXT NOT NULL,       -- '2B' | '3B' | 'Home'
            result TEXT NOT NULL,               -- 'Safe' | 'Out'
            pitcher_id INTEGER,                 -- nullable
            catcher_id INTEGER,                 -- nullable
            outs_before INTEGER,                -- nullable (for auditing/analytics)
            outs_after INTEGER,                 -- nullable
            notes TEXT,
            created_at TEXT NOT NULL
        );
    """)


def import_roster_csv(conn, path: Path, default_team="Home"):
    if not path.exists():
        st.warning("roster.csv not found; skip import.")
        return
    df = pd.read_csv(path, dtype={"player_number": str})
    cols = {c.lower(): c for c in df.columns}
    for _, r in df.iterrows():
        num = str(r[cols.get("player_number", "player_number")]).strip()
        first = str(r.get(cols.get("first_name", "first_name"), "")).strip()
        last  = str(r.get(cols.get("last_name", "last_name"), "")).strip()
        bats  = str(r.get(cols.get("bats", "bats"), "")).strip()
        throws= str(r.get(cols.get("throws", "throws"), "")).strip()
        pos   = str(r.get(cols.get("position", "position"), "")).strip()
        team  = str(r.get(cols.get("team", "team"), default_team)).strip()
        if num:
            upsert_player(conn, team, num, first, last, bats, throws, pos)

def find_player(conn, team, number):
    if not number:
        return None
    rows = q(conn, "SELECT * FROM players WHERE team=? AND number=?", (team, str(number).strip()))
    return rows[0] if rows else None

def list_teams(conn):
    rows = q(conn, "SELECT DISTINCT team FROM players ORDER BY team")
    return [r["team"] for r in rows] or ["Home", "Opponent"]

def ensure_game(conn, game_date: date, opponent: str, venue: str):
    rows = q(conn, "SELECT * FROM games WHERE game_date=? AND opponent=? AND venue=?",
             (str(game_date), opponent, venue))
    if rows:
        return rows[0]["game_id"]
    exec1(conn, "INSERT INTO games(game_date, opponent, venue) VALUES(?,?,?)",
          (str(game_date), opponent, venue))
    gid = q(conn, "SELECT last_insert_rowid() AS id")[0]["id"]
    return gid

def list_games(conn):
    return q(conn, "SELECT * FROM games ORDER BY game_id DESC")

# --------------------- State helpers ---------------------


def init_state():
    ss = st.session_state
    # PA core
    ss.setdefault("pa_id", None)
    ss.setdefault("pitch_seq", 1)   # internal next number
    ss.setdefault("pitch_no", 1)    # bound to number_input
    ss.setdefault("balls", 0)
    ss.setdefault("strikes", 0)
    # Basepaths
    ss.setdefault("on1", False)
    ss.setdefault("on2", False)
    ss.setdefault("on3", False)
    # Top bar fields (widget keys will manage values after first render)
    ss.setdefault("inning_num", 1)
    ss.setdefault("half", "Top")
    ss.setdefault("outs", 0)
    # Teams
    ss.setdefault("batter_team", "Home")
    ss.setdefault("pitcher_team", "Opponent")
    
    st.session_state.setdefault("pitch_seq", 1)         # internal next pitch number
    st.session_state.setdefault("pitch_no_input", 1)    # value shown in the widget


def reset_pa(keep_bases=True):
    ss = st.session_state
    ss["pa_id"] = None
    ss["pitch_seq"] = 1
    ss["pitch_no"] = 1
    ss["balls"] = 0
    ss["strikes"] = 0
    if not keep_bases:
        ss["on1"] = ss["on2"] = ss["on3"] = False

def safe_rerun():
    try:
        st.rerun()
    except Exception:
        st.experimental_rerun()

def apply_pending_widget_updates():
    """
    Apply any deferred widget state changes before widgets are built.
    """
    # Only set widget keys here (BEFORE creating widgets), then remove the flags.
    pend_pitch_no = st.session_state.pop("_pending_pitch_no", None)
    if pend_pitch_no is not None:
        st.session_state["pitch_no_input"] = int(pend_pitch_no)


def log_stolen_base(
    conn,
    game_id: int,
    pa_id: str | None,
    inning_num: int,
    half: str,
    runner_team: str,
    runner_id: int,
    base_attempted: str,
    result: str,              # 'Safe' or 'Out'
    pitcher_id: int | None = None,
    catcher_id: int | None = None,
    outs_before: int | None = None,
    outs_after: int | None = None,
    notes: str | None = None
):
    now = datetime.now().isoformat(timespec="seconds")
    exec1(conn, """
        INSERT INTO stolen_bases(
            game_id, pa_id, inning_num, half,
            runner_team, runner_id, base_attempted, result,
            pitcher_id, catcher_id,
            outs_before, outs_after, notes, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        game_id, pa_id, int(inning_num), half,
        runner_team, runner_id, base_attempted, result,
        pitcher_id, catcher_id,
        outs_before, outs_after, (notes.strip() if notes else None), now
    ))


def safe_rerun():
    try:
        st.rerun()
    except Exception:
        st.experimental_rerun()  # for older Streamlit versions

# --------------------- Baseball logic ---------------------
def is_strike_from_pitch_result(res: str) -> bool:
    return res in ("Called Strike", "Swinging Strike")

def is_ball_from_pitch_result(res: str) -> bool:
    return res == "Ball"

def is_in_play(res: str) -> bool:
    return res == "In Play"

def update_count(balls: int, strikes: int, pitch_result: str):
    if pitch_result == "Foul":
        return (balls, min(2, strikes + 1))
    if pitch_result in ("Called Strike", "Swinging Strike"):
        return (balls, strikes + 1)
    if pitch_result == "Ball":
        return (balls + 1, strikes)
    return (balls, strikes)

def suggested_rbi(result, on1, on2, on3, batter_scored):
    r = (result or "").lower()
    runners = int(bool(on1)) + int(bool(on2)) + int(bool(on3))
    if r in ("home run", "homerun", "hr"):
        return 1 + runners
    if r in ("sac fly",):
        return 1
    if r in ("walk", "hbp") and runners == 3:
        return 1
    if r in ("error",):
        return 0
    if r in ("double", "triple", "single") and batter_scored:
        return 1
    return 0

# --------------------- UI ---------------------
st.title("⚾ Cougar Tracker Pro")
conn = get_conn()
ensure_stolen_bases_table(conn)
init_state()

# ---------- Sidebar: Game & Rosters ----------
with st.sidebar:
    st.header("Game")
    games = list_games(conn)
    game_labels = [f"#{g['game_id']}  {g['game_date']}  vs {g['opponent']} ({g['venue']})" for g in games]
    existing_select = st.selectbox("Select existing game", options=["—"] + game_labels, index=0)
    st.markdown("**OR create new game**")
    new_date = st.date_input("Game Date", datetime.now().date())
    new_opp  = st.text_input("Opponent", value="Opponent")
    new_venue= st.selectbox("Venue", ["Home", "Away", "Neutral"], index=0)

    if st.button("Create / Use Game"):
        game_id = ensure_game(conn, new_date, new_opp.strip(), new_venue)
        st.session_state["active_game_id"] = game_id
        st.success(f"Active game set to #{game_id}")
    elif existing_select != "—":
        sel = int(existing_select.split()[0].replace("#", ""))
        st.session_state["active_game_id"] = sel
        st.success(f"Active game set to #{sel}")

    active_game_id = st.session_state.get("active_game_id")
    if not active_game_id and games:
        st.info("Tip: select or create a game to start logging.")

    st.markdown("---")
    st.subheader("Rosters")
    if st.button("Import roster.csv into DB"):
        import_roster_csv(conn, ROSTER_CSV, default_team="Home")
        st.success("roster.csv imported.")

    all_teams = list_teams(conn)

# ---------- Compact top controls (no scrolling needed) ----------
topA, topB, topC = st.columns([1.1, 1.3, 0.8])

with topA:
    st.markdown("#### Inning / Half / Outs")
    cA, cB, cC = st.columns(3)
    with cA:
        inning_num = st.number_input("Inning", min_value=1, value=st.session_state.get("inning_num", 1), key="inning_num")
    with cB:
        half = st.selectbox("Half", ["Top", "Bot"],
                            index=(0 if st.session_state.get("half", "Top") == "Top" else 1),
                            key="half")
    with cC:
        outs = st.number_input("Outs", min_value=0, max_value=2,
                               value=st.session_state.get("outs", 0),
                               key="outs")

with topB:
    st.markdown("#### Batter / Pitcher")
    c1, c2 = st.columns(2)
    with c1:
        batter_team = st.selectbox(
            "Batter Team",
            options=all_teams or ["Home", "Opponent"],
            index=(all_teams.index(st.session_state.get("batter_team", "Home"))
                   if all_teams and st.session_state.get("batter_team", "Home") in all_teams else 0),
            key="batter_team"
        )
        batter_num = st.text_input("Batter #", key="batter_num")
        batter = find_player(conn, batter_team, batter_num)
        if batter:
            st.success(f"#{batter['number']} {batter.get('first_name','')} {batter.get('last_name','')}")
            st.caption(f"Bats {batter.get('bats','?')}")
        else:
            if not batter_num:
                st.info("Enter a Jersey #")
            else:
                st.warning("Batter not found.")
    with c2:
        pitch_team_default_idx = (
            all_teams.index(st.session_state.get("pitcher_team", "Opponent"))
            if all_teams and st.session_state.get("pitcher_team", "Opponent") in all_teams
            else (min(1, len(all_teams)-1) if all_teams else 1)
        )
        pitcher_team = st.selectbox(
            "Pitcher Team",
            options=all_teams or ["Home", "Opponent"],
            index=pitch_team_default_idx,
            key="pitcher_team"
        )
        pitcher_num = st.text_input("Pitcher #", key="pitcher_num")
        pitcher = find_player(conn, pitcher_team, pitcher_num)
        if pitcher:
            st.success(f"#{pitcher['number']} {pitcher.get('first_name','')} {pitcher.get('last_name','')}")
            st.caption(f"Throws {pitcher.get('throws','?')}")

with topC:
    st.markdown("#### PA Status")
    st.metric("Balls", st.session_state.balls)
    st.metric("Strikes", st.session_state.strikes)
    if st.session_state.pa_id:
        st.caption(f"Active PA: {st.session_state.pa_id[:8]}…")
    else:
        st.caption("No active PA")

# ---------- Basepaths (diamond toggles) ----------
st.markdown("### Basepaths")
row1 = st.columns([1, 1, 1])
with row1[1]:
    on2 = st.toggle("2B", value=st.session_state.get("on2", False), key="on2")
row2 = st.columns([1, 1, 1])
with row2[0]:
    on3 = st.toggle("3B", value=st.session_state.get("on3", False), key="on3")
with row2[1]:
    if pitcher:
        on5 = st.markdown( '#' +pitcher_num +' ' +pitcher['first_name'] +' ' + pitcher['last_name'])
with row2[2]:
    on1 = st.toggle("1B", value=st.session_state.get("on1", False), key="on1")
row3 = st.columns([1,1,1])
with row3[1]:
    if batter:
        on4 = st.markdown('#' +batter_num + ' ' + batter['first_name'] + ' '  +batter['last_name'])

st.caption("Toggle bases to mark runners on. (Diamond: 3B ⬅︎, 2B ⬆︎, 1B ➡︎)")





# ===== Pitch-by-Pitch (robust: deferred sync) =====
st.markdown("### Pitch-by-Pitch")
disabled = st.session_state.pa_id is None

# APPLY pending changes to widget values BEFORE creating the widgets:
apply_pending_widget_updates()

pc1, pc2, pc3 = st.columns([1, 1.2, 2])
with pc1:
    pitch_no = st.number_input(
        "Pitch #",
        min_value=1,
        value=st.session_state.get("pitch_no_input", 1),
        key="pitch_no_input",        # widget key; do NOT assign to it elsewhere this run
        disabled=disabled
    )
with pc2:
    pitch_res = st.selectbox(
        "Pitch Result",
        ["Ball", "Called Strike", "Swinging Strike", "Foul", "In Play"],
        index=0, key="pitch_res", disabled=disabled
    )
with pc3:
    pitch_notes = st.text_input("Pitch notes", key="pitch_notes", disabled=disabled)

btn_row = st.columns([1, 4])
with btn_row[0]:
    if st.button("➕ Add Pitch", disabled=disabled):
        if not st.session_state.get("active_game_id"):
            st.error("Select or create a game first.")
        else:
            current_no = int(st.session_state.get("pitch_no_input", 1))

            # flags and count
            is_ball = 1 if is_ball_from_pitch_result(pitch_res) else 0
            is_strk = 1 if is_strike_from_pitch_result(pitch_res) else 0
            in_play = 1 if is_in_play(pitch_res) else 0

            b, s = update_count(st.session_state.balls, st.session_state.strikes, pitch_res)
            st.session_state.balls, st.session_state.strikes = b, s

            # insert (use your existing defaults for removed fields)
            now = datetime.now().isoformat(timespec="seconds")
            exec1(get_conn(), """
                INSERT INTO pitches(
                    pa_id, pitch_number, pitch_type, pitch_velocity, pitch_zone, pitch_result,
                    is_strike, is_ball, is_in_play, created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?)
            """, (
                st.session_state.pa_id,
                current_no,
                "NA", 0, "NA",
                pitch_res, is_strk, is_ball, in_play, now
            ))

            # Advance numbers for NEXT run without touching the widget key now
            next_no = current_no + 1
            st.session_state.pitch_seq = next_no
            st.session_state["_pending_pitch_no"] = next_no  # will be applied before widgets next run

            safe_rerun()

# ===== PA lifecycle =====
lc1, lc2, lc3 = st.columns([1, 1, 2])
with lc1:
    if st.button("🆕 Start New PA", type="primary"):
        if not st.session_state.get("active_game_id"):
            st.error("Select or create a game in the sidebar first.")
        elif not batter or not pitcher:
            st.error("Enter known Batter and Pitcher numbers.")
        else:
            st.session_state.pa_id = str(uuid.uuid4())
            st.session_state.pitch_seq = 1
            st.session_state["_pending_pitch_no"] = 1   # defer setting the widget value
            st.session_state.balls = 0
            st.session_state.strikes = 0
            safe_rerun()

with lc2:
    if st.button("🧹 Clear Active PA"):
        reset_pa(keep_bases=True)
        st.session_state["_pending_pitch_no"] = 1       # defer setting the widget value
        safe_rerun()


# ---------- Finalize Plate Appearance ----------
st.markdown("### Finalize Plate Appearance")
result = st.selectbox(
    "PA Result",
    ["In Progress", "Single", "Double", "Triple", "Home Run",
     "Walk", "HBP", "K Looking", "K Swinging",
     "Flyout", "Groundout", "Lineout", "Popout", "FC", "Error",
     "Sac Fly", "Sac Bunt", "Interference", "Catchers Interference", "Other"],
    index=0, key="pa_result"
)
pa_notes = st.text_input("PA notes", key="pa_notes")
batter_scored = st.checkbox("Batter scored (e.g., HR)", key="batter_scored")

rbi_suggest = suggested_rbi(
    result,
    st.session_state.get("on1", False),
    st.session_state.get("on2", False),
    st.session_state.get("on3", False),
    batter_scored
)
rbi = st.number_input("RBI (override as needed)", min_value=0, max_value=4, value=rbi_suggest, key="rbi")

if st.button("💾 Save Event (Finalize PA)", type="primary"):
    if not st.session_state.pa_id:
        st.error("Start a PA first.")
    elif not st.session_state.get("active_game_id"):
        st.error("Select or create a game first.")
    else:
        batter = find_player(conn, st.session_state.get("batter_team", "Home"), st.session_state.get("batter_num", ""))
        pitcher = find_player(conn, st.session_state.get("pitcher_team", "Opponent"), st.session_state.get("pitcher_num", ""))
        if not batter or not pitcher:
            st.error("Enter known Batter and Pitcher numbers.")
        else:
            now = datetime.now().isoformat(timespec="seconds")
            exec1(conn, """
                INSERT OR REPLACE INTO plate_appearances(
                    pa_id, game_id, inning_num, half,
                    batter_team, batter_id, pitcher_team, pitcher_id,
                    start_balls, start_strikes, end_balls, end_strikes,
                    start_on_first, start_on_second, start_on_third, start_outs,
                    result, rbi, batter_scored, notes, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                st.session_state.pa_id, st.session_state["active_game_id"],
                int(st.session_state.get("inning_num", 1)), st.session_state.get("half", "Top"),
                st.session_state.get("batter_team", "Home"), batter["player_id"],
                st.session_state.get("pitcher_team", "Opponent"), pitcher["player_id"],
                0, 0, st.session_state.balls, st.session_state.strikes,
                int(bool(st.session_state.get("on1", False))),
                int(bool(st.session_state.get("on2", False))),
                int(bool(st.session_state.get("on3", False))),
                int(st.session_state.get("outs", 0)),
                result, int(rbi), int(bool(batter_scored)), pa_notes.strip(),
                now, now
            ))
            reset_pa(keep_bases=True)
            safe_rerun()



# =================== STOLEN BASE UI ===================
with st.expander("➕ Stolen Base (click to expand)", expanded=False):
    st.markdown("### Stolen Base")

    # Guard: we need an active game and (preferably) a PA context
    active_game_id = st.session_state.get("active_game_id")
    if not active_game_id:
        st.info("Select or create a game to log a stolen base.")
    else:
        # Team auto-fills from the Batter Team (current offense)
        runner_team = st.session_state.get("batter_team", "Home")
        st.caption(f"Runner Team (auto): **{runner_team}**")

        # Runner jersey number from the batter's team
        sb_col1, sb_col2, sb_col3 = st.columns([1.0, 1.0, 1.2])
        with sb_col1:
            runner_no = st.text_input("Runner # (jersey)", key="sb_runner_no")
        with sb_col2:
            base_attempted = st.selectbox("Attempted Base", ["2B", "3B", "Home"], index=0, key="sb_base_attempted")
        with sb_col3:
            sb_result = st.selectbox("Result", ["Safe", "Out"], index=0, key="sb_result")

        # Optional: catcher / pitcher numbers (can be auto-inferred from your existing fields)
        # If you already selected pitcher earlier, we can prefill it.
        opt_col1, opt_col2 = st.columns(2)
        with opt_col1:
            catcher_no = st.text_input("Catcher # (optional)", key="sb_catcher_no")
        with opt_col2:
            pitcher_no_prefill = st.session_state.get("pitcher_num", "") or ""
            pitcher_no = st.text_input("Pitcher # (optional)", value=pitcher_no_prefill, key="sb_pitcher_no")

        # Keep some context (outs, notes) — outs are optional; we won't auto-change them here
        ctx_col1, ctx_col2 = st.columns([1.0, 2.0])
        with ctx_col1:
            outs_before = st.number_input("Outs before (optional)", min_value=0, max_value=2, value=st.session_state.get("outs", 0), key="sb_outs_before")
            outs_after = st.number_input("Outs after (optional)", min_value=0, max_value=2, value=st.session_state.get("outs", 0), key="sb_outs_after")
        with ctx_col2:
            sb_notes = st.text_input("Notes (optional)", key="sb_notes")

        # Resolve runner/pitcher/catcher IDs using your existing helper
        runner = find_player(conn, runner_team, runner_no) if runner_no else None

        # Pitcher/Catcher can be on the **defensive** team.
        # If your roster table has both teams, we try: first defensive team != runner_team.
        all_teams_local = list_teams(conn)
        defensive_team_guess = next((t for t in all_teams_local if t != runner_team), runner_team)

        catcher = find_player(conn, defensive_team_guess, catcher_no) if catcher_no else None
        # Prefer the already selected pitcher team+number from your page if present
        pitcher_team_for_lookup = st.session_state.get("pitcher_team", defensive_team_guess)
        pitcher = find_player(conn, pitcher_team_for_lookup, pitcher_no) if pitcher_no else None

        # Display who we matched (safe: guard None)
        info_row = st.columns(3)
        with info_row[0]:
            if runner:
                st.success(f"Runner: #{runner.get('number','?')} {runner.get('first_name','')} {runner.get('last_name','')}")
            elif runner_no:
                st.warning("Runner not found.")
            else:
                st.info("Enter runner #")
        with info_row[1]:
            if catcher_no:
                if catcher:
                    st.caption(f"Catcher: #{catcher.get('number','?')} {catcher.get('first_name','')} {catcher.get('last_name','')}")
                else:
                    st.caption("Catcher not found (optional field).")
        with info_row[2]:
            if pitcher_no:
                if pitcher:
                    st.caption(f"Pitcher: #{pitcher.get('number','?')} {pitcher.get('first_name','')} {pitcher.get('last_name','')}")
                else:
                    st.caption("Pitcher not found (optional field).")

        # Save button
        save_col, _ = st.columns([1, 3])
        with save_col:
            if st.button("💾 Log Stolen Base"):
                if not runner:
                    st.error("Runner # not found on batter's team.")
                else:
                    # Pull current context safely
                    pa_id = st.session_state.get("pa_id")   # may be None if you log between PAs
                    inning_num = int(st.session_state.get("inning_num", 1))
                    half = st.session_state.get("half", "Top")

                    log_stolen_base(
                        conn=conn,
                        game_id=int(active_game_id),
                        pa_id=pa_id,
                        inning_num=inning_num,
                        half=half,
                        runner_team=runner_team,
                        runner_id=int(runner["player_id"]),
                        base_attempted=base_attempted,
                        result=sb_result,
                        pitcher_id=(int(pitcher["player_id"]) if pitcher else None),
                        catcher_id=(int(catcher["player_id"]) if catcher else None),
                        outs_before=int(outs_before) if outs_before is not None else None,
                        outs_after=int(outs_after) if outs_after is not None else None,
                        notes=sb_notes
                    )
                    st.success(f"Stolen base logged: Runner #{runner.get('number','?')} → {base_attempted} ({sb_result})")


# ---------- Live views + Exports (below the fold) ----------
st.divider()
tab1, tab2, tab3, tab4 = st.tabs(["Recent Plate Appearances", "Recent Pitches", "Recent Stolen Bases", "Export"])

with tab1:
    st.subheader("Recent Plate Appearances")
    rows = q(conn, """
        SELECT g.game_date, g.opponent, p.inning_num, p.half,
               b.number AS batter_no, b.first_name AS bf, b.last_name AS bl,
               p.result, p.rbi, p.end_balls, p.end_strikes,
               t.number AS pitcher_no, t.first_name AS pf, t.last_name AS pl,
               p.created_at
        FROM plate_appearances p
        JOIN games g ON p.game_id=g.game_id
        LEFT JOIN players b ON p.batter_id=b.player_id
        LEFT JOIN players t ON p.pitcher_id=t.player_id
        ORDER BY p.rowid DESC LIMIT 25
    """)
    if rows:
        st.dataframe(pd.DataFrame(rows))
    else:
        st.info("No PAs yet.")

with tab2:
    st.subheader("Recent Pitches")
    if has_column(conn, "pitches", "pitch_notes"):
        rows = q(conn, """
            SELECT pa_id, pitch_number, pitch_result, pitch_notes, created_at
            FROM pitches
            ORDER BY pitch_id DESC LIMIT 25
        """)
    else:
        rows = q(conn, """
            SELECT pa_id, pitch_number, pitch_result, created_at
            FROM pitches
            ORDER BY pitch_id DESC LIMIT 25
        """)
    if rows:
        st.dataframe(pd.DataFrame(rows))
    else:
        st.info("No pitches yet.")

with tab3:
    st.expander("Recent Stolen Bases", expanded=False)
    rows = q(conn, """
        SELECT sb.sb_id, sb.created_at, sb.inning_num, sb.half,
               sb.runner_team, p.number AS runner_no, p.first_name AS rf, p.last_name AS rl,
               sb.base_attempted, sb.result,
               cp.number AS catcher_no, cp.first_name AS cf, cp.last_name AS cl,
               pp.number AS pitcher_no, pp.first_name AS pf, pp.last_name AS pl,
               sb.outs_before, sb.outs_after, sb.notes
        FROM stolen_bases sb
        LEFT JOIN players p  ON sb.runner_id = p.player_id
        LEFT JOIN players cp ON sb.catcher_id = cp.player_id
        LEFT JOIN players pp ON sb.pitcher_id = pp.player_id
        ORDER BY sb.sb_id DESC
        LIMIT 25
    """)
    if rows:
        st.dataframe(pd.DataFrame(rows))
    else:
        st.info("No stolen base events yet.")        

with tab4:
    st.subheader("Export CSVs")
    c_exp1, c_exp2 = st.columns(2)
    with c_exp1:
        if st.button("Export players.csv"):
            pd.DataFrame(q(conn, "SELECT * FROM players")).to_csv("players.csv", index=False)
            st.success("players.csv written")
        if st.button("Export games.csv"):
            pd.DataFrame(q(conn, "SELECT * FROM games")).to_csv("games.csv", index=False)
            st.success("games.csv written")
    with c_exp2:
        if st.button("Export plate_appearances.csv"):
            pd.DataFrame(q(conn, "SELECT * FROM plate_appearances")).to_csv("plate_appearances.csv", index=False)
            st.success("plate_appearances.csv written")
        if st.button("Export pitches.csv"):
            pd.DataFrame(q(conn, "SELECT * FROM pitches")).to_csv("pitches.csv", index=False)
            st.success("pitches.csv written")

