// CI Healer dashboard — vanilla JS, no frameworks, no external assets.
// Renders ../data/healer-log.json (see SCHEMA.md for the format). The log
// only ever contains real runs; when it is missing or empty this page says
// so plainly instead of inventing entries.
(function () {
  "use strict";

  var LOG_URL = "../data/healer-log.json";

  var els = {
    entries: document.getElementById("stat-entries"),
    prs: document.getElementById("stat-prs"),
    refused: document.getElementById("stat-refused"),
    green: document.getElementById("stat-green"),
    generated: document.getElementById("generated"),
    notice: document.getElementById("notice"),
    tableWrap: document.getElementById("table-wrap"),
    tbody: document.getElementById("entries"),
    empty: document.getElementById("empty"),
    filterClass: document.getElementById("filter-class"),
    filterAction: document.getElementById("filter-action"),
  };

  var allEntries = [];

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // Only link http(s) URLs from the log; anything else renders as text.
  function safeUrl(value) {
    return typeof value === "string" && /^https?:\/\//.test(value)
      ? value
      : null;
  }

  function formatTime(ts) {
    var date = new Date(ts);
    if (isNaN(date.getTime())) return String(ts || "—");
    return date.toLocaleString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function actionLabel(action) {
    return {
      pr_opened: "PR opened",
      refused: "Refused",
      dry_run: "Dry run",
    }[action] || action || "—";
  }

  function outcomeLabel(outcome) {
    return {
      "fix-ci-green": "Fix CI green",
      pending: "Pending",
      "n/a": "n/a",
    }[outcome] || outcome || "n/a";
  }

  function confidenceCell(confidence) {
    var value = Number(confidence);
    if (!isFinite(value)) return '<span class="confidence-value">—</span>';
    var pct = Math.round(Math.min(1, Math.max(0, value)) * 100);
    return (
      '<div class="confidence">' +
      '<div class="confidence-track" role="img" aria-label="Confidence ' +
      pct +
      '%"><div class="confidence-fill" style="width:' +
      pct +
      '%"></div></div>' +
      '<span class="confidence-value">' +
      pct +
      "%</span></div>"
    );
  }

  function rowHtml(entry) {
    var runUrl = safeUrl(entry.run_url);
    var prUrl = safeUrl(entry.pr_url);
    var repo = escapeHtml(entry.repo || "—");
    var repoCell = runUrl
      ? '<a href="' + escapeHtml(runUrl) + '">' + repo + "</a>"
      : repo;
    var prCell = prUrl
      ? '<a href="' + escapeHtml(prUrl) + '">View PR</a>'
      : "—";
    var failureClass = escapeHtml(entry.failure_class || "unknown");
    var action = escapeHtml(entry.action || "");
    var outcome = escapeHtml(entry.outcome || "n/a");

    return (
      "<tr>" +
      '<td class="time">' + escapeHtml(formatTime(entry.ts)) + "</td>" +
      '<td class="repo">' + repoCell + "</td>" +
      '<td><span class="badge class">' + failureClass + "</span></td>" +
      "<td>" + confidenceCell(entry.confidence) + "</td>" +
      '<td class="summary">' + escapeHtml(entry.summary || "—") + "</td>" +
      '<td><span class="badge action-' + action + '">' +
      escapeHtml(actionLabel(entry.action)) +
      "</span></td>" +
      "<td>" + prCell + "</td>" +
      '<td><span class="badge outcome-' + outcome + '">' +
      escapeHtml(outcomeLabel(entry.outcome)) +
      "</span></td>" +
      "</tr>"
    );
  }

  function renderStats(entries) {
    els.entries.textContent = entries.length;
    els.prs.textContent = entries.filter(function (e) {
      return e.action === "pr_opened";
    }).length;
    els.refused.textContent = entries.filter(function (e) {
      return e.action === "refused";
    }).length;
    els.green.textContent = entries.filter(function (e) {
      return e.outcome === "fix-ci-green";
    }).length;
  }

  function render() {
    var classFilter = els.filterClass.value;
    var actionFilter = els.filterAction.value;
    var visible = allEntries.filter(function (entry) {
      return (
        (!classFilter || entry.failure_class === classFilter) &&
        (!actionFilter || entry.action === actionFilter)
      );
    });

    if (allEntries.length === 0) {
      els.tableWrap.hidden = true;
      els.empty.hidden = false;
      els.empty.textContent =
        "No heal attempts logged yet. Entries appear here after real " +
        "CI Healer runs — this dashboard never shows fabricated data.";
      return;
    }
    if (visible.length === 0) {
      els.tableWrap.hidden = true;
      els.empty.hidden = false;
      els.empty.textContent = "No entries match the current filters.";
      return;
    }
    els.empty.hidden = true;
    els.tableWrap.hidden = false;
    els.tbody.innerHTML = visible.map(rowHtml).join("");
  }

  function populateClassFilter(entries) {
    var classes = [];
    entries.forEach(function (entry) {
      if (entry.failure_class && classes.indexOf(entry.failure_class) === -1) {
        classes.push(entry.failure_class);
      }
    });
    classes.sort();
    classes.forEach(function (failureClass) {
      var option = document.createElement("option");
      option.value = failureClass;
      option.textContent = failureClass;
      els.filterClass.appendChild(option);
    });
  }

  function showLoadFailure() {
    renderStats([]);
    els.notice.textContent =
      "Could not load data/healer-log.json. If you opened this page from " +
      "file://, browsers block that fetch — serve the repo root instead, " +
      "e.g. `python3 -m http.server` from the repository root, then open " +
      "/web/. No entries are shown rather than invented ones.";
    els.tableWrap.hidden = true;
    els.empty.hidden = false;
    els.empty.textContent = "Diagnosis log unavailable.";
  }

  els.filterClass.addEventListener("change", render);
  els.filterAction.addEventListener("change", render);

  fetch(LOG_URL)
    .then(function (response) {
      if (!response.ok) throw new Error("HTTP " + response.status);
      return response.json();
    })
    .then(function (log) {
      var entries = log && Array.isArray(log.entries) ? log.entries : [];
      // Newest first; entries without a parseable ts keep log order last.
      allEntries = entries.slice().sort(function (a, b) {
        return String(b.ts || "").localeCompare(String(a.ts || ""));
      });
      if (log && log.generated) {
        els.generated.textContent =
          "Log generated " + formatTime(log.generated);
      }
      renderStats(allEntries);
      populateClassFilter(allEntries);
      render();
    })
    .catch(showLoadFailure);
})();
