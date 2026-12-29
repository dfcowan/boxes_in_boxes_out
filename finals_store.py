"""Persistent storage for the finals scoreboard configuration.

The selected finals team and starting lineup for each league are stored as a
single JSON document on JsonStorage.net. The document is read once (on first
use) and then served from memory; saves are written to JsonStorage first and
only update the in-memory copy after the remote write succeeds.

If JsonStorage cannot be read, callers are given DEFAULT_CONFIG (the lineups
that used to be hardcoded in scoreboard.py), saves are refused so existing
remote data cannot be clobbered, and reads are retried after a delay.
"""

import copy
import os
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests

JSONSTORAGE_URL = (
    "https://api.jsonstorage.net/v1/json/"
    "32294fcd-5776-40ae-9da3-dff9f7556f8c/c1ae9f49-a1e9-490c-8660-48b2be054ebf"
)

# Lineup slots, in the order the old hardcoded lineup lists were written in.
SLOT_NAMES = ["QB", "RB1", "RB2", "WR1", "WR2", "TE", "FLEX", "OP", "D/ST"]

# The base position each slot draws from (RB1/RB2 are both RB slots, etc.).
SLOT_POSITIONS = {
    "QB": "QB",
    "RB1": "RB",
    "RB2": "RB",
    "WR1": "WR",
    "WR2": "WR",
    "TE": "TE",
    "FLEX": "FLEX",
    "OP": "OP",
    "D/ST": "D/ST",
}

LEAGUE_IDS = ["653771400", "1020397", "517497302", "1953587261"]


def _lineup(ids):
    return dict(zip(SLOT_NAMES, ids))


# The teams/lineups that used to be hardcoded in the finalsScoreboard route.
# espn-api sorts each league's teams by team_id, so the old teams[2] / teams[7]
# / teams[0] indexes correspond to team_ids 3 / 8 / 1.
DEFAULT_CONFIG = {
    "leagues": {
        "653771400": {
            "teamId": 3,
            "lineup": _lineup(
                [3046779, 4240657, 4360516, 4258173, 4430878, 3046439, 4567048, 4432577, -16034]
            ),
        },
        "1020397": {
            "teamId": 3,
            "lineup": _lineup(
                [3046779, 4239996, 4596448, 4426515, 4361370, 4361307, 4567048, 4038941, -16007]
            ),
        },
        "517497302": {
            "teamId": 8,
            "lineup": _lineup(
                [2578570, 3043078, 4379399, 4430878, 3886598, 3929645, 4568490, 4361741, -16021]
            ),
        },
        "1953587261": {
            "teamId": 1,
            "lineup": _lineup(
                [4431452, 4596448, 4890973, 4430878, 3915416, 4430539, 3886598, 4431611, -16007]
            ),
        },
    }
}

# How long to wait before re-trying JsonStorage after a failed read.
RETRY_SECONDS = 30


class StorageError(Exception):
    """Raised when JsonStorage cannot be read from or written to."""


def _coerce_int(value, what):
    if isinstance(value, bool):
        raise ValueError(f"{what} must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be an integer")


def normalize_config(raw, league_ids=None):
    """Validate/normalize a raw config document into the canonical shape.

    Missing leagues fall back to DEFAULT_CONFIG. A lineup may be given either
    as a dict keyed by slot name or as a list of player IDs in SLOT_NAMES
    order (the old hardcoded format). Raises ValueError on malformed input.
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("config must be a JSON object")
    leagues_in = raw.get("leagues") or {}
    if not isinstance(leagues_in, dict):
        raise ValueError("config.leagues must be an object")

    league_ids = league_ids or LEAGUE_IDS
    normalized = {}
    for league_id in league_ids:
        default_entry = DEFAULT_CONFIG.get("leagues", {}).get(league_id, {})
        entry = leagues_in.get(league_id, leagues_in.get(int(league_id)))
        if entry is None:
            normalized[league_id] = copy.deepcopy(default_entry)
            continue
        if not isinstance(entry, dict):
            raise ValueError(f"leagues[{league_id}] must be an object")

        team_id = entry.get("teamId", default_entry.get("teamId"))
        team_id = _coerce_int(team_id, f"leagues[{league_id}].teamId")

        lineup_in = entry.get("lineup", default_entry.get("lineup"))
        if isinstance(lineup_in, (list, tuple)):
            if len(lineup_in) != len(SLOT_NAMES):
                raise ValueError(
                    f"leagues[{league_id}].lineup must have {len(SLOT_NAMES)} player IDs"
                )
            lineup_in = dict(zip(SLOT_NAMES, lineup_in))
        if not isinstance(lineup_in, dict):
            raise ValueError(f"leagues[{league_id}].lineup must be an object")

        lineup = {}
        for slot in SLOT_NAMES:
            if slot not in lineup_in:
                raise ValueError(f"leagues[{league_id}].lineup is missing slot {slot}")
            lineup[slot] = _coerce_int(
                lineup_in[slot], f"leagues[{league_id}].lineup.{slot}"
            )

        normalized[league_id] = {"teamId": team_id, "lineup": lineup}

    return {"leagues": normalized}


class FinalsStore:
    """Load-once, in-memory cached access to the finals config on JsonStorage."""

    def __init__(self, url=None, api_key=None, http=None, retry_seconds=RETRY_SECONDS):
        self._url = url or os.environ.get("JSONSTORAGE_URL") or JSONSTORAGE_URL
        if api_key is None:
            api_key = os.environ.get("JSONSTORAGE_API_KEY", "")
        self._api_key = api_key or ""
        self._http = http if http is not None else requests
        self._retry_seconds = retry_seconds

        self._lock = threading.Lock()
        self._config = None  # normalized config being served (may be defaults)
        self._loaded = False  # True once JsonStorage has been read successfully
        self._load_error = None
        self._next_retry_at = 0.0

    @property
    def loaded(self):
        return self._loaded

    @property
    def load_error(self):
        return self._load_error

    def _request_url(self):
        if not self._api_key:
            return self._url
        parts = urlparse(self._url)
        query = dict(parse_qsl(parts.query))
        query.setdefault("apiKey", self._api_key)
        return urlunparse(parts._replace(query=urlencode(query)))

    def _fetch_remote(self):
        """Return the raw remote document, or {} if nothing is stored yet."""
        try:
            response = self._http.get(self._request_url(), timeout=10)
        except Exception as exc:  # network error, DNS, timeout, ...
            raise StorageError(f"could not reach JsonStorage: {exc}") from exc
        if response.status_code == 404:
            return {}
        if response.status_code >= 400:
            raise StorageError(
                f"JsonStorage returned HTTP {response.status_code} when reading"
            )
        try:
            data = response.json()
        except Exception as exc:
            raise StorageError("JsonStorage returned invalid JSON") from exc
        if not data:
            return {}
        # Tolerate a wrapped document (e.g. {"data": {...}}).
        if isinstance(data, dict) and "leagues" not in data:
            for value in data.values():
                if isinstance(value, dict) and "leagues" in value:
                    return value
        return data

    def _ensure_loaded_locked(self):
        """(Re)try loading from JsonStorage if needed. Caller holds the lock."""
        if self._loaded:
            return
        if self._config is not None and time.monotonic() < self._next_retry_at:
            return  # recently failed; keep serving the defaults for now
        try:
            raw = self._fetch_remote()
            self._config = normalize_config(raw)
            self._loaded = True
            self._load_error = None
        except (StorageError, ValueError) as exc:
            self._config = copy.deepcopy(DEFAULT_CONFIG)
            self._loaded = False
            self._load_error = str(exc)
            self._next_retry_at = time.monotonic() + self._retry_seconds

    def get_config(self):
        """Return a copy of the current config (remote, or defaults on failure)."""
        with self._lock:
            self._ensure_loaded_locked()
            return copy.deepcopy(self._config)

    def status(self):
        with self._lock:
            self._ensure_loaded_locked()
            return {
                "loaded": self._loaded,
                "error": self._load_error,
            }

    def save_config(self, new_config):
        """Write new_config to JsonStorage, then update the in-memory copy.

        Raises StorageError (leaving the in-memory config untouched) if
        JsonStorage has not been read successfully or the write fails, so
        existing remote data is never clobbered based on the defaults.
        """
        normalized = normalize_config(new_config)
        with self._lock:
            self._ensure_loaded_locked()
            if not self._loaded:
                raise StorageError(
                    "JsonStorage config has not been loaded successfully; "
                    f"refusing to save ({self._load_error})"
                )
            try:
                response = self._http.put(
                    self._request_url(),
                    json=normalized,
                    headers={"Content-Type": "application/json"},
                    timeout=15,
                )
            except Exception as exc:
                raise StorageError(f"could not reach JsonStorage: {exc}") from exc
            if response.status_code >= 400:
                raise StorageError(
                    f"JsonStorage returned HTTP {response.status_code} when saving"
                )
            self._config = normalized
            return copy.deepcopy(self._config)


_store = None
_store_lock = threading.Lock()


def get_store():
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = FinalsStore()
    return _store
