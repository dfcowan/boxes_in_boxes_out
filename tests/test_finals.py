"""Tests for the finals scoreboard JSON API, JsonStorage-backed config
store, and the password-protected admin page.

ESPN (`scoreboard.League`) and JsonStorage (the store's http client) are
faked, so these run offline:

    python -m unittest discover -s tests
"""

import base64
import copy
import os
import unittest
from unittest import mock

import scoreboard as sb
from finals_store import (
    DEFAULT_CONFIG,
    SLOT_NAMES,
    FinalsStore,
    StorageError,
    normalize_config,
)

WEEK = 17
SLOT_PLAYER_POSITIONS = ["QB", "RB", "RB", "WR", "WR", "TE", "WR", "QB", "D/ST"]


class FakePlayer:
    def __init__(self, player_id, name, position, projected=0.0, actual=0.0):
        self.playerId = player_id
        self.name = name
        self.proTeam = "KC"
        self.position = position
        self.stats = {WEEK: {"projected_points": projected, "points": actual}}


class FakeTeam:
    def __init__(self, team_id, name, roster):
        self.team_id = team_id
        self.team_name = name
        self.logo_url = ""
        self.owners = [{"firstName": "Test", "lastName": "Owner"}]
        self.roster = roster


class FakeLeagueObj:
    def __init__(self, teams):
        self.teams = teams
        self.current_week = WEEK


class FakeLeague:
    """Stand-in for espn_api's League class."""

    registry = {}
    calls = 0
    fail = False

    def __init__(self, league_id, year):
        FakeLeague.calls += 1
        if FakeLeague.fail:
            raise RuntimeError("ESPN is down")
        obj = FakeLeague.registry[league_id]
        self.teams = obj.teams
        self.current_week = WEEK


class FakeResponse:
    def __init__(self, status_code, data=None):
        self.status_code = status_code
        self._data = data

    def json(self):
        return self._data


class FakeHttp:
    """Stand-in for the `requests` module used by FinalsStore."""

    def __init__(self, stored=None, fail_get=False, fail_put=False):
        self.stored = copy.deepcopy(stored)
        self.fail_get = fail_get
        self.fail_put = fail_put
        self.get_count = 0
        self.put_count = 0
        self.last_get_url = None
        self.last_put_url = None

    def get(self, url, timeout=None):
        self.get_count += 1
        self.last_get_url = url
        if self.fail_get:
            raise ConnectionError("no network")
        if self.stored is None:
            return FakeResponse(404)
        return FakeResponse(200, copy.deepcopy(self.stored))

    def put(self, url, json=None, headers=None, timeout=None):
        self.put_count += 1
        self.last_put_url = url
        if self.fail_put:
            return FakeResponse(500)
        self.stored = copy.deepcopy(json)
        return FakeResponse(200, {})


def make_registry():
    registry = {}
    for idx, meta in enumerate(sb.FINALS_LEAGUES):
        league_id = meta["league_id"]
        entry = DEFAULT_CONFIG["leagues"][str(league_id)]
        roster = []
        for slot_idx, slot in enumerate(SLOT_NAMES):
            pid = entry["lineup"][slot]
            roster.append(
                FakePlayer(
                    pid,
                    f"Player {pid}",
                    SLOT_PLAYER_POSITIONS[slot_idx],
                    projected=10.0 + slot_idx,
                    actual=float(slot_idx),
                )
            )
        # Bench players, including an extra QB a valid save can switch to.
        bench_base = entry["lineup"]["QB"] + 500000 + idx
        roster.append(FakePlayer(bench_base, "Bench QB", "QB", projected=5.0, actual=1.0))
        roster.append(FakePlayer(bench_base + 1, "Bench RB", "RB", projected=4.0, actual=2.0))
        roster.append(FakePlayer(-8800 - idx, "Bench D/ST", "D/ST", projected=3.0, actual=3.0))

        selected = FakeTeam(entry["teamId"], f"Team {entry['teamId']}", roster)
        other = FakeTeam(99, "Other Team", [FakePlayer(424242, "Other QB", "QB")])
        registry[league_id] = FakeLeagueObj([selected, other])
    return registry


def auth_header(password="testpw", username="anyone"):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


class FinalsTestCase(unittest.TestCase):
    def setUp(self):
        FakeLeague.registry = make_registry()
        FakeLeague.calls = 0
        FakeLeague.fail = False
        sb._espn_cache.update({"leagues": None, "fetched_at": None, "fetched_at_mono": None})

        self.http = FakeHttp(stored=DEFAULT_CONFIG)
        self.store = FinalsStore(
            url="https://example.test/item", api_key="test-key", http=self.http
        )

        patchers = [
            mock.patch.object(sb, "League", FakeLeague),
            mock.patch.object(sb, "get_store", return_value=self.store),
            mock.patch.dict(os.environ, {"ADMIN_PASSWORD": "testpw"}),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.client = sb.scoreboard.test_client()

    def selected_team(self, league_id):
        return FakeLeague.registry[league_id].teams[0]


class StoreTests(FinalsTestCase):
    def test_loads_once_and_serves_from_memory_after_save(self):
        first = self.store.get_config()
        second = self.store.get_config()
        self.assertEqual(first, second)
        self.assertEqual(self.http.get_count, 1)
        self.assertIn("apiKey=test-key", self.http.last_get_url)

        new_config = self.store.get_config()
        new_config["leagues"]["653771400"]["lineup"]["QB"] = 1234567
        saved = self.store.save_config(new_config)
        self.assertEqual(self.http.put_count, 1)
        self.assertEqual(saved["leagues"]["653771400"]["lineup"]["QB"], 1234567)

        again = self.store.get_config()
        self.assertEqual(again["leagues"]["653771400"]["lineup"]["QB"], 1234567)
        self.assertEqual(self.http.get_count, 1)  # still no re-read

    def test_unreachable_storage_falls_back_to_defaults_and_blocks_saves(self):
        http = FakeHttp(fail_get=True)
        store = FinalsStore(url="https://example.test/item", api_key="k", http=http)

        self.assertEqual(store.get_config(), normalize_config(DEFAULT_CONFIG))
        self.assertFalse(store.loaded)
        self.assertIsNotNone(store.load_error)

        # Retry is suppressed for a while, so repeated reads stay cheap.
        store.get_config()
        self.assertEqual(http.get_count, 1)

        with self.assertRaises(StorageError):
            store.save_config(DEFAULT_CONFIG)
        self.assertEqual(http.put_count, 0)

    def test_restart_reloads_saved_config_from_storage(self):
        new_config = self.store.get_config()
        new_config["leagues"]["1953587261"]["teamId"] = 7
        self.store.save_config(new_config)
        self.assertEqual(self.http.get_count, 1)

        # A fresh store (what a process restart creates) reads it back once.
        restarted = FinalsStore(
            url="https://example.test/item", api_key="test-key", http=self.http
        )
        reloaded = restarted.get_config()
        self.assertEqual(reloaded["leagues"]["1953587261"]["teamId"], 7)
        self.assertEqual(self.http.get_count, 2)
        restarted.get_config()
        self.assertEqual(self.http.get_count, 2)

    def test_failed_write_leaves_memory_unchanged(self):
        http = FakeHttp(stored=DEFAULT_CONFIG, fail_put=True)
        store = FinalsStore(url="https://example.test/item", api_key="k", http=http)
        before = store.get_config()

        new_config = copy.deepcopy(before)
        new_config["leagues"]["653771400"]["lineup"]["QB"] = 7654321
        with self.assertRaises(StorageError):
            store.save_config(new_config)
        self.assertEqual(store.get_config(), before)

    def test_empty_remote_uses_defaults_and_allows_save(self):
        http = FakeHttp(stored=None)
        store = FinalsStore(url="https://example.test/item", api_key="k", http=http)
        self.assertEqual(store.get_config(), normalize_config(DEFAULT_CONFIG))
        self.assertTrue(store.loaded)
        store.save_config(DEFAULT_CONFIG)
        self.assertEqual(http.put_count, 1)

    def test_list_lineup_is_zipped_into_slots(self):
        raw = {
            "leagues": {
                "653771400": {"teamId": 3, "lineup": [1, 2, 3, 4, 5, 6, 7, 8, 9]}
            }
        }
        normalized = normalize_config(raw)
        east = normalized["leagues"]["653771400"]
        self.assertEqual(east["lineup"]["QB"], 1)
        self.assertEqual(east["lineup"]["RB2"], 3)
        self.assertEqual(east["lineup"]["D/ST"], 9)
        # Leagues missing from the document fall back to the defaults.
        self.assertEqual(
            normalized["leagues"]["1020397"], DEFAULT_CONFIG["leagues"]["1020397"]
        )


class ApiTests(FinalsTestCase):
    def test_payload_matches_old_lineup_totals(self):
        resp = self.client.get("/api/finalsScoreboard")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["week"], WEEK)
        self.assertEqual(len(data["teams"]), 4)

        east = data["teams"][0]
        self.assertTrue(east["found"])
        self.assertEqual([p["slot"] for p in east["lineup"]], SLOT_NAMES)
        # Fake lineup stats: projected 10..18 (=126), actual 0..8 (=36).
        self.assertEqual(east["totals"], {"projected": 126.0, "actual": 36.0})

        bench_ids = [p["playerId"] for p in east["bench"]]
        self.assertEqual(len(bench_ids), 3)
        self.assertNotIn(east["lineup"][0]["playerId"], bench_ids)

    def test_missing_player_is_flagged_not_fatal(self):
        config = copy.deepcopy(DEFAULT_CONFIG)
        config["leagues"]["653771400"]["lineup"]["QB"] = 999999999
        self.http.stored = config
        # Fresh store so it picks up the edited remote document.
        self.store = FinalsStore(
            url="https://example.test/item", api_key="k", http=self.http
        )
        with mock.patch.object(sb, "get_store", return_value=self.store):
            resp = self.client.get("/api/finalsScoreboard")
        self.assertEqual(resp.status_code, 200)
        east = resp.get_json()["teams"][0]
        self.assertTrue(east["lineup"][0]["missing"])
        self.assertEqual(east["lineup"][0]["playerId"], 999999999)
        # Totals drop the missing QB's 10 projected / 0 actual.
        self.assertEqual(east["totals"]["projected"], 116.0)

    def test_espn_cache_avoids_refetch_and_serves_stale_on_failure(self):
        first = self.client.get("/api/finalsScoreboard")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(FakeLeague.calls, 4)

        second = self.client.get("/api/finalsScoreboard")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(FakeLeague.calls, 4)  # served from cache

        # Expire the cache, then break ESPN: last good data is served stale.
        sb._espn_cache["fetched_at_mono"] -= 1000
        FakeLeague.fail = True
        third = self.client.get("/api/finalsScoreboard")
        self.assertEqual(third.status_code, 200)
        self.assertTrue(third.get_json()["stale"])

    def test_league_page_renders_template_and_honors_show_ids(self):
        resp = self.client.get("/finalsScoreboard")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn("bootstrap.min.css", body)
        self.assertIn('id="teams"', body)
        self.assertIn("window.FINALS_SHOW_IDS = false;", body)

        resp = self.client.get("/finalsScoreboard?showIds=true")
        self.assertIn("window.FINALS_SHOW_IDS = true;", resp.get_data(as_text=True))

        for path in ("/static/finals.js", "/static/finals.css"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200)
            resp.close()


class AdminTests(FinalsTestCase):
    def test_admin_requires_password(self):
        self.assertEqual(self.client.get("/admin").status_code, 401)
        self.assertEqual(
            self.client.get("/admin", headers=auth_header("wrong")).status_code, 401
        )
        ok = self.client.get("/admin", headers=auth_header())
        self.assertEqual(ok.status_code, 200)
        self.assertIn("Finals Scoreboard Admin", ok.get_data(as_text=True))
        self.assertIn("WWW-Authenticate", self.client.get("/admin").headers)

        self.assertEqual(self.client.get("/api/admin/finals").status_code, 401)

    def test_admin_refused_when_password_unset(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.client.get("/admin").status_code, 503)
            self.assertEqual(
                self.client.get("/api/admin/finals", headers=auth_header()).status_code,
                503,
            )

    def test_admin_get_returns_config_and_team_rosters(self):
        resp = self.client.get("/api/admin/finals", headers=auth_header())
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["storageLoaded"])
        self.assertEqual(data["config"], normalize_config(DEFAULT_CONFIG))
        self.assertEqual(len(data["leagues"]), 4)
        east = data["leagues"][0]
        self.assertEqual(len(east["teams"]), 2)
        self.assertTrue(east["teams"][0]["players"])

    def _valid_payload(self):
        payload = copy.deepcopy(DEFAULT_CONFIG)
        # Switch NFC East's QB to the bench QB on that roster.
        east = self.selected_team(653771400)
        bench_qb = next(p for p in east.roster if p.name == "Bench QB")
        payload["leagues"]["653771400"]["lineup"]["QB"] = bench_qb.playerId
        return payload

    def test_admin_save_valid_config(self):
        payload = self._valid_payload()
        resp = self.client.put(
            "/api/admin/finals", json=payload, headers=auth_header()
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["ok"])
        self.assertEqual(self.http.put_count, 1)
        self.assertEqual(
            self.http.stored["leagues"]["653771400"]["lineup"]["QB"],
            payload["leagues"]["653771400"]["lineup"]["QB"],
        )
        # And the public scoreboard now shows the saved lineup.
        api = self.client.get("/api/finalsScoreboard").get_json()
        self.assertEqual(
            api["teams"][0]["lineup"][0]["playerId"],
            payload["leagues"]["653771400"]["lineup"]["QB"],
        )

    def test_admin_save_rejects_duplicate_ineligible_and_unknown_players(self):
        cases = []

        dup = self._valid_payload()
        dup["leagues"]["653771400"]["lineup"]["RB2"] = dup["leagues"]["653771400"]["lineup"]["RB1"]
        cases.append(("duplicate", dup))

        ineligible = self._valid_payload()
        ineligible["leagues"]["653771400"]["lineup"]["QB"] = ineligible["leagues"]["653771400"]["lineup"]["WR1"]
        cases.append(("not eligible", ineligible))

        unknown = self._valid_payload()
        unknown["leagues"]["653771400"]["lineup"]["QB"] = 987654321
        cases.append(("not on this team's roster", unknown))

        for fragment, payload in cases:
            with self.subTest(fragment=fragment):
                resp = self.client.put(
                    "/api/admin/finals", json=payload, headers=auth_header()
                )
                self.assertEqual(resp.status_code, 400)
                errors = resp.get_json()["errors"]
                self.assertTrue(any(fragment in e for e in errors), errors)
                self.assertEqual(self.http.put_count, 0)

    def test_admin_save_requires_json_and_auth(self):
        resp = self.client.put(
            "/api/admin/finals",
            data="leagues={}",
            headers={**auth_header(), "Content-Type": "text/plain"},
        )
        self.assertEqual(resp.status_code, 415)

        resp = self.client.put("/api/admin/finals", json=self._valid_payload())
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(self.http.put_count, 0)


if __name__ == "__main__":
    unittest.main()
