(function () {
  "use strict";

  var REFRESH_MS = 20000;
  var CACHE_KEY = "finalsScoreboardCache";
  var showIds = !!window.FINALS_SHOW_IDS;
  var timer = null;
  var inFlight = false;

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmt(value) {
    return Number(value || 0).toFixed(2);
  }

  function playerRow(player) {
    var label = player.slot || player.position || "";
    var name = esc(player.name);
    if (showIds && player.playerId != null) {
      name += ' <small class="text-muted">#' + esc(player.playerId) + "</small>";
    }
    if (player.missing) {
      name += ' <span class="badge bg-danger">Not on roster</span>';
    }
    return (
      "<tr>" +
      '<td class="pos-col">' + esc(label) + "</td>" +
      "<td>" + name + "</td>" +
      "<td>" + esc(player.proTeam) + "</td>" +
      '<td class="points">' + fmt(player.projected) + "</td>" +
      '<td class="points fw-semibold">' + fmt(player.actual) + "</td>" +
      "</tr>"
    );
  }

  function playerTable(title, players, emptyText, topSpacing) {
    var rows = players.map(playerRow).join("");
    if (!rows) {
      rows = '<tr><td colspan="5" class="text-muted">' + esc(emptyText) + "</td></tr>";
    }
    return (
      '<h3 class="h6 ' + (topSpacing || "mt-0") + ' mb-1">' + esc(title) + "</h3>" +
      '<div class="table-responsive">' +
      '<table class="table table-sm player-table align-middle">' +
      "<thead><tr>" +
      "<th>Pos.</th><th>Player</th><th>Team</th>" +
      '<th class="text-end">Proj.</th><th class="text-end">Act.</th>' +
      "</tr></thead>" +
      "<tbody>" + rows + "</tbody>" +
      "</table></div>"
    );
  }

  function teamCard(team) {
    var logo = team.logoUrl
      ? '<img src="' + esc(team.logoUrl) + '" alt="" class="team-logo rounded flex-shrink-0">'
      : "";
    var owner = team.owner ? '<div class="text-muted small">' + esc(team.owner) + "</div>" : "";
    var notFound = team.found
      ? ""
      : '<div class="alert alert-danger mb-0">This team could not be found in the ' +
        esc(team.leagueName) + " league.</div>";

    return (
      '<div class="col-12 col-md-6 col-xxl-3">' +
      '<div class="card h-100">' +
      '<div class="card-header d-flex justify-content-between align-items-center gap-2">' +
      '<div class="d-flex align-items-center gap-2 min-w-0">' +
      logo +
      '<div class="min-w-0"><h2 class="h5 mb-0">' + esc(team.teamName) + "</h2>" +
      owner +
      '<div class="text-muted small">' + esc(team.leagueName) + "</div></div></div>" +
      '<div class="text-end team-total">' +
      '<div class="fs-4 fw-bold lh-1">' + fmt(team.totals.actual) + "</div>" +
      '<div class="text-muted small">Proj. ' + fmt(team.totals.projected) + "</div>" +
      "</div></div>" +
      '<div class="card-body">' +
      notFound +
      playerTable("Lineup", team.lineup, "No lineup set.", "mt-0") +
      playerTable("Bench", team.bench, "No bench players.", "mt-3") +
      "</div></div></div>"
    );
  }

  function summaryCard(team) {
    var logo = team.logoUrl
      ? '<img src="' + esc(team.logoUrl) + '" alt="" class="team-logo rounded flex-shrink-0">'
      : "";
    var owner = team.owner ? '<div class="text-muted small text-truncate">' + esc(team.owner) + "</div>" : "";

    return (
      '<div class="col-12">' +
      '<div class="card">' +
      '<div class="card-body py-2 px-3 d-flex justify-content-between align-items-center gap-2">' +
      '<div class="d-flex align-items-center gap-2 min-w-0">' +
      logo +
      '<div class="min-w-0">' +
      '<h2 class="h5 mb-0 text-truncate">' + esc(team.teamName) + "</h2>" +
      owner +
      '<div class="text-muted small text-truncate">' + esc(team.leagueName) + "</div>" +
      "</div></div>" +
      '<div class="text-end team-total">' +
      '<div class="fs-4 fw-bold lh-1">' + fmt(team.totals.actual) + "</div>" +
      "</div></div></div></div>"
    );
  }

  var DIVISION_ORDER = ["North", "East", "South", "West"];

  function divisionRank(leagueName) {
    var name = String(leagueName || "");
    for (var i = 0; i < DIVISION_ORDER.length; i++) {
      if (name.indexOf(DIVISION_ORDER[i]) !== -1) return i;
    }
    return DIVISION_ORDER.length;
  }

  function render(data) {
    var summary = document.getElementById("summary");
    var container = document.getElementById("teams");
    var teams = data.teams || [];

    var detailTeams = teams.slice().sort(function (a, b) {
      return divisionRank(a.leagueName) - divisionRank(b.leagueName);
    });

    var summaryTeams = teams.slice().sort(function (a, b) {
      var diff = (b.totals.actual || 0) - (a.totals.actual || 0);
      if (diff !== 0) return diff;
      return divisionRank(a.leagueName) - divisionRank(b.leagueName);
    });

    summary.innerHTML = summaryTeams
      .map(function (team) { return summaryCard(team); })
      .join("");

    container.innerHTML = detailTeams
      .map(function (team) { return teamCard(team); })
      .join("");

    var when = data.generatedAt ? new Date(data.generatedAt) : null;
    var text = when && !isNaN(when)
      ? "Last updated " + when.toLocaleTimeString()
      : "Scores loaded";
    if (data.stale) {
      text += " (showing last known data)";
    }
    document.getElementById("lastUpdated").textContent = text;
  }

  function setRefreshError(on) {
    document.getElementById("refreshError").classList.toggle("d-none", !on);
  }

  function setLoading(on) {
    document.getElementById("refreshSpinner").classList.toggle("invisible", !on);
    document.getElementById("refreshButton").disabled = on;
  }

  function loadCached() {
    try {
      var raw = window.localStorage.getItem(CACHE_KEY);
      if (!raw) return;
      var data = JSON.parse(raw);
      if (data && Array.isArray(data.teams)) {
        render(data);
      }
    } catch (e) {
      // Ignore storage errors or corrupted cache.
    }
  }

  function saveCached(data) {
    try {
      window.localStorage.setItem(CACHE_KEY, JSON.stringify(data));
    } catch (e) {
      // Ignore storage quota / privacy mode errors.
    }
  }

  function refresh() {
    if (inFlight) return Promise.resolve();
    inFlight = true;
    setLoading(true);
    return fetch("/api/finalsScoreboard", {
      headers: { "Accept": "application/json" },
      cache: "no-store",
    })
      .then(function (resp) {
        if (!resp.ok) {
          throw new Error("HTTP " + resp.status);
        }
        return resp.json();
      })
      .then(function (data) {
        render(data);
        saveCached(data);
        setRefreshError(false);
      })
      .catch(function () {
        // Keep whatever is on screen; just warn that it may be stale.
        setRefreshError(true);
      })
      .finally(function () {
        inFlight = false;
        setLoading(false);
      });
  }

  function startTimer() {
    if (timer === null) {
      timer = setInterval(function () {
        if (!document.hidden) {
          refresh();
        }
      }, REFRESH_MS);
    }
  }

  function stopTimer() {
    if (timer !== null) {
      clearInterval(timer);
      timer = null;
    }
  }

  document.getElementById("refreshButton").addEventListener("click", function () {
    refresh();
  });

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      stopTimer();
    } else {
      refresh();
      startTimer();
    }
  });

  loadCached();
  refresh();
  startTimer();
})();
