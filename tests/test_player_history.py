import json

import pytest

from parlaybot.light_purple_test import connect
from parlaybot.player_history import average, player_histories, player_history


def add_game(conn, number, points, player="Darius Garland", team="LA Clippers", final=1, tip=None, lines=(10, 15, 20)):
    slug = f"g{number:02d}"
    conn.execute("INSERT OR IGNORE INTO light_purple_games VALUES(?,?,?,?,?,?,?)",
                 (slug, "", tip or f"2026-11-{number:02d}T20:00:00Z", None, "IND Pacers", "LA Clippers", final))
    for line in lines:
        yes = 0.5 if points is None else float(points >= line)
        conn.execute("INSERT INTO light_purple_props VALUES(?,?,?,?,?,?,?)", (f"{slug}-{player}-{line}", slug, player, team, "PTS", line, yes))
    conn.commit()


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "lp.db")
    yield conn, tmp_path / "lp.db"
    conn.close()


def test_one_game_is_a_range_with_opponent_and_eastern_date(db):
    conn, path = db
    add_game(conn, 1, 17, tip="2026-12-21T03:00:00Z")
    game = player_history("Darius Garland", path)["games"][0]
    assert game["PTS"] == (15, 19)
    assert (game["date"], game["opponent"], game["home"]) == ("2026-12-20", "IND Pacers", True)
    assert game["REB"] is None and game["AST"] is None      # no rebound or assist lines: unknown, not zero


def test_top_line_cleared_is_open_ended(db):
    conn, path = db
    add_game(conn, 1, 31)
    found = player_history("Darius Garland", path)
    assert found["games"][0]["PTS"] == (20, None)
    assert found["season"]["PTS"] == {"games": 1, "low": 20.0, "high": None, "about": 20.0, "open_games": 1}


def test_voided_and_unfinished_games_are_left_out(db):
    conn, path = db
    add_game(conn, 1, 12)
    add_game(conn, 2, None)
    add_game(conn, 3, 25, final=0)
    assert [g["slug"] for g in player_history("Darius Garland", path)["games"]] == ["g01"]


def test_last_twenty_newest_first_and_the_ten_game_comparison(db):
    conn, path = db
    for number in range(1, 26):
        add_game(conn, number, 12 if number <= 15 else 17)
    found = player_history("Darius Garland", path)
    assert [g["slug"] for g in found["games"]] == [f"g{n:02d}" for n in range(25, 5, -1)]
    assert found["season_games"] == 25 and found["season"]["PTS"]["games"] == 25
    assert (found["last10"]["PTS"]["low"], found["before_last10"]["PTS"]["high"]) == (15.0, 14.0)


def test_no_comparison_with_too_few_earlier_games(db):
    conn, path = db
    for number in range(1, 15):
        add_game(conn, number, 12)
    assert player_history("Darius Garland", path)["before_last10"] is None


def test_many_players_spelling_and_position(db):
    conn, path = db
    add_game(conn, 1, 12)
    add_game(conn, 1, 17, player="Nikola Jokić", team="IND Pacers")
    conn.execute("INSERT INTO light_purple_reports VALUES(?,?,?)", ("2026-12-31", "x", json.dumps([["Darius Garland", "LA Clippers", "PG", None]])))
    conn.commit()
    found = player_histories(["Darius Garland", "Nikola Jokic", "Nobody Here", ""], path)
    assert set(found) == {"Darius Garland", "Nikola Jokic"}
    assert found["Darius Garland"]["position"] == "guard" and found["Nikola Jokic"]["position"] is None
    assert found["Nikola Jokic"]["games"][0]["home"] is False


def test_missing_or_damaged_data_is_empty_not_an_error(tmp_path):
    assert player_history("Darius Garland", tmp_path / "none.db") is None
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database" * 100)
    assert player_histories(["Darius Garland"], bad) == {}
    (tmp_path / "empty.db").touch()
    assert player_histories(["Darius Garland"], tmp_path / "empty.db") == {}


def test_average_of_nothing():
    assert average([]) is None
