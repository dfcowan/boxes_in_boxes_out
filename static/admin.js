(function () {
  "use strict";

  var SLOT_NAMES = ["QB", "RB1", "RB2", "WR1", "WR2", "TE", "FLEX", "OP", "D/ST"];
  var SLOT_POSITIONS = {
    QB: "QB", RB1: "RB", RB2: "RB", WR1: "WR", WR2: "WR",
    TE: "TE", FLEX: "FLEX", OP: "OP", "D/ST": "D/ST",
  };

  var adminData = null;

  function eligibleForSlot(slot, playerPosition) {
    var position = SLOT_POSITIONS[slot];
    if (position === playerPosition) return true;
    if (position === "FLEX" && ["RB", "WR", "TE"].indexOf(playerPosition) !== -1) return true;
    if (position === "OP" && playerPosition !== "D/ST") return true;
    return false;
  }

  function showAlert(type, messages) {
    var el = document.getElementById("adminAlert");
    el.className = "alert alert-" + type;
    el.innerHTML = "";
    (Array.isArray(messages) ? messages : [messages]).forEach(function (msg, i) {
      var div = document.createElement("div");
      div.textContent = msg;
      if (i > 0) div.className = "mt-1";
      el.appendChild(div);
    });
  }

  function hideAlert() {
    document.getElementById("adminAlert").className = "alert d-none";
  }

  function playerLabel(player) {
    return player.name + " (" + player.proTeam + " • " + player.position + ")";
  }

  function findTeam(league, teamId) {
    return league.teams.find(function (t) { return String(t.teamId) === String(teamId); }) || null;
  }

  function disableDuplicateSelections(section) {
    var selects = section.querySelectorAll("select[data-slot]");
    selects.forEach(function (select) {
      var chosenElsewhere = new Set();
      selects.forEach(function (other) {
        if (other !== select && other.value) chosenElsewhere.add(other.value);
      });
      Array.prototype.forEach.call(select.options, function (option) {
        option.disabled = !!option.value && chosenElsewhere.has(option.value);
      });
    });
  }

  function populateSlots(section, league, lineupConfig) {
    var teamSelect = section.querySelector("select[data-team]");
    var team = findTeam(league, teamSelect.value);
    var players = team ? team.players : [];

    section.querySelectorAll("select[data-slot]").forEach(function (select) {
      var slot = select.getAttribute("data-slot");
      var wanted = lineupConfig && lineupConfig[slot] != null ? String(lineupConfig[slot]) : "";
      var previous = select.value || wanted;

      select.innerHTML = "";
      var placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = "— Select player —";
      select.appendChild(placeholder);

      // Keep a previously chosen player selectable even if he is no longer
      // eligible, so the server can tell the user what is wrong.
      var wantedPlayer = players.find(function (p) { return String(p.playerId) === previous; });
      if (wantedPlayer && !eligibleForSlot(slot, wantedPlayer.position)) {
        var opt = document.createElement("option");
        opt.value = String(wantedPlayer.playerId);
        opt.textContent = playerLabel(wantedPlayer) + " (not eligible here)";
        select.appendChild(opt);
      }

      players
        .filter(function (p) { return eligibleForSlot(slot, p.position); })
        .forEach(function (p) {
          var opt = document.createElement("option");
          opt.value = String(p.playerId);
          opt.textContent = playerLabel(p);
          select.appendChild(opt);
        });

      select.value = previous;
    });

    disableDuplicateSelections(section);
  }

  function currentLineup(section) {
    var lineup = {};
    section.querySelectorAll("select[data-slot]").forEach(function (select) {
      lineup[select.getAttribute("data-slot")] = select.value ? Number(select.value) : null;
    });
    return lineup;
  }

  function render(data) {
    adminData = data;
    var container = document.getElementById("adminLeagues");
    container.innerHTML = "";
    var saveButton = document.getElementById("saveButton");

    if (!data.storageLoaded) {
      showAlert(
        "warning",
        "Saved finals settings could not be loaded from JsonStorage" +
          (data.storageError ? " (" + data.storageError + ")" : "") +
          ". Showing the built-in defaults; saving is disabled until storage loads."
      );
      saveButton.disabled = true;
    } else {
      saveButton.disabled = false;
    }

    data.leagues.forEach(function (league) {
      var leagueConfig = (data.config.leagues[String(league.leagueId)] || {});
      var section = document.createElement("section");
      section.className = "card mb-3";
      section.setAttribute("data-league-id", String(league.leagueId));

      var body = document.createElement("div");
      body.className = "card-body";
      section.appendChild(body);

      var heading = document.createElement("h2");
      heading.className = "h5 card-title";
      heading.textContent = league.name + " (" + league.leagueId + ")";
      body.appendChild(heading);

      var teamLabel = document.createElement("label");
      teamLabel.className = "form-label";
      teamLabel.textContent = "Finals team";
      body.appendChild(teamLabel);

      var teamSelect = document.createElement("select");
      teamSelect.className = "form-select mb-3";
      teamSelect.setAttribute("data-team", "");
      league.teams.forEach(function (team) {
        var opt = document.createElement("option");
        opt.value = String(team.teamId);
        opt.textContent = team.teamName + (team.owner ? " (" + team.owner + ")" : "");
        teamSelect.appendChild(opt);
      });
      teamSelect.value = leagueConfig.teamId != null ? String(leagueConfig.teamId) : "";
      body.appendChild(teamSelect);

      SLOT_NAMES.forEach(function (slot) {
        var wrapper = document.createElement("div");
        wrapper.className = "mb-2";
        var label = document.createElement("label");
        label.className = "form-label";
        label.textContent = slot;
        var select = document.createElement("select");
        select.className = "form-select";
        select.setAttribute("data-slot", slot);
        select.setAttribute("aria-label", slot);
        wrapper.appendChild(label);
        wrapper.appendChild(select);
        body.appendChild(wrapper);
      });

      container.appendChild(section);
      populateSlots(section, league, leagueConfig.lineup || {});

      teamSelect.addEventListener("change", function () {
        // Keep a slot's choice only if that player is still eligible on the
        // newly picked team; otherwise start that slot blank.
        var previous = currentLineup(section);
        populateSlots(section, league, {});
        section.querySelectorAll("select[data-slot]").forEach(function (select) {
          var slot = select.getAttribute("data-slot");
          var pid = previous[slot];
          if (pid == null) return;
          var team = findTeam(league, teamSelect.value);
          var player = team && team.players.find(function (p) { return p.playerId === pid; });
          if (player && eligibleForSlot(slot, player.position)) {
            select.value = String(pid);
          }
        });
        disableDuplicateSelections(section);
      });

      section.addEventListener("change", function () {
        disableDuplicateSelections(section);
      });
    });
  }

  function collectConfig() {
    var config = { leagues: {} };
    document.querySelectorAll("section[data-league-id]").forEach(function (section) {
      var leagueId = section.getAttribute("data-league-id");
      var teamSelect = section.querySelector("select[data-team]");
      var lineup = currentLineup(section);
      // Drop blanks so the server reports them as missing slots, not nulls.
      Object.keys(lineup).forEach(function (slot) {
        if (lineup[slot] === null) delete lineup[slot];
      });
      config.leagues[leagueId] = {
        teamId: teamSelect.value ? Number(teamSelect.value) : null,
        lineup: lineup,
      };
    });
    return config;
  }

  function load() {
    return fetch("/api/admin/finals", { headers: { "Accept": "application/json" } })
      .then(function (resp) {
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        return resp.json();
      })
      .then(render)
      .catch(function () {
        showAlert("danger", "Could not load the admin data. Is ESPN reachable? Try reloading the page.");
      });
  }

  function showSaveStatus(type, messages) {
    var el = document.getElementById("saveStatus");
    el.className = "alert alert-" + type + " mb-0 py-2";
    el.innerHTML = "";
    (Array.isArray(messages) ? messages : [messages]).forEach(function (msg, i) {
      var div = document.createElement("div");
      div.textContent = msg;
      if (i > 0) div.className = "mt-1";
      el.appendChild(div);
    });
  }

  function hideSaveStatus() {
    document.getElementById("saveStatus").className = "alert mb-0 py-2 d-none";
  }

  document.getElementById("adminForm").addEventListener("change", function () {
    hideSaveStatus();
  });

  document.getElementById("adminForm").addEventListener("submit", function (event) {
    event.preventDefault();
    var saveButton = document.getElementById("saveButton");
    if (saveButton.disabled) return;
    hideSaveStatus();
    var originalText = saveButton.textContent;
    saveButton.disabled = true;
    saveButton.textContent = "Saving…";

    var config = collectConfig();
    fetch("/api/admin/finals", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify(config),
    })
      .then(function (resp) {
        return resp.json().then(function (data) {
          return { ok: resp.ok, status: resp.status, data: data };
        });
      })
      .then(function (result) {
        if (!result.ok) {
          var messages = result.data.errors && result.data.errors.length
            ? result.data.errors
            : [result.data.error || ("Save failed (HTTP " + result.status + ")")];
          showSaveStatus("danger", messages);
          return;
        }
        showSaveStatus("success", "Finals teams and lineups saved.");
        if (adminData) {
          adminData.config = result.data.config;
          adminData.storageLoaded = true;
        }
      })
      .catch(function () {
        showSaveStatus("danger", "Save failed — the server could not be reached.");
      })
      .finally(function () {
        saveButton.disabled = false;
        saveButton.textContent = originalText;
      });
  });

  load();
})();
