import os
import secrets
import threading
import time
from datetime import datetime, timezone
from functools import wraps

from espn_api.football import League, Team
from flask import Flask, Response, request, jsonify, render_template

from finals_store import SLOT_NAMES, SLOT_POSITIONS, StorageError, get_store

scoreboard = Flask(__name__)


year = 2026
FINALS_WEEK = 17
# How long a fetched ESPN league stays fresh before it is fetched again.
ESPN_CACHE_SECONDS = 15

FINALS_LEAGUES = [
    {"league_id": 653771400, "name": "NFC East"},
    {"league_id": 1020397, "name": "AFC West"},
    {"league_id": 517497302, "name": "AFC South"},
    {"league_id": 1953587261, "name": "NFC North"},
]

# A welcome message to test our server
@scoreboard.route('/')
def index():
    return "<h1>Welcome to our server !!</h1>"

def eligibleForPosition(position: str, playerPosition: str):
    if (position == playerPosition):
        return True

    if (position == "FLEX" and (playerPosition == "RB" or playerPosition == "WR" or playerPosition == "TE")):
        return True

    if (position == "OP" and playerPosition != "D/ST"):
        return True

    return False

# --- Finals scoreboard ---------------------------------------------------
# ESPN league objects are cached briefly so the scoreboard page's 20-second
# refresh (and any number of viewers) does not turn into an ESPN request per
# viewer per refresh. The finals configuration (selected teams/lineups) is
# cached in memory by finals_store, hitting JsonStorage only when it has not
# been loaded yet or when an admin saves a new one.

_espn_lock = threading.Lock()
_espn_cache = {"leagues": None, "fetched_at": None, "fetched_at_mono": None}


def get_finals_leagues():
    """Return (leagues_by_id, fetched_at_datetime, stale).

    Raises whatever ESPN raises if there is no cached data to fall back on.
    """
    with _espn_lock:
        cache = _espn_cache
        if (
            cache["leagues"] is not None
            and time.monotonic() - cache["fetched_at_mono"] < ESPN_CACHE_SECONDS
        ):
            return cache["leagues"], cache["fetched_at"], False
        try:
            leagues = {
                meta["league_id"]: League(league_id=meta["league_id"], year=year)
                for meta in FINALS_LEAGUES
            }
        except Exception:
            if cache["leagues"] is not None:
                scoreboard.logger.warning(
                    "ESPN fetch failed; serving cached finals data from %s",
                    cache["fetched_at"],
                )
                return cache["leagues"], cache["fetched_at"], True
            raise
        cache["leagues"] = leagues
        cache["fetched_at"] = datetime.now(timezone.utc)
        cache["fetched_at_mono"] = time.monotonic()
        return leagues, cache["fetched_at"], False


def _player_points(player, week):
    stats = {}
    if player is not None:
        stats = getattr(player, "stats", {}).get(week, {}) or {}
    projected = float(stats.get("projected_points") or 0)
    actual = float(stats.get("points") or 0)
    return round(projected, 2), round(actual, 2)


def _serialize_player(player, slot, week, missing=False):
    projected, actual = _player_points(player, week)
    return {
        "playerId": player.playerId if player is not None else None,
        "name": player.name if player is not None else "Unknown player",
        "proTeam": player.proTeam if player is not None else "",
        "position": getattr(player, "position", "") if player is not None else "",
        "slot": slot,
        "projected": projected,
        "actual": actual,
        "missing": missing,
    }


def _owner_name(team):
    owners = getattr(team, "owners", []) or []
    names = []
    for owner in owners:
        if isinstance(owner, dict):
            name = f"{owner.get('firstName', '')} {owner.get('lastName', '')}".strip()
            if name:
                names.append(name)
    return ", ".join(names)


def build_team_payload(league_meta, league, entry, week):
    team_id = entry["teamId"]
    lineup_config = entry["lineup"]
    team = None
    if league is not None:
        team = next((t for t in league.teams if t.team_id == team_id), None)

    payload = {
        "leagueId": league_meta["league_id"],
        "leagueName": league_meta["name"],
        "teamId": team_id,
        "teamName": team.team_name if team is not None else "Team not found",
        "logoUrl": team.logo_url if team is not None else "",
        "owner": _owner_name(team) if team is not None else "",
        "found": team is not None,
        "lineup": [],
        "bench": [],
        "totals": {"projected": 0.0, "actual": 0.0},
    }
    if team is None:
        for slot in SLOT_NAMES:
            missing = _serialize_player(None, slot, week, missing=True)
            missing["playerId"] = lineup_config.get(slot)
            payload["lineup"].append(missing)
        return payload

    roster_by_id = {player.playerId: player for player in team.roster}
    lineup_ids = set()
    total_projected = 0.0
    total_actual = 0.0
    for slot in SLOT_NAMES:
        player_id = lineup_config.get(slot)
        lineup_ids.add(player_id)
        player = roster_by_id.get(player_id)
        entry_player = _serialize_player(player, slot, week, missing=player is None)
        if player is None:
            entry_player["playerId"] = player_id
        payload["lineup"].append(entry_player)
        total_projected += entry_player["projected"]
        total_actual += entry_player["actual"]

    for player in team.roster:
        if player.playerId not in lineup_ids:
            payload["bench"].append(_serialize_player(player, None, week))

    payload["totals"] = {
        "projected": round(total_projected, 2),
        "actual": round(total_actual, 2),
    }
    return payload


def build_finals_payload():
    store = get_store()
    config = store.get_config()
    leagues, fetched_at, stale = get_finals_leagues()
    teams = []
    for meta in FINALS_LEAGUES:
        entry = config["leagues"][str(meta["league_id"])]
        teams.append(
            build_team_payload(meta, leagues.get(meta["league_id"]), entry, FINALS_WEEK)
        )
    return {
        "week": FINALS_WEEK,
        "year": year,
        "generatedAt": fetched_at.isoformat(),
        "stale": stale,
        "storageLoaded": store.loaded,
        "teams": teams,
    }


@scoreboard.route('/finalsScoreboard', methods=['GET'])
def finalsScoreboard():
    show_ids = request.args.get('showIds', '').strip().lower() in (
        '1', 'true', 'yes', 'on',
    )
    return render_template('finalsScoreboard.html', showIds=show_ids)


@scoreboard.route('/api/finalsScoreboard', methods=['GET'])
def finalsScoreboardApi():
    try:
        return jsonify(build_finals_payload())
    except Exception as exc:
        scoreboard.logger.warning("finals scoreboard unavailable: %s", exc)
        return jsonify(error="ESPN data unavailable", detail=str(exc)), 502


def _admin_not_configured():
    if request.path.startswith('/api/'):
        return jsonify(
            error="Admin is not configured (ADMIN_PASSWORD is not set)"
        ), 503
    return "Admin is not configured (ADMIN_PASSWORD is not set)", 503


def require_admin(view):
    """HTTP Basic auth for /admin and its API. Any username works; only the
    password is checked against the ADMIN_PASSWORD environment variable."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        expected = os.environ.get("ADMIN_PASSWORD", "")
        if not expected:
            return _admin_not_configured()
        auth = request.authorization
        if auth is None or not secrets.compare_digest(auth.password or "", expected):
            return Response(
                "Authentication required",
                401,
                {"WWW-Authenticate": 'Basic realm="Boxes in Boxes Out Admin", charset="UTF-8"'},
            )
        return view(*args, **kwargs)

    return wrapper


@scoreboard.route('/admin', methods=['GET'])
@require_admin
def finalsAdmin():
    return render_template('finalsAdmin.html')


@scoreboard.route('/api/admin/finals', methods=['GET'])
@require_admin
def finalsAdminApi():
    store = get_store()
    config = store.get_config()
    try:
        leagues, fetched_at, stale = get_finals_leagues()
    except Exception as exc:
        scoreboard.logger.warning("admin finals data unavailable: %s", exc)
        return jsonify(error="ESPN data unavailable", detail=str(exc)), 502

    leagues_data = []
    for meta in FINALS_LEAGUES:
        league = leagues.get(meta["league_id"])
        teams = []
        if league is not None:
            for team in league.teams:
                teams.append({
                    "teamId": team.team_id,
                    "teamName": team.team_name,
                    "logoUrl": team.logo_url,
                    "owner": _owner_name(team),
                    "players": [
                        {
                            "playerId": player.playerId,
                            "name": player.name,
                            "proTeam": player.proTeam,
                            "position": player.position,
                        }
                        for player in team.roster
                    ],
                })
        leagues_data.append({
            "leagueId": meta["league_id"],
            "name": meta["name"],
            "teams": teams,
        })

    status = store.status()
    return jsonify({
        "week": FINALS_WEEK,
        "year": year,
        "generatedAt": fetched_at.isoformat(),
        "stale": stale,
        "storageLoaded": status["loaded"],
        "storageError": status["error"],
        "config": config,
        "leagues": leagues_data,
    })


def validate_finals_config(payload, leagues_by_id):
    """Validate an admin save against current ESPN rosters.

    Returns (normalized_config, errors). normalized_config is None when
    errors is non-empty.
    """
    errors = []
    if not isinstance(payload, dict) or not isinstance(payload.get("leagues"), dict):
        return None, ["Request body must be a JSON object with a 'leagues' object"]

    leagues_in = payload["leagues"]
    normalized = {}
    for meta in FINALS_LEAGUES:
        league_id = meta["league_id"]
        label = meta["name"]
        entry = leagues_in.get(str(league_id))
        if entry is None:
            errors.append(f"{label}: missing league entry")
            continue
        if not isinstance(entry, dict):
            errors.append(f"{label}: league entry must be an object")
            continue

        league = leagues_by_id.get(league_id)
        team_id_raw = entry.get("teamId")
        if isinstance(team_id_raw, bool):
            errors.append(f"{label}: teamId must be an integer")
            continue
        try:
            team_id = int(team_id_raw)
        except (TypeError, ValueError):
            errors.append(f"{label}: teamId must be an integer")
            continue
        team = None
        if league is not None:
            team = next((t for t in league.teams if t.team_id == team_id), None)
        if team is None:
            errors.append(f"{label}: team {team_id} not found in league")
            continue

        lineup_in = entry.get("lineup")
        if not isinstance(lineup_in, dict):
            errors.append(f"{label}: lineup must be an object keyed by slot")
            continue
        for slot in lineup_in:
            if slot not in SLOT_NAMES:
                errors.append(f"{label}: unknown lineup slot '{slot}'")

        roster_by_id = {player.playerId: player for player in team.roster}
        seen = {}
        lineup = {}
        for slot in SLOT_NAMES:
            if slot not in lineup_in:
                errors.append(f"{label} ({team.team_name}): missing slot {slot}")
                continue
            raw = lineup_in[slot]
            if isinstance(raw, bool):
                errors.append(f"{label} ({team.team_name}) {slot}: playerId must be an integer")
                continue
            try:
                player_id = int(raw)
            except (TypeError, ValueError):
                errors.append(f"{label} ({team.team_name}) {slot}: playerId must be an integer")
                continue
            lineup[slot] = player_id
            if player_id in seen:
                errors.append(
                    f"{label} ({team.team_name}): player {player_id} selected for "
                    f"both {seen[player_id]} and {slot} (duplicate selection)"
                )
                continue
            seen[player_id] = slot
            player = roster_by_id.get(player_id)
            if player is None:
                errors.append(
                    f"{label} ({team.team_name}) {slot}: player {player_id} is not "
                    "on this team's roster"
                )
            elif not eligibleForPosition(SLOT_POSITIONS[slot], player.position):
                errors.append(
                    f"{label} ({team.team_name}) {slot}: {player.name} "
                    f"({player.position}) is not eligible at {slot}"
                )
        normalized[str(league_id)] = {"teamId": team_id, "lineup": lineup}

    if errors:
        return None, errors
    return {"leagues": normalized}, []


@scoreboard.route('/api/admin/finals', methods=['POST', 'PUT'])
@require_admin
def finalsAdminSaveApi():
    if not request.is_json:
        return jsonify(error="Save requests must have a JSON body"), 415
    payload = request.get_json(silent=True)
    if payload is None:
        return jsonify(error="Request body must be valid JSON"), 400

    try:
        leagues, _fetched_at, _stale = get_finals_leagues()
    except Exception as exc:
        scoreboard.logger.warning("admin finals save unavailable: %s", exc)
        return jsonify(error="ESPN data unavailable", detail=str(exc)), 502

    normalized, errors = validate_finals_config(payload, leagues)
    if errors:
        return jsonify(error="Invalid finals configuration", errors=errors), 400

    try:
        saved = get_store().save_config(normalized)
    except StorageError as exc:
        return jsonify(error=str(exc)), 502
    return jsonify(ok=True, config=saved)





@scoreboard.route('/boxScores', methods=['GET'])
def boxScores():
    leagueNFCEast = League(league_id=653771400, year=year)
    leagueAFCWest = League(league_id=1020397, year=year)
    leagueAFCSouth = League(league_id=517497302, year=year)
    leagueNFCNorth = League(league_id=1953587261, year=year)

    week = leagueNFCEast.current_week

    allBoxScores = []

    scoresNFCEast = []
    scoresAFCWest = []
    scoresAFCSouth = []
    scoresNFCNorth = []

    projScoresNFCEast = []
    projScoresAFCWest = []
    projScoresAFCSouth = []
    projScoresNFCNorth = []

    for boxScore in leagueNFCEast.box_scores(week=week):
        allBoxScores.append(boxScore)

        scoresNFCEast.append(boxScore.home_score)
        scoresNFCEast.append(boxScore.away_score)

        projScoresNFCEast.append(boxScore.home_projected)
        projScoresNFCEast.append(boxScore.away_projected)

    for boxScore in leagueAFCWest.box_scores(week=week):
        allBoxScores.append(boxScore)

        scoresAFCWest.append(boxScore.home_score)
        scoresAFCWest.append(boxScore.away_score)

        projScoresAFCWest.append(boxScore.home_projected)
        projScoresAFCWest.append(boxScore.away_projected)

    for boxScore in leagueAFCSouth.box_scores(week=week):
        allBoxScores.append(boxScore)

        scoresAFCSouth.append(boxScore.home_score)
        scoresAFCSouth.append(boxScore.away_score)

        projScoresAFCSouth.append(boxScore.home_projected)
        projScoresAFCSouth.append(boxScore.away_projected)

    for boxScore in leagueNFCNorth.box_scores(week=week):
        allBoxScores.append(boxScore)

        scoresNFCNorth.append(boxScore.home_score)
        scoresNFCNorth.append(boxScore.away_score)

        projScoresNFCNorth.append(boxScore.home_projected)
        projScoresNFCNorth.append(boxScore.away_projected)

    scoresNFCEast.sort(reverse=True)
    scoresAFCWest.sort(reverse=True)
    scoresAFCSouth.sort(reverse=True)
    scoresNFCNorth.sort(reverse=True)

    projScoresNFCEast.sort(reverse=True)
    projScoresAFCWest.sort(reverse=True)
    projScoresAFCSouth.sort(reverse=True)
    projScoresNFCNorth.sort(reverse=True)

    rep = "<html>"
    rep += "<meta name='viewport' content='width=device-width'>"
    rep += "<body>"
    rep += "<h1>Boxes In, Boxes Out<br/>Scoreboard</h1>"

    rep += "<a href=\"standings\">Standings</a><br/><br/>"

    i = 0
    for boxScore in allBoxScores:
        cls = "NFCEast"
        leagueId = "653771400"
        homeRank = -1
        awayRank = -1
        homeProjectedRank = -1
        awayProjectedRank = -1
        if i < 6:
            homeRank = scoresNFCEast.index(boxScore.home_score) + 1
            awayRank = scoresNFCEast.index(boxScore.away_score) + 1

            homeProjectedRank = projScoresNFCEast.index(boxScore.home_projected) + 1
            awayProjectedRank = projScoresNFCEast.index(boxScore.away_projected) + 1
        if i>=6 and i<12:
            cls = "AFCWest"
            leagueId = "1020397"

            homeRank = scoresAFCWest.index(boxScore.home_score) + 1
            awayRank = scoresAFCWest.index(boxScore.away_score) + 1

            homeProjectedRank = projScoresAFCWest.index(boxScore.home_projected) + 1
            awayProjectedRank = projScoresAFCWest.index(boxScore.away_projected) + 1
        elif i>=12 and i<18:
            cls = "AFCSouth"
            leagueId = "517497302"

            homeRank = scoresAFCSouth.index(boxScore.home_score) + 1
            awayRank = scoresAFCSouth.index(boxScore.away_score) + 1

            homeProjectedRank = projScoresAFCSouth.index(boxScore.home_projected) + 1
            awayProjectedRank = projScoresAFCSouth.index(boxScore.away_projected) + 1
        elif i>=18:
            cls = "NFCNorth"
            leagueId = "1953587261"

            homeRank = scoresNFCNorth.index(boxScore.home_score) + 1
            awayRank = scoresNFCNorth.index(boxScore.away_score) + 1

            homeProjectedRank = projScoresNFCNorth.index(boxScore.home_projected) + 1
            awayProjectedRank = projScoresNFCNorth.index(boxScore.away_projected) + 1

        rep += "<div class=\"boxScore " + cls + "\">"
        rep += "<table style=\"width: 100%;\">"
        rep += "<tr>"
        rep += "<td style=\"overflow: hidden;\">"
        rep += "<img src=\"" + boxScore.home_team.logo_url + "\" style=\"vertical-align:middle; height: 20px; width: 20px; overflow: hidden; margin-right: 5px;\" />"
        rep += "<a href=\"https://fantasy.espn.com/football/team?leagueId=" + leagueId + "&teamId=" + str(boxScore.home_team.team_id) + "\">" + boxScore.home_team.team_name + "</a> "
        rep += "<span>(" + boxScore.home_team.owners[0]["firstName"] + " " + boxScore.home_team.owners[0]["lastName"] + ")</span>"
        rep += "</td>"
        rep += "<td style=\"width: 80px;\">"
        rep += str(boxScore.home_score) + "&nbsp;(" + str(homeRank) + ")"
        rep += "</td>"
        rep += "<td style=\"width: 120px;\">"
        rep += "Proj.&nbsp;" + str(boxScore.home_projected) + "&nbsp;(" + str(homeProjectedRank) + ")"
        rep += "</td>"
        rep += "</tr>"

        rep += "<tr>"
        rep += "<td>"
        rep += "<img src=\"" + boxScore.away_team.logo_url + "\" style=\"vertical-align:middle; height: 20px; width: 20px; overflow: hidden; margin-right: 5px;\" />"
        rep += "<a href=\"https://fantasy.espn.com/football/team?leagueId=" + leagueId + "&teamId=" + str(boxScore.away_team.team_id) + "\">" + boxScore.away_team.team_name + "</a> "
        rep += "<span>(" + boxScore.away_team.owners[0]["firstName"] + " " + boxScore.away_team.owners[0]["lastName"] + ")</span>"
        rep += "</td>"
        rep += "<td>"
        rep += str(boxScore.away_score) + "&nbsp;(" + str(awayRank) + ")"
        rep += "</td>"
        rep += "<td>"
        rep += "Proj.&nbsp;" + str(boxScore.away_projected) + "&nbsp;(" + str(awayProjectedRank) + ")"
        rep += "</td>"
        rep += "</tr>"

        rep += "</table>"

        rep += "<a href=\"https://fantasy.espn.com/football/boxscore?leagueId=" + leagueId + "&matchupPeriodId=" + str(week) + "&seasonId=" + str(year) + "&teamId=" + str(boxScore.away_team.team_id) + "\">View Box Score on ESPN</a>"

        rep += "</div>"

        i+=1


    rep += "</body>"
    rep += "<style>"
    rep += ".boxScore {"
    rep += "max-width: 600px;"
    rep += "border: 2px solid gray;"
    rep += "margin: 3px;"
    rep += "padding: 3px;"
    rep += "}"
    rep += ".NFCEast"
    rep += "{"
    rep += "background-color: ef476f;"
    rep += "}"
    rep += ".AFCWest"
    rep += "{"
    rep += "background-color: ffd166"
    rep += "}"
    rep += ".AFCSouth"
    rep += "{"
    rep += "background-color: 06d6a0"
    rep += "}"
    rep += ".NFCNorth"
    rep += "{"
    rep += "background-color: 118ab2"
    rep += "}"
    rep += "</style>"
    rep += "</html>"

    return rep

def sortPoints(team: Team):
    return -1 * team.points_for

def sortWins(team: Team):
    return -1 * team.wins

def sortPlayoff(team: Team):
    return -1 * team.playoff_pct

@scoreboard.route('/standings', methods=['GET'])
def standings():
    leagueNFCEast = League(league_id=653771400, year=year)
    leagueAFCWest = League(league_id=1020397, year=year)
    leagueAFCSouth = League(league_id=517497302, year=year)
    leagueNFCNorth = League(league_id=1953587261, year=year)

    standingsNFCEast = leagueNFCEast.standings()
    standingsAFCWest = leagueAFCWest.standings()
    standingsAFCSouth = leagueAFCSouth.standings()
    standingsNFCNorth = leagueNFCNorth.standings()

    allTeams = leagueNFCEast.teams.copy()
    allTeams = allTeams + leagueAFCWest.teams
    allTeams = allTeams + leagueAFCSouth.teams
    allTeams = allTeams + leagueNFCNorth.teams

    allTeams.sort(key=sortPlayoff)
    allTeams.sort(key=sortPoints)
    allTeams.sort(key=sortWins)

    rep = "<html>"
    rep += "<meta name='viewport' content='width=device-width'>"
    rep += "<body>"
    rep += "<h1>Boxes In, Boxes Out<br/>Standings</h1>"

    rep += "<a href=\"boxScores\">Box Scores</a><br/><br/>"

    rep += "<table>"
    rep += "<thead>"
    rep += "<tr>"
    rep += "<th style=\"width: 20px; text-align: center;\"></th>"
    rep += "<th style=\"width: 20px; text-align: center;\"></th>"
    rep += "<th>Team</th>"
    rep += "<th style=\"width: 20px; text-align: center;\">W</th>"
    rep += "<th style=\"width: 20px; text-align: center;\">L</th>"
    rep += "<th style=\"width: 20px; text-align: center;\">T</th>"
    rep += "<th style=\"width: 20px; text-align: center;\">Pts</th>"
    rep += "<th style=\"width: 20px; text-align: center;\">PO%</th>"
    rep += "</tr>"
    rep += "</thead>"


    for (idx, team) in enumerate(allTeams):
        placeInLeague = -1
        if team in leagueNFCEast.teams:
            cls = "NFCEast"
            leagueId = "653771400"
            placeInLeague = standingsNFCEast.index(team) + 1
        if team in leagueAFCWest.teams:
            cls = "AFCWest"
            leagueId = "1020397"
            placeInLeague = standingsAFCWest.index(team) + 1
        elif team in leagueAFCSouth.teams:
            cls = "AFCSouth"
            leagueId = "517497302"
            placeInLeague = standingsAFCSouth.index(team) + 1
        elif team in leagueNFCNorth.teams:
            cls = "NFCNorth"
            leagueId = "1953587261"
            placeInLeague = standingsNFCNorth.index(team) + 1

        rep += "<tr class=\"" + cls + "\">"

        rep += "<td style=\"text-align: center;\">"
        rep += str(idx + 1)
        rep += "</td>"

        rep += "<td style=\"text-align: center;\">"
        rep += str(placeInLeague)
        rep += "</td>"

        rep += "<td>"
        rep += "<img src=\"" + team.logo_url + "\" style=\"vertical-align:middle; height: 20px; width: 20px; overflow: hidden; margin-right: 5px;\" />"
        rep += "<a href=\"https://fantasy.espn.com/football/team?leagueId=" + leagueId + "&teamId=" + str(team.team_id) + "\">" + team.team_name + "</a> "
        rep += "<span>(" + team.owners[0]["firstName"] + " " + team.owners[0]["lastName"] + ")</span>"
        rep += "</td>"

        rep += "<td style=\"text-align: center;\">"
        rep += str(team.wins)
        rep += "</td>"

        rep += "<td style=\"text-align: center;\">"
        rep += str(team.losses)
        rep += "</td>"

        rep += "<td style=\"text-align: center;\">"
        rep += str(team.ties)
        rep += "</td>"

        htmlTxt = "<td style=\"text-align: center;\">{:10.1f}</td>"
        rep += htmlTxt.format(team.points_for)

        htmlTxt = "<td style=\"text-align: center;\">{:10.0f}</td>"
        rep += htmlTxt.format(team.playoff_pct)

        rep += "</tr>"

    rep += "</table>"

    rep += "</body>"
    rep += "<style>"
    rep += "td {"
    rep += "padding: 5px;"
    rep += "}"
    rep += "th {"
    rep += "padding: 5px;"
    rep += "text-align: left;"
    rep += "font-weight: bold;"
    rep += "}"
    rep += ".NFCEast"
    rep += "{"
    rep += "background-color: ef476f;"
    rep += "}"
    rep += ".AFCWest"
    rep += "{"
    rep += "background-color: ffd166"
    rep += "}"
    rep += ".AFCSouth"
    rep += "{"
    rep += "background-color: 06d6a0"
    rep += "}"
    rep += ".NFCNorth"
    rep += "{"
    rep += "background-color: 118ab2"
    rep += "}"
    rep += "</style>"
    rep += "</html>"

    return rep

if __name__ == '__main__':
    # Threaded option to enable multiple instances for multiple user access support
    scoreboard.run(threaded=True, port=5000)





