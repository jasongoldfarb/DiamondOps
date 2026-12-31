(() => {
  "use strict";

  const state = {
    scenarioId: "best_case",
    activeStep: "pre",
    activeTab: "overview",
    overview: null,
    seeding: null,
    prevRanks: {},
    optimize: null,
    gridMode: "baseline",
    gridDay: null,
    valSeverity: "all",
    resolve: null,
    isResolving: false,
    selectedPreset: null,
    diffFilter: "all",
    diffGameFilterIds: null,
    diffFilterLabel: "",
  };

  const PRESET_META = {
    minimal_churn: {
      title: "Minimal Churn",
      tagline: "Move only disrupted games; keep everyone else on their original slot.",
    },
    compress_and_extend: {
      title: "Compress & Extend",
      tagline: "Auto-steps pool play (1h 30m → 1h 15m → 1h drop-dead) + 1h lighted curfew; all bracket games stay full length.",
    },
    protect_top_seeds: {
      title: "Protect Top Seeds",
      tagline: "Rebalance remaining slots so top seeds keep core hours & turf fields.",
    },
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(val) {
    if (val === null || val === undefined) return "";
    return String(val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  let toastTimer = null;
  function showToast(msg, isError = false) {
    const el = $("globalToast");
    el.textContent = msg;
    el.style.background = isError ? "#991b1b" : "#0f2438";
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  function extractApiError(data, status) {
    if (data && typeof data.error === "string") return data.error;
    if (data && typeof data.detail === "string") return data.detail;
    if (data && Array.isArray(data.detail) && data.detail.length) {
      return data.detail.map((d) => d.msg || JSON.stringify(d)).join("; ");
    }
    return `HTTP ${status}`;
  }

  async function apiGet(url) {
    const res = await fetch(url);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(extractApiError(data, res.status));
    return data;
  }

  async function apiPost(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(extractApiError(data, res.status));
    return data;
  }

  const ISSUE_CODE_LABELS = {
    CLOSED_FIELD_SCHEDULED: "Closed Field",
    TEAM_DOUBLE_BOOKED: "Team Double-Booked",
    FIELD_DOUBLE_BOOKED: "Field Double-Booked",
    COACH_DOUBLE_BOOKED: "Coach Double-Booked",
    UMPIRE_DOUBLE_BOOKED: "Umpire Double-Booked",
    COACH_TRANSIT_BUFFER: "Tight Coach Transit",
    UMPIRE_TRANSIT_BUFFER: "Tight Umpire Transit",
    STACKED_POOL_IMBALANCE: "Stacked Pools",
    POOL_COLLISION: "Same-Org / Coach in Pool",
    DIVISION_MISMATCH: "Division Mismatch",
    CURFEW_VIOLATION: "Past Field Curfew",
    WITHDRAWN_TEAM_SCHEDULED: "Withdrawn Team Scheduled",
    MISSING_COORDINATES: "Missing Map Coordinates",
    UNKNOWN_REFERENCE: "Missing Reference",
  };

  function formatIssueCode(code) {
    if (!code) return "Issue";
    return ISSUE_CODE_LABELS[code] || String(code).replace(/_/g, " ").toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());
  }

  function formatRound(roundName) {
    return String(roundName || "")
      .replace(/_/g, " ")
      .replace(/\b\w/g, (c) => c.toUpperCase());
  }

  const DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function parseLocalDate(iso) {
    if (!iso || typeof iso !== "string") return null;
    const m = iso.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/);
    if (!m) return null;
    return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4] || 0), Number(m[5] || 0));
  }

  function formatTime12h(hour, minute) {
    const suffix = hour >= 12 ? "PM" : "AM";
    const h12 = hour % 12 === 0 ? 12 : hour % 12;
    const mm = String(minute).padStart(2, "0");
    return `${h12}:${mm} ${suffix}`;
  }

  function formatTimeStr12h(hhmm) {
    if (!hhmm || typeof hhmm !== "string") return "TBD";
    const m = hhmm.match(/^(\d{1,2}):(\d{2})/);
    if (!m) return hhmm;
    return formatTime12h(Number(m[1]), Number(m[2]));
  }

  function formatDirectorDate(dateStr) {
    const dt = parseLocalDate(dateStr);
    if (!dt) return dateStr || "TBD";
    return `${DAY_NAMES[dt.getDay()]}, ${MONTH_NAMES[dt.getMonth()]} ${dt.getDate()}`;
  }

  function formatDirectorDateTime(iso) {
    if (!iso) return "TBD";
    const dt = parseLocalDate(iso);
    if (!dt) return iso;
    if (String(iso).length >= 16) {
      return `${DAY_NAMES[dt.getDay()]}, ${MONTH_NAMES[dt.getMonth()]} ${dt.getDate()} at ${formatTime12h(dt.getHours(), dt.getMinutes())}`;
    }
    return formatDirectorDate(iso);
  }

  function formatTimeShort(iso) {
    return formatDirectorDateTime(iso);
  }

  function switchTab(tabId) {
    state.activeTab = tabId;
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      const active = btn.dataset.tab === tabId;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabId}`);
    });
    if (tabId === "seeding" && !state.seeding) {
      fetchSeeding(false);
    }
    if (tabId === "optimizer") {
      renderOptimizerTab();
    }
    if (
      tabId === "resolver" &&
      state.overview &&
      (state.overview.kpis.closed_fields > 0 || state.overview.kpis.withdrawn_teams > 0) &&
      (!state.resolve || state.resolve.scenario_id !== state.scenarioId) &&
      !state.isResolving
    ) {
      runResolveAll();
    }
  }

  function updateTournamentHeader(ov) {
    const pill = $("tournamentContextPill");
    if (!pill || !ov) return;
    if (ov.scenario && ov.scenario.is_legacy) {
      pill.textContent = `Import Audit • ${ov.kpis.total_teams} Teams • ${ov.kpis.total_fields} Fields`;
    } else {
      pill.textContent = `${ov.tournament.name} • ${ov.kpis.total_teams} Teams • ${ov.kpis.total_fields} Fields`;
    }
  }

  const STEP_GUIDES = {
    pre: {
      badge: "Step 1 • Pre-Tournament",
      badgeCls: "badge-info",
      summary: "You're viewing a clean 24-team 15U Omaha tournament before Friday's first pitch.",
      tryThis: "Check field capacity below, or click Optimize Weekend Schedule to generate game times and umpire crews.",
      actionLabel: "Optimize Weekend Schedule",
      nextLabel: "Next: Friday 1:00 PM — Storm Hits →",
      nextStep: "storm",
    },
    storm: {
      badge: "Step 2 • Friday 1:00 PM",
      badgeCls: "badge-warning",
      summary: "A morning thunderstorm delay just hit and grass Fields 4 & 6 are flooded.",
      tryThis: "Review lost capacity (90 → 60 slots) and click Re-route games → on a flooded field card, or compare all 3 recovery plans.",
      actionLabel: "Compare 3 Recovery Plans",
      nextLabel: "Next: Sunday Morning — Optimize Finals →",
      nextStep: "finals",
    },
    finals: {
      badge: "Step 3 • Sunday Morning",
      badgeCls: "badge-success",
      summary: "Bracket teams and their hotel or local origins are locked—Sunday's elimination games are optimized for earned seeds.",
      tryThis: "Toggle Before (Baseline) vs. After (Optimized) in the schedule grid to see top seeds on turf championship fields.",
      actionLabel: null,
      nextLabel: "Restart Weekend (Step 1) ↺",
      nextStep: "pre",
    },
    custom_dropouts: {
      badge: "Bonus • Withdrawals",
      badgeCls: "badge-warning",
      summary: "Four teams withdrew Friday evening, leaving an asymmetric Pool B, forfeits, and a cancelled game.",
      tryThis: "Click Compare All 3 Presets to re-balance open slots, or inspect Pool B in Standings & Bracket.",
      actionLabel: null,
      nextLabel: "Back to Friday Storm (Step 2) →",
      nextStep: "storm",
    },
    custom_import: {
      badge: "Import Audit • 84 Teams",
      badgeCls: "badge-danger",
      summary: "You're auditing a broken 84-team 12U/14U schedule import (Team 45 double-booked, stacked Pool A vs Pool N, mixed divisions).",
      tryThis: "Expand a field alert card or filter Errors vs. Warnings to see what DiamondOps catches before first pitch.",
      actionLabel: null,
      nextLabel: "Back to Clean 15U Tournament →",
      nextStep: "pre",
    },
  };

  function renderContextGuideBar() {
    const bar = $("contextGuideBar");
    if (!bar) return;
    const guide = STEP_GUIDES[state.activeStep] || STEP_GUIDES.pre;

    document.querySelectorAll(".story-card").forEach((c) => {
      c.classList.toggle("active", c.dataset.step === state.activeStep);
    });

    bar.innerHTML = `
      <div class="context-guide-copy">
        <div class="context-guide-headline">
          <span class="badge ${guide.badgeCls}">${escapeHtml(guide.badge)}</span>
          <span>${escapeHtml(guide.summary)}</span>
        </div>
        <div class="context-guide-try"><strong>Try this:</strong> ${escapeHtml(guide.tryThis)}</div>
      </div>
      <div class="context-guide-actions">
        ${guide.actionLabel ? `<button id="guidePrimaryActionBtn" type="button" class="btn btn-primary btn-sm">${escapeHtml(guide.actionLabel)}</button>` : ""}
        <button id="guideNextStepBtn" type="button" class="btn btn-outline btn-sm">${escapeHtml(guide.nextLabel)}</button>
      </div>
    `;

    const actionBtn = $("guidePrimaryActionBtn");
    if (actionBtn) {
      actionBtn.addEventListener("click", async () => {
        if (state.activeStep === "pre") {
          switchTab("optimizer");
          $("optStageSelect").value = "1";
          $("optAssignUmpires").checked = true;
          await runOptimize();
        } else if (state.activeStep === "storm") {
          switchTab("resolver");
          await runResolveAll();
        }
      });
    }

    const nextBtn = $("guideNextStepBtn");
    if (nextBtn) {
      nextBtn.addEventListener("click", () => selectStep(guide.nextStep));
    }
  }

  async function loadScenario(
    scenarioId,
    {
      guarantee = null,
      bracketSize = null,
      bracketFormat = null,
      fieldsOverride = null,
      extraHours = null,
      preserveResults = false,
    } = {}
  ) {
    state.scenarioId = scenarioId;
    if (!preserveResults) {
      state.seeding = null;
      state.prevRanks = {};
      state.optimize = null;
      state.resolve = null;
      state.selectedPreset = null;
      state.gridMode = "baseline";
      state.gridDay = null;
      state.diffGameFilterIds = null;
      state.diffFilterLabel = "";
    }

    const params = new URLSearchParams({ scenario: scenarioId });
    if (guarantee !== null) params.set("guarantee", String(guarantee));
    if (bracketFormat !== null) params.set("bracket_format", String(bracketFormat));
    if (bracketSize !== null) params.set("bracket_size", String(bracketSize));
    if (fieldsOverride !== null) params.set("fields_override", String(fieldsOverride));
    if (extraHours !== null && Number(extraHours) > 0) params.set("extra_hours", String(extraHours));

    try {
      const data = await apiGet(`/api/overview?${params.toString()}`);
      state.overview = data;
      updateTournamentHeader(data);
      const pathEl = $("engineDatasetPath");
      if (pathEl && data.scenario) pathEl.textContent = data.scenario.path;
      renderOverview();
      renderResolverControls();
      renderOptimizerTab();
      if (!preserveResults) {
        renderPresetCards();
        renderDiffTable();
      }
      if (state.activeTab === "seeding") {
        await fetchSeeding(false);
      }
    } catch (err) {
      showToast(`Failed to load scenario: ${err.message}`, true);
    }
  }

  /* ================= TAB 1: OVERVIEW ================= */
  function renderOverview() {
    const ov = state.overview;
    if (!ov) return;
    const k = ov.kpis;
    const t = ov.tournament;

    // Context banner
    const banner = $("scenarioBanner");
    const inc = ov.incident_summary;
    if (ov.scenario.is_legacy) {
      banner.className = "context-banner danger";
      banner.innerHTML = `<div class="incident-header"><strong>Read-Only Legacy Fixture</strong><span class="incident-meta" title="${escapeHtml(ov.scenario.path)}">External sample data</span></div><div class="incident-note">Raw external tournament data intentionally kept untouched to prove DiamondOps catches stacked pools, double-booked teams/fields, and mixed 12U/14U bracket placeholders automatically.</div>`;
    } else if (inc && inc.type === "weather") {
      banner.className = "context-banner warning";
      const closedCount = (inc.closed_fields || []).length;
      const gWord = inc.affected_games === 1 ? "game" : "games";
      const tWord = inc.affected_teams === 1 ? "team" : "teams";
      const uWord = inc.affected_umpire_crews === 1 ? "umpire crew" : "umpire crews";
      const fWord = closedCount === 1 ? "field closed" : "fields closed";
      const tbdNote = inc.tbd_games > 0 ? ` <span class="impact-pill" title="Games with TBD bracket/pool placeholders">+${inc.tbd_games} TBD slot${inc.tbd_games === 1 ? "" : "s"}</span>` : "";
      banner.innerHTML = `
        <div class="incident-header">
          <strong title="Incident ID: ${escapeHtml(inc.incident_id || "N/A")}">Active Weather Incident</strong>
          <span class="incident-meta">Reported ${escapeHtml(formatDirectorDateTime(inc.reported_at))}</span>
        </div>
        <div class="incident-note">${escapeHtml(inc.note)} Open <strong>Live Disruptions</strong> to compare recovery options.</div>
        <div class="impact-pills">
          <span class="impact-pill">Affected: ${inc.affected_games} ${gWord}</span>
          <span class="impact-pill">${inc.affected_teams} ${tWord}</span>
          <span class="impact-pill">${inc.affected_umpire_crews} ${uWord}</span>
          ${closedCount > 0 ? `<span class="impact-pill">${closedCount} ${fWord}</span>` : ""}
          ${inc.weather_delay_minutes > 0 ? `<span class="impact-pill">${inc.weather_delay_minutes}m lightning hold</span>` : ""}
          ${tbdNote}
        </div>`;
    } else if (inc && inc.type === "dropout") {
      banner.className = "context-banner warning";
      banner.innerHTML = `
        <div class="incident-header">
          <strong title="Report ID: ${escapeHtml(inc.incident_id || "N/A")}">Withdrawals Reported</strong>
          <span class="incident-meta">Updated ${escapeHtml(formatDirectorDateTime(inc.reported_at))}</span>
        </div>
        <div class="impact-pills" style="margin-top:6px">
          <span class="impact-pill">Affected: ${inc.withdrawn_teams} withdrawn teams</span>
          <span class="impact-pill">${inc.affected_teams} opponent teams</span>
          <span class="impact-pill">${inc.forfeit_games} forfeits</span>
          <span class="impact-pill">${inc.cancelled_games} cancelled</span>
        </div>`;
    } else {
      banner.className = "context-banner hidden";
    }

    const teamSubParts = [];
    if (k.withdrawn_teams > 0) teamSubParts.push(`${k.withdrawn_teams} withdrawn`);
    if (k.local_teams > 0) {
      teamSubParts.push(`${k.hotel_teams} hotel • ${k.local_teams} local`);
    } else if (!teamSubParts.length) {
      teamSubParts.push("All active");
    }

    const kpiCards = [
      {
        label: "Teams",
        value: `${k.active_teams}/${k.total_teams}`,
        sub: teamSubParts.join(" • "),
        tone: k.withdrawn_teams > 0 ? "tone-warn" : "tone-good",
      },
      {
        label: "Fields Open",
        value: `${k.open_fields}/${k.total_fields}`,
        sub: k.closed_fields > 0 ? `${k.closed_fields} closed/flooded` : "All playable",
        tone: k.closed_fields > 0 ? "tone-warn" : "tone-good",
      },
      {
        label: "Games",
        value: `${k.total_games}`,
        sub: `${t.dates.length} day(s) • ${t.divisions.join(", ")}`,
        tone: "tone-info",
      },
      {
        label: "Action Needed",
        value: `${k.error_count}`,
        sub:
          k.error_count === 0 && k.warning_count === 0
            ? "Schedule clean"
            : k.error_count === 0
            ? `${k.warning_count} ${k.warning_count === 1 ? "advisory" : "advisories"}`
            : k.closed_fields > 0 && ov.incident_summary && ov.incident_summary.type === "weather"
            ? `${ov.incident_summary.affected_games} games on closed fields`
            : `${k.error_count} ${k.error_count === 1 ? "conflict" : "conflicts"} • ${k.warning_count} ${k.warning_count === 1 ? "advisory" : "advisories"}`,
        tone: k.error_count > 0 ? "tone-bad" : "tone-good",
      },
      {
        label: "Pool Balance",
        value: k.is_balanced ? "Balanced" : "Stacked",
        sub: `Spread: ${ov.pool_audit.seed_spread.toFixed(1)}`,
        tone: k.is_balanced ? "tone-good" : "tone-bad",
      },
      {
        label: "Capacity Util.",
        value: `${k.utilization.toFixed(1)}%`,
        sub: `Risk: ${k.risk}`,
        tone: k.risk === "CRITICAL" ? "tone-bad" : k.risk === "HIGH" || k.risk === "MEDIUM" ? "tone-warn" : "tone-good",
      },
      {
        label: "Avg Drive",
        value: k.has_travel_matrix ? `${k.overall_avg_travel_min.toFixed(1)}m` : "N/A",
        sub: k.has_travel_matrix ? `Top-seed: ${k.top_seed_avg_travel_min.toFixed(1)}m (hotel/local)` : "No travel matrix",
        tone: "tone-info",
      },
      {
        label: "Umpires",
        value: `${k.umpires_count}`,
        sub: k.umpires_count > 0 ? "Certified pool ready" : "Unstaffed baseline",
        tone: k.umpires_count > 0 ? "tone-good" : "tone-warn",
      },
    ];

    $("overviewKpis").innerHTML = kpiCards
      .map(
        (c) =>
          `<div class="kpi-card ${c.tone}">
            <div class="kpi-label">${escapeHtml(c.label)}</div>
            <div class="kpi-value">${escapeHtml(c.value)}</div>
            <div class="kpi-sub">${escapeHtml(c.sub)}</div>
          </div>`
      )
      .join("");

    renderValidationList();
    renderPoolAudit();
    renderCapacity();
  }

  async function rerouteFromGroup(group) {
    state.diffGameFilterIds = new Set(group.game_ids || []);
    const gWord = group.affected_game_count === 1 ? "game" : "games";
    state.diffFilterLabel = `${group.short_field_name} (${group.affected_game_count} ${gWord})`;
    state.diffFilter = "all";
    document.querySelectorAll("#diffFilterPills .pill-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.diff === "all");
    });
    switchTab("resolver");
    if (!state.resolve || state.resolve.scenario_id !== state.scenarioId) {
      await runResolveAll();
    } else {
      renderDiffTable();
    }
    showToast(`Filtered Re-Solver diffs to ${state.diffFilterLabel}`);
  }

  function renderValidationList() {
    const val = state.overview.validation;
    $("validationSummary").textContent = `${val.error_count} must-fix ${val.error_count === 1 ? "issue" : "issues"}, ${val.warning_count} ${val.warning_count === 1 ? "advisory" : "advisories"} across ${state.overview.tournament.name}`;

    $("validationCodeChips").innerHTML = Object.entries(val.code_counts)
      .map(([code, cnt]) => `<span class="code-chip" title="${escapeHtml(code)}">${escapeHtml(formatIssueCode(code))}: ${cnt}</span>`)
      .join("");

    const groups = (val.field_groups || []).filter(
      (g) => state.valSeverity === "all" || g.severity === state.valSeverity
    );
    const others = (val.other_issues || []).filter(
      (i) => state.valSeverity === "all" || i.severity === state.valSeverity
    );

    const listEl = $("validationList");
    if (!groups.length && !others.length) {
      const emptyMsg =
        state.valSeverity === "all"
          ? "No schedule conflicts found — ready for first pitch!"
          : state.valSeverity === "error"
          ? "No must-fix issues found."
          : "No advisories found.";
      listEl.innerHTML = `<div class="alert-item clean">${escapeHtml(emptyMsg)}</div>`;
      return;
    }

    const groupHtml = groups
      .map((g, idx) => {
        const metaParts = [];
        if (g.affected_team_count > 0) {
          metaParts.push(`${g.affected_team_count} ${g.affected_team_count === 1 ? "team" : "teams"}`);
        }
        if (g.affected_umpire_count > 0) {
          metaParts.push(`${g.affected_umpire_count} ${g.affected_umpire_count === 1 ? "umpire crew" : "umpire crews"}`);
        }
        const itemsHtml = (g.items || [])
          .slice(0, 20)
          .map(
            (item) =>
              `<li><span><strong>#${item.game_id}</strong> • ${escapeHtml(item.team1_name)} vs ${escapeHtml(item.team2_name)}</span><span class="muted">${escapeHtml(item.start_time ? formatDirectorDateTime(item.start_time) : "TBD")}</span></li>`
          )
          .join("");
        const rerouteBtn = g.reroutable
          ? `<button type="button" class="btn btn-secondary reroute-btn" data-group-idx="${idx}">Re-route games →</button>`
          : "";
        return `<div class="field-group-card ${escapeHtml(g.severity)}">
          <div class="field-group-top">
            <div>
              <div class="field-group-headline">${escapeHtml(g.headline)}</div>
              <div class="field-group-sub">${escapeHtml(metaParts.join(" • ") || g.field_status_label)}</div>
            </div>
            ${rerouteBtn}
          </div>
          ${itemsHtml ? `<details class="group-details"><summary>View ${g.items.length} affected ${g.items.length === 1 ? "game" : "games"}</summary><ul class="group-game-list">${itemsHtml}</ul></details>` : ""}
        </div>`;
      })
      .join("");

    const cappedOthers = others.slice(0, 40);
    const otherHtml =
      cappedOthers
        .map(
          (i) =>
            `<div class="alert-item ${escapeHtml(i.severity)}">
              <span class="alert-code" title="${escapeHtml(i.code)}">${i.severity === "error" ? "MUST FIX" : "ADVISORY"} • ${escapeHtml(formatIssueCode(i.code))}</span>
              <span>${escapeHtml(i.message)}</span>
            </div>`
        )
        .join("") +
      (others.length > cappedOthers.length
        ? `<div class="alert-item">Showing first ${cappedOthers.length} of ${others.length} additional alerts.</div>`
        : "");

    listEl.innerHTML = groupHtml + otherHtml;
    listEl.querySelectorAll(".reroute-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const g = groups[Number(btn.dataset.groupIdx)];
        if (g) rerouteFromGroup(g);
      });
    });
  }

  function renderPoolAudit() {
    const pa = state.overview.pool_audit;
    const badge = $("poolBalanceBadge");
    badge.className = `badge ${pa.is_balanced ? "badge-success" : "badge-danger"}`;
    badge.textContent = pa.is_balanced ? `Balanced (spread ${pa.seed_spread})` : `Stacked (spread ${pa.seed_spread})`;

    const entries = Object.entries(pa.pool_mean_seeds);
    const maxMean = Math.max(1, ...entries.map(([, v]) => v));
    $("poolBalanceBars").innerHTML = entries
      .map(([pool, mean]) => {
        const pct = Math.min(100, (mean / maxMean) * 100);
        const count = pa.pool_counts[pool] || 0;
        return `<div class="pool-bar-row">
          <strong>Pool ${escapeHtml(pool)} (${count})</strong>
          <div class="pool-bar-track"><div class="pool-bar-fill ${pa.is_balanced ? "" : "imbalanced"}" style="width:${pct.toFixed(1)}%"></div></div>
          <span title="Mean pre-seed (μ = ${Number(mean).toFixed(1)})">Avg seed: ${Number(mean).toFixed(1)}</span>
        </div>`;
      })
      .join("");

    const colItems = [];
    for (const [pool, list] of Object.entries(pa.org_collisions || {})) {
      list.forEach((c) => colItems.push(`Pool ${pool} org collision: ${c.name}`));
    }
    for (const [pool, list] of Object.entries(pa.coach_collisions || {})) {
      list.forEach((c) => colItems.push(`Pool ${pool} coach collision: ${c.name}`));
    }
    $("poolCollisionsBox").innerHTML = colItems.length
      ? `<strong>Collisions:</strong> ${colItems.slice(0, 8).map(escapeHtml).join(" • ")}`
      : `<span class="delta-good">Zero organization or head-coach collisions inside any pool.</span>`;
  }

  function syncCapacityControls(cap) {
    const gSel = $("capGuaranteeSelect");
    const gVal = String(cap.effective_guarantee);
    if (!Array.from(gSel.options).some((o) => o.value === gVal)) {
      const opt = document.createElement("option");
      opt.value = gVal;
      opt.textContent = `${gVal} games`;
      gSel.appendChild(opt);
    }
    gSel.value = gVal;

    const fSel = $("capBracketFormatSelect");
    const customWrap = $("capCustomBracketWrap");
    if (cap.effective_bracket_format === "all_teams") {
      fSel.value = "all_teams";
      customWrap.classList.add("hidden");
    } else if (cap.effective_bracket_size === 8) {
      fSel.value = "top_8";
      customWrap.classList.add("hidden");
    } else if (cap.effective_bracket_size === 16) {
      fSel.value = "top_16";
      customWrap.classList.add("hidden");
    } else {
      fSel.value = "top_n";
      customWrap.classList.remove("hidden");
      $("capBracketInput").value = cap.effective_bracket_size;
    }

    const fInput = $("capFieldsInput");
    if (fInput) fInput.value = cap.effective_fields ?? state.overview.kpis.open_fields;
    const hSel = $("capExtraHoursSelect");
    if (hSel) hSel.value = String(cap.effective_extra_hours || 0);
    const resetBtn = $("capResetBtn");
    if (resetBtn) {
      const isModified =
        (cap.effective_fields !== undefined && cap.effective_fields !== cap.default_open_fields) ||
        (cap.effective_extra_hours || 0) > 0;
      resetBtn.classList.toggle("hidden", !isModified);
    }
  }

  function renderCapacity() {
    const cap = state.overview.capacity;
    const h = cap.health_report;
    const si = cap.storm_impact;
    syncCapacityControls(cap);

    const fmtLabel =
      cap.effective_bracket_format === "all_teams"
        ? "All-team Single Elim"
        : `Top ${cap.effective_bracket_size} Single Elim`;

    if (si) {
      const b = si.before;
      const a = si.after;
      const d = si.delta;
      const bRiskCls = b.risk === "CRITICAL" ? "badge-danger" : b.risk === "HIGH" || b.risk === "MEDIUM" ? "badge-warning" : "badge-success";
      const aRiskCls = a.risk === "CRITICAL" ? "badge-danger" : a.risk === "HIGH" || a.risk === "MEDIUM" ? "badge-warning" : "badge-success";
      const lossParts = [];
      if (d.flooded_field_slots_lost > 0) lossParts.push(`-${d.flooded_field_slots_lost} closed fields`);
      if (d.elapsed_slots > 0) lossParts.push(`-${d.elapsed_slots} elapsed`);
      if (d.delay_slots_lost > 0) lossParts.push(`-${d.delay_slots_lost} weather delay`);
      const lossBreakdown = lossParts.length ? ` (${lossParts.join(", ")})` : "";
      const spareTxt = a.spare_slots >= 0 ? `${a.spare_slots} spare` : `${Math.abs(a.spare_slots)} short`;

      $("capacitySummary").innerHTML = `
        <div class="storm-cap-grid">
          <div class="storm-cap-box">
            <div class="storm-cap-title"><span>Before Storm (${escapeHtml(fmtLabel)})</span><span class="badge ${bRiskCls}">${escapeHtml(b.risk)}</span></div>
            <div class="storm-cap-main">${b.original_slots} original slots</div>
            <div class="storm-cap-sub">${h.pool_games} pool + ${h.bracket_games} bracket = <strong>${b.games_required} games</strong> • ${b.utilization}% util • ${b.spare_slots} spare</div>
          </div>
          <div class="storm-cap-box after ${a.risk === "CRITICAL" ? "critical" : ""}">
            <div class="storm-cap-title"><span>After Storm (Remaining)</span><span class="badge ${aRiskCls}">${escapeHtml(a.risk)}</span></div>
            <div class="storm-cap-main">${a.remaining_slots} remaining slots <span class="delta-bad">(-${d.slots_lost})</span></div>
            <div class="storm-cap-sub">${a.remaining_games} games left (${a.completed_games} completed) • ${a.utilization}% util • ${spareTxt} • ${a.game_length}m games${escapeHtml(lossBreakdown)}</div>
          </div>
        </div>
      `;
    } else {
      const riskClass = h.risk === "CRITICAL" ? "badge-danger" : h.risk === "HIGH" || h.risk === "MEDIUM" ? "badge-warning" : "badge-success";
      const recs = (h.recommendations || []).length
        ? `<ul class="cap-recs">${h.recommendations.map((r) => `<li>${escapeHtml(r)}</li>`).join("")}</ul>`
        : `<span class="delta-good">Healthy slot buffer (${h.remaining_slots} spare slots).</span>`;

      const expandSafe = cap.room_to_expand_safe || 0;
      const expandHtml =
        expandSafe > 0
          ? `<span class="expand-banner open">Room to expand: +${expandSafe} more teams safely (up to ${h.recommended_team_cap} at &lt;85% util • max ${h.max_supported_teams})</span>`
          : `<span class="expand-banner tight">At safe registration cap (${h.teams} teams • max ${h.max_supported_teams})</span>`;

      $("capacitySummary").innerHTML = `
        <span class="badge ${riskClass}">Risk: ${escapeHtml(h.risk)} (${h.utilization}%)</span>
        ${expandHtml}
        <span><strong>${h.games_required}</strong> games (${h.pool_games} pool + ${h.bracket_games} bracket • ${escapeHtml(fmtLabel)})</span>
        <span>Rec. length: <strong>${h.game_length}m</strong> + ${h.buffer}m buffer</span>
        <span><strong>${h.available_slots}</strong> slots (${h.slots_per_field_per_day}/field/day on ${cap.effective_fields} fields)</span>
        <div style="width:100%">${recs}</div>
      `;
    }

    const tbody = $("stressTestTable").querySelector("tbody");
    tbody.innerHTML = cap.stress_test
      .map((row) => {
        const isCur = row.teams === h.teams;
        const rCls = row.risk === "CRITICAL" ? "badge-danger" : row.risk === "HIGH" || row.risk === "MEDIUM" ? "badge-warning" : "badge-success";
        return `<tr class="${isCur ? "current-row" : ""}">
          <td>${row.teams}${isCur ? " (current)" : ""}</td>
          <td>${row.games_required}</td>
          <td>${row.game_length}m</td>
          <td>${row.available_slots}</td>
          <td>${row.utilization}%</td>
          <td><span class="badge ${rCls}">${escapeHtml(row.risk)}</span></td>
          <td>${escapeHtml(row.status)}</td>
        </tr>`;
      })
      .join("");
  }

  function triggerCapacityRecalc() {
    const g = Number($("capGuaranteeSelect").value) || 3;
    const fmtVal = $("capBracketFormatSelect").value;
    const fVal = Number($("capFieldsInput").value) || null;
    const extraH = Number($("capExtraHoursSelect").value) || 0;
    const common = { fieldsOverride: fVal, extraHours: extraH, preserveResults: true };
    if (fmtVal === "all_teams") {
      loadScenario(state.scenarioId, { guarantee: g, bracketFormat: "all_teams", ...common });
    } else if (fmtVal === "top_8") {
      loadScenario(state.scenarioId, { guarantee: g, bracketFormat: "top_n", bracketSize: 8, ...common });
    } else if (fmtVal === "top_16") {
      loadScenario(state.scenarioId, { guarantee: g, bracketFormat: "top_n", bracketSize: 16, ...common });
    } else {
      const br = Number($("capBracketInput").value) || 8;
      loadScenario(state.scenarioId, { guarantee: g, bracketFormat: "top_n", bracketSize: br, ...common });
    }
  }

  /* ================= TAB 2: SEEDING ================= */
  async function fetchSeeding(trackShift = true) {
    const oldRanks = {};
    if (trackShift && state.seeding) {
      for (const s of state.seeding.overall_standings || []) {
        oldRanks[s.team_id] = s.pool_rank;
      }
    }

    const body = {
      scenario_id: state.scenarioId,
      forfeit_policy: $("forfeitPolicySelect").value,
      ranking_metric: $("rankingMetricSelect").value,
      revert_to_head_to_head: $("revertH2hToggle").checked,
      pool_winners_seed_first: $("poolWinnersFirstToggle").checked,
      run_diff_cap: Number($("runDiffCapInput").value) || 8,
    };

    try {
      const data = await apiPost("/api/seed", body);
      state.prevRanks = trackShift ? oldRanks : {};
      state.seeding = data;
      renderSeeding();
    } catch (err) {
      showToast(`Seeding error: ${err.message}`, true);
    }
  }

  function renderSeeding() {
    const data = state.seeding;
    if (!data) return;

    let shifts = 0;
    if (Object.keys(state.prevRanks).length) {
      for (const s of data.overall_standings || []) {
        if (state.prevRanks[s.team_id] !== undefined && state.prevRanks[s.team_id] !== s.pool_rank) {
          shifts += 1;
        }
      }
    }
    const shiftBadge = $("seedDeltaNotice");
    if (shifts > 0) {
      shiftBadge.classList.remove("hidden");
      shiftBadge.textContent = `${shifts} team ranking(s) shifted!`;
    } else {
      shiftBadge.classList.add("hidden");
    }

    const warnBox = $("seedingWarnings");
    const allWarns = [...(data.warnings || []), ...((data.bracket && data.bracket.warnings) || [])];
    if (allWarns.length) {
      warnBox.classList.remove("hidden");
      warnBox.innerHTML = allWarns.map(escapeHtml).join(" • ");
    } else {
      warnBox.classList.add("hidden");
    }

    renderBracketTree(data.bracket);

    const grid = $("poolStandingsGrid");
    const teamMetaById = {};
    if (state.overview && state.overview.teams) {
      state.overview.teams.forEach((t) => {
        teamMetaById[t.id] = t;
      });
    }
    const pools = Object.entries(data.pool_standings || {});
    grid.innerHTML = pools
      .map(([poolName, rows]) => {
        const trs = rows
          .map((s) => {
            const prev = state.prevRanks[s.team_id];
            let shiftHtml = "";
            if (prev !== undefined && prev !== s.pool_rank) {
              const up = s.pool_rank < prev;
              shiftHtml = `<span class="rank-shift ${up ? "rank-up" : "rank-down"}">${up ? "▲" : "▼"}${Math.abs(prev - s.pool_rank)}</span>`;
            }
            const tMeta = teamMetaById[s.team_id];
            const localBadge =
              tMeta && tMeta.is_local
                ? `<span class="local-pill" title="Local commute: ${escapeHtml(tMeta.origin_label || "Local area")}">Local</span>`
                : "";
            const notes = (s.tiebreak_notes || [])
              .map((n) => `<span class="tie-pill">${escapeHtml(n)}</span>`)
              .join("");
            return `<tr>
              <td><strong>#${s.pool_rank}</strong>${shiftHtml}</td>
              <td>
                <strong>${escapeHtml(s.team_name)}</strong>${localBadge}
                ${!s.is_active ? `<span class="badge badge-danger">WD</span>` : ""}
                <div class="muted">Seed #${s.pre_seed}${s.overall_seed ? ` • Bracket #${s.overall_seed}` : ""}</div>
                ${notes ? `<div>${notes}</div>` : ""}
              </td>
              <td>${s.wins}-${s.losses}-${s.ties}</td>
              <td>${data.policy.ranking_metric === "points" ? s.points : s.win_pct.toFixed(3)}</td>
              <td>${s.ra_per_inning.toFixed(2)}</td>
              <td>${s.capped_run_diff >= 0 ? "+" : ""}${s.capped_run_diff}</td>
            </tr>`;
          })
          .join("");

        return `<div class="card pool-card">
          <h3><span>Pool ${escapeHtml(poolName)}</span><span class="badge badge-neutral">${rows.length} teams</span></h3>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Rank</th>
                  <th>Team &amp; Tiebreak Notes</th>
                  <th>W-L-T</th>
                  <th>${data.policy.ranking_metric === "points" ? "Pts" : "Win%"}</th>
                  <th>RA/IP</th>
                  <th>RD (±${data.policy.run_diff_cap})</th>
                </tr>
              </thead>
              <tbody>${trs}</tbody>
            </table>
          </div>
        </div>`;
      })
      .join("");
  }

  function renderBracketTree(bracket) {
    if (!bracket) return;
    $("bracketSizeBadge").textContent = `${bracket.bracket_size}-Team Bracket (${bracket.byes} BYE${bracket.byes === 1 ? "" : "s"})`;
    $("bracketSubtitle").textContent = `Policy: ${state.seeding.policy.forfeit_policy} • ${state.seeding.policy.pool_winners_seed_first ? "Pool winners seeded first" : "Pure record seeding"}`;

    const r1 = bracket.round_one_matchups || [];
    if (!r1.length) {
      $("bracketTree").innerHTML = `<div class="muted">Not enough teams to form a bracket.</div>`;
      return;
    }

    const r1Html = r1
      .map(
        (m) => `<div class="match-card">
          <div class="match-slot">
            <span><span class="seed-num">${m.high_seed}</span>${escapeHtml(m.high_team_name)}</span>
            <span class="muted">Slot ${m.slot}</span>
          </div>
          <div class="match-slot ${m.is_bye ? "bye" : ""}">
            <span>${m.is_bye ? "BYE (auto-advance)" : `<span class="seed-num">${m.low_seed}</span>${escapeHtml(m.low_team_name)}`}</span>
          </div>
        </div>`
      )
      .join("");

    const semiCount = Math.max(1, Math.floor(r1.length / 2));
    const sfHtml = Array.from({ length: semiCount }, (_, idx) => {
      const s1 = idx * 2 + 1;
      const s2 = idx * 2 + 2;
      return `<div class="match-card">
        <div class="match-slot"><span class="muted">Winner of Slot ${s1}</span></div>
        <div class="match-slot"><span class="muted">${r1.length > 1 ? `Winner of Slot ${s2}` : "Finalist"}</span></div>
      </div>`;
    }).join("");

    const champHtml = `<div class="match-card champ">
      <div class="match-slot"><strong>🏆 Championship</strong></div>
      <div class="match-slot"><span class="muted">Winner SF 1 vs Winner SF 2</span></div>
    </div>`;

    $("bracketTree").innerHTML = `
      <div class="bracket-col"><div class="bracket-col-title">${escapeHtml(formatRound(r1[0].round))}</div>${r1Html}</div>
      <div class="bracket-col"><div class="bracket-col-title">Semifinals</div>${sfHtml}</div>
      <div class="bracket-col"><div class="bracket-col-title">Finals</div>${champHtml}</div>
    `;
  }

  /* ================= TAB 3: OPTIMIZER ================= */
  async function runOptimize() {
    const btn = $("runOptimizeBtn");
    const meta = $("optSolveMeta");
    btn.disabled = true;
    btn.textContent = "Optimizing…";
    meta.className = "badge badge-info";
    meta.textContent = "Building schedule…";

    const stage = Number($("optStageSelect").value);
    const assignUmpires = $("optAssignUmpires").checked;

    try {
      const data = await apiPost("/api/optimize", {
        scenario_id: state.scenarioId,
        stage,
        assign_umpires: assignUmpires,
        time_limit_s: 5.0,
      });
      state.optimize = data;
      state.gridMode = "optimized";
      state.gridDay = null;
      renderOptimizerTab();
      showToast(`Schedule optimized (${data.status}) in ${data.solve_seconds.toFixed(2)}s`);
    } catch (err) {
      meta.className = "badge badge-danger";
      meta.textContent = "Optimize failed";
      showToast(`Optimize error: ${err.message}`, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Optimize Schedule";
    }
  }

  function renderOptimizerTab() {
    const ov = state.overview;
    if (!ov) return;
    const opt = state.optimize && state.optimize.scenario_id === state.scenarioId ? state.optimize : null;

    // Segmented button state
    document.querySelectorAll("#gridCompareToggle .seg-btn").forEach((btn) => {
      if (btn.dataset.mode === "optimized") btn.disabled = !opt;
      btn.classList.toggle("active", btn.dataset.mode === (opt ? state.gridMode : "baseline"));
    });

    const meta = $("optSolveMeta");
    if (opt) {
      const stCls = opt.status === "OPTIMAL" || opt.status === "FEASIBLE" ? "badge-success" : "badge-danger";
      meta.className = `badge ${stCls}`;
      meta.textContent = `${opt.status} • ${opt.solve_seconds.toFixed(3)}s (${opt.stage})`;
    } else {
      meta.className = "badge badge-neutral";
      meta.textContent = "Ready to optimize";
    }

    // Impact KPI strip
    const b = opt ? opt.impact_report.baseline : ov.metrics;
    const o = opt ? opt.impact_report.optimized : null;
    const d = opt ? opt.impact_report.deltas : null;
    const ua = opt && opt.diagnostics ? opt.diagnostics.umpire_assignment : null;

    const kpis = [
      {
        label: "Top-Seed Travel",
        value: o ? `${o.top_seed_avg_travel_min.toFixed(1)}m` : `${b.top_seed_avg_travel_min.toFixed(1)}m`,
        sub: o ? `was ${b.top_seed_avg_travel_min.toFixed(1)}m (${d.top_seed_travel_savings_pct > 0 ? "-" : ""}${Math.abs(d.top_seed_travel_savings_pct)}%)` : "Baseline avg",
        tone: o && o.top_seed_avg_travel_min <= b.top_seed_avg_travel_min ? "tone-good" : "tone-info",
      },
      {
        label: "Overall Travel",
        value: o ? `${o.overall_avg_travel_min.toFixed(1)}m` : `${b.overall_avg_travel_min.toFixed(1)}m`,
        sub: o ? `was ${b.overall_avg_travel_min.toFixed(1)}m (${d.travel_savings_pct >= 0 ? "-" : "+"}${Math.abs(d.travel_savings_pct)}%)` : "Baseline avg",
        tone: "tone-info",
      },
      {
        label: "Top-Seed Core Hours",
        value: o ? `${o.top_seed_prime_time_pct.toFixed(1)}%` : `${b.top_seed_prime_time_pct.toFixed(1)}%`,
        sub: o ? `was ${b.top_seed_prime_time_pct.toFixed(1)}% (${d.top_seed_prime_time_gain_pts >= 0 ? "+" : ""}${d.top_seed_prime_time_gain_pts} pts)` : "10 AM – 6 PM",
        tone: o && d.top_seed_prime_time_gain_pts >= 0 ? "tone-good" : "tone-info",
      },
      {
        label: "Top-Seed Turf %",
        value: o ? `${o.top_seed_turf_pct.toFixed(1)}%` : `${b.top_seed_turf_pct.toFixed(1)}%`,
        sub: o ? `was ${b.top_seed_turf_pct.toFixed(1)}% (${d.top_seed_turf_gain_pts >= 0 ? "+" : ""}${d.top_seed_turf_gain_pts} pts)` : "Premier surface",
        tone: "tone-good",
      },
      {
        label: "Dead Gaps (>3h)",
        value: o ? `${o.dead_gap_count}` : `${b.dead_gap_count}`,
        sub: o ? `was ${b.dead_gap_count} (${d.dead_gap_delta >= 0 ? "+" : ""}${d.dead_gap_delta})` : "Long idle waits",
        tone: o && o.dead_gap_count <= b.dead_gap_count ? "tone-good" : "tone-warn",
      },
      {
        label: "Early/Late (Top)",
        value: o ? `${o.top_seed_early_or_late_games}` : `${b.top_seed_early_or_late_games}`,
        sub: o ? `was ${b.top_seed_early_or_late_games}` : "8AM or late",
        tone: o && o.top_seed_early_or_late_games <= b.top_seed_early_or_late_games ? "tone-good" : "tone-info",
      },
      {
        label: "Schedule Conflicts",
        value: o ? `${o.validator_error_count}` : `${b.validator_error_count}`,
        sub: o ? `was ${b.validator_error_count}` : "Hard blockers",
        tone: (o ? o.validator_error_count : b.validator_error_count) === 0 ? "tone-good" : "tone-bad",
      },
      {
        label: "Umpire Triads",
        value: ua ? `${ua.assigned_slots}/${ua.required_slots}` : `${ov.umpires.length} ump.`,
        sub: ua ? `Home complex: ${ua.home_complex_rate}%` : "Enable to assign",
        tone: ua ? "tone-good" : "tone-info",
      },
    ];

    $("optImpactKpis").innerHTML = kpis
      .map(
        (c) => `<div class="kpi-card ${c.tone}">
          <div class="kpi-label">${escapeHtml(c.label)}</div>
          <div class="kpi-value">${escapeHtml(c.value)}</div>
          <div class="kpi-sub">${escapeHtml(c.sub)}</div>
        </div>`
      )
      .join("");

    const warnBox = $("optWarningsBox");
    const groups = (opt && opt.warning_groups) || [];
    if (groups.length) {
      warnBox.classList.remove("hidden");
      const pills = groups
        .map((g) => {
          const cls = g.severity === "warning" ? "badge-warning" : "badge-info";
          return `<span class="badge ${cls}">${g.count} ${escapeHtml(g.title)}</span>`;
        })
        .join("");
      const detailsHtml = groups
        .map(
          (g) => `<details class="tradeoff-group ${escapeHtml(g.severity)}" ${g.default_expanded ? "open" : ""}>
            <summary>
              <span>${escapeHtml(g.title)} <span class="muted">— ${escapeHtml(g.subtitle)}</span></span>
              <span class="badge ${g.severity === "warning" ? "badge-warning" : "badge-info"}">${g.count}</span>
            </summary>
            <ul class="tradeoff-list">${g.items.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ul>
          </details>`
        )
        .join("");
      warnBox.innerHTML = `
        <div class="tradeoffs-head">
          <div>
            <h3>Schedule Tradeoffs</h3>
            <p class="muted">Real-world compromises when balancing core hours (10 AM–6 PM), drive distance (hotel or local area), and turf availability.</p>
          </div>
          <div class="tradeoff-pills">${pills}</div>
        </div>
        ${detailsHtml}
      `;
    } else if (opt && opt.soft_warnings && opt.soft_warnings.length) {
      warnBox.classList.remove("hidden");
      warnBox.innerHTML = opt.soft_warnings.map(escapeHtml).join("<br>");
    } else {
      warnBox.classList.add("hidden");
    }

    const scheduleRows = opt && state.gridMode === "optimized" ? opt.optimized_schedule : ov.schedule;
    const baselineRows = opt && state.gridMode === "optimized" ? opt.baseline_schedule : null;
    $("scheduleGridSubtitle").textContent =
      opt && state.gridMode === "optimized"
        ? `Showing AFTER (Optimized) schedule • ${scheduleRows.length} games`
        : `Showing BEFORE (Baseline) schedule • ${scheduleRows.length} games`;

    renderScheduleGrid(ov.fields, scheduleRows, baselineRows);
  }

  function renderScheduleGrid(fields, games, baselineGames = null) {
    const days = Array.from(new Set(games.map((g) => g.day).filter(Boolean))).sort();
    const baselineById = new Map();
    if (baselineGames) {
      baselineGames.forEach((bg) => baselineById.set(bg.id, bg));
    }

    if (!state.gridDay || (state.gridDay !== "all" && !days.includes(state.gridDay))) {
      if (baselineById.size > 0) {
        const firstMoved = games.find((g) => {
          const bg = baselineById.get(g.id);
          return bg && (bg.field_id !== g.field_id || bg.start_time !== g.start_time);
        });
        state.gridDay = (firstMoved && firstMoved.day) || days[0] || "all";
      } else {
        state.gridDay = days[0] || "all";
      }
    }

    const dayFilterEl = $("scheduleDayFilters");
    dayFilterEl.innerHTML = days
      .map(
        (d) =>
          `<button class="pill-btn ${state.gridDay === d ? "active" : ""}" data-day="${escapeHtml(d)}" type="button">${escapeHtml(formatDirectorDate(d))}</button>`
      )
      .concat([`<button class="pill-btn ${state.gridDay === "all" ? "active" : ""}" data-day="all" type="button">All Days</button>`])
      .join("");
    dayFilterEl.querySelectorAll(".pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.gridDay = btn.dataset.day;
        renderOptimizerTab();
      });
    });

    const visibleDays = state.gridDay === "all" ? days : days.filter((d) => d === state.gridDay);
    const hlTop = $("highlightTopSeedsToggle").checked;

    // Group fields by complex preserving order
    const complexMap = new Map();
    fields.forEach((f) => {
      const cname = f.complex || "Fields";
      if (!complexMap.has(cname)) complexMap.set(cname, []);
      complexMap.get(cname).push(f);
    });
    const orderedFields = [];
    const complexSpans = [];
    for (const [cname, flist] of complexMap.entries()) {
      complexSpans.push({ name: cname, span: flist.length });
      flist.forEach((f) => orderedFields.push(f));
    }

    const wrap = $("scheduleGridContainer");
    if (!visibleDays.length) {
      wrap.innerHTML = `<div class="muted">No scheduled games with timestamps to display.</div>`;
      return;
    }

    wrap.innerHTML = visibleDays
      .map((day) => {
        const dayGames = games.filter((g) => g.day === day && g.field_id !== null && g.time);
        const times = Array.from(new Set(dayGames.map((g) => g.time))).sort();
        const cellMap = new Map();
        dayGames.forEach((g) => {
          const key = `${g.time}|${g.field_id}`;
          if (!cellMap.has(key)) cellMap.set(key, []);
          cellMap.get(key).push(g);
        });

        const complexRow = complexSpans
          .map((c) => `<th colspan="${c.span}" class="complex-banner">${escapeHtml(c.name)}</th>`)
          .join("");

        const fieldRow = orderedFields
          .map((f) => {
            const surfCls = f.surface.toLowerCase() === "turf" ? "mb-turf" : "mb-grass";
            const lightBadge = f.has_lights
              ? `<span class="mini-badge mb-lights">Lights (${f.curfew_hour}:00)</span>`
              : `<span class="mini-badge mb-nolights">No Lights</span>`;
            const statusBadge = !f.is_available
              ? `<span class="mini-badge mb-closed" title="${escapeHtml(f.status)}">${escapeHtml(f.display_status || "Closed")}</span>`
              : "";
            return `<th class="field-head">
              <div class="field-head-name">${escapeHtml(f.name.replace(f.complex + " - ", ""))}</div>
              <div class="field-badges">
                <span class="mini-badge ${surfCls}">${escapeHtml(f.surface)}</span>
                ${lightBadge}${statusBadge}
              </div>
            </th>`;
          })
          .join("");

        const bodyRows = times
          .map((timeStr) => {
            const cells = orderedFields
              .map((f) => {
                const slotGames = cellMap.get(`${timeStr}|${f.id}`) || [];
                const content = slotGames
                  .map((g) => {
                    const bg = baselineById.get(g.id);
                    const moved = Boolean(bg && (bg.field_id !== g.field_id || bg.start_time !== g.start_time));
                    const movedTitle = moved
                      ? `Was ${bg.field_name || "TBD"} at ${bg.time ? formatTimeStr12h(bg.time) : "TBD"}`
                      : "";
                    const cls = [
                      "game-chip",
                      `round-${String(g.round).toLowerCase()}`,
                      `status-${String(g.status).toLowerCase().replace(/\s+/g, "-")}`,
                      hlTop && g.is_top_seed ? "top-seed-hl" : "",
                      moved ? "game-moved" : "",
                    ].join(" ");
                    const umps = (g.umpire_names || [])
                      .map((u) => `<span class="ump-pill">${escapeHtml(u.split(" ").slice(-1)[0])}</span>`)
                      .join("");
                    const star = g.is_top_seed ? "★ " : "";
                    const movedBadge = moved ? `<span class="moved-pill" title="${escapeHtml(movedTitle)}">Moved</span>` : "";
                    return `<div class="${cls}" ${movedTitle ? `title="${escapeHtml(movedTitle)}"` : ""}>
                      <div class="game-chip-top">
                        <span>${star}G${g.id} • ${escapeHtml(formatRound(g.round))}</span>
                        <span>${movedBadge} ${g.duration_minutes}m</span>
                      </div>
                      <div class="game-chip-teams">${escapeHtml(g.team1_name)} vs ${escapeHtml(g.team2_name)}</div>
                      ${g.score ? `<div class="muted">Final: ${escapeHtml(g.score)}</div>` : ""}
                      ${umps ? `<div class="ump-row">${umps}</div>` : ""}
                    </div>`;
                  })
                  .join("");
                return `<td>${content}</td>`;
              })
              .join("");
            return `<tr><td class="time-col">${escapeHtml(formatTimeStr12h(timeStr))}</td>${cells}</tr>`;
          })
          .join("");

        return `<div class="day-section">
          <div class="day-title"><span>${escapeHtml(formatDirectorDate(day))}</span><span>${dayGames.length} scheduled games</span></div>
          <table class="schedule-table">
            <thead>
              <tr><th class="complex-banner" rowspan="2">Time</th>${complexRow}</tr>
              <tr>${fieldRow}</tr>
            </thead>
            <tbody>${bodyRows}</tbody>
          </table>
        </div>`;
      })
      .join("");
  }

  /* ================= TAB 4: RE-SOLVER ================= */
  function updateWithdrawBadge() {
    const badge = $("withdrawCountBadge");
    if (!badge || !state.overview) return;
    const count = document.querySelectorAll(".withdraw-team-chk:checked").length;
    badge.textContent = String(count);
    badge.className = `badge ${count > 0 ? "badge-warning" : "badge-neutral"}`;
  }

  function renderResolverControls() {
    const ov = state.overview;
    if (!ov) return;
    $("resolveNowInput").value = ov.tournament.default_now || "";
    const clockEl = $("resolveClockDisplay");
    if (clockEl) {
      clockEl.textContent = ov.tournament.default_now
        ? formatDirectorDateTime(ov.tournament.default_now)
        : "Not set";
    }
    const incEl = $("resolverIncidentSummary");
    if (incEl) {
      const inc = ov.incident_summary;
      if (inc && inc.type === "weather") {
        incEl.className = "incident-strip";
        incEl.textContent = `Current incident: ${(inc.closed_fields || []).length} flooded field(s) • ${inc.affected_games} games impacted • ${inc.affected_teams} teams • ${inc.affected_umpire_crews} umpire crews. Recovery plans are ready below — adjust delays or closures anytime.`;
      } else if (inc && inc.type === "dropout") {
        incEl.className = "incident-strip";
        incEl.textContent = `Current incident: ${inc.withdrawn_teams} withdrawn teams • ${inc.forfeit_games} forfeits • ${inc.cancelled_games} cancelled. Review recovery plans below.`;
      } else {
        incEl.className = "incident-strip calm";
        incEl.textContent = "No active disruption yet. Move the weather delay slider, close a field, or add team withdrawals, then click Generate 3 Recovery Plans.";
      }
    }
    $("resolveDelaySlider").value = "0";
    $("delayValueLabel").textContent = "0 min";

    $("resolveFieldsList").innerHTML = ov.fields
      .map((f) => {
        const closed = !f.is_available;
        const closedLabel = f.display_status || "Closed";
        return `<label class="chk-item ${closed ? "already-closed" : ""}" title="${escapeHtml(f.status)}">
          <input type="checkbox" class="close-field-chk" value="${f.id}" ${closed ? "checked disabled" : ""}>
          <span><strong>${escapeHtml(f.name)}</strong><br><span class="muted">${escapeHtml(f.surface)} • ${closed ? escapeHtml(closedLabel) : f.has_lights ? "Lights" : "No lights"}</span></span>
        </label>`;
      })
      .join("");

    renderTeamCheckboxes("");
    updateWithdrawBadge();
  }

  function renderTeamCheckboxes(filterText) {
    const ov = state.overview;
    if (!ov) return;
    const q = (filterText || "").trim().toLowerCase();
    const list = ov.teams.filter(
      (t) => !q || t.name.toLowerCase().includes(q) || String(t.seed).includes(q)
    );
    $("resolveTeamsList").innerHTML = list
      .map((t) => {
        const wd = !t.is_active;
        return `<label class="chk-item ${wd ? "already-closed" : ""}">
          <input type="checkbox" class="withdraw-team-chk" value="${t.id}" ${wd ? "checked disabled" : ""}>
          <span>#${t.seed} ${escapeHtml(t.name)}${wd ? " (WD)" : ""}</span>
        </label>`;
      })
      .join("");
    $("resolveTeamsList")
      .querySelectorAll(".withdraw-team-chk")
      .forEach((chk) => chk.addEventListener("change", updateWithdrawBadge));
  }

  async function runResolveAll() {
    if (state.isResolving) return;
    state.isResolving = true;
    const btn = $("runResolveAllBtn");
    btn.disabled = true;
    btn.textContent = "Generating plans…";

    const closedIds = Array.from(document.querySelectorAll(".close-field-chk:checked:not(:disabled)")).map((el) => Number(el.value));
    const wdIds = Array.from(document.querySelectorAll(".withdraw-team-chk:checked:not(:disabled)")).map((el) => Number(el.value));
    const delayMin = Number($("resolveDelaySlider").value) || 0;
    const nowVal = $("resolveNowInput").value.trim() || null;

    try {
      const data = await apiPost("/api/resolve", {
        scenario_id: state.scenarioId,
        now: nowVal,
        preset: "all",
        closed_field_ids: closedIds,
        delay_minutes: delayMin,
        withdrawn_team_ids: wdIds,
        time_limit_s: 5.0,
      });
      state.resolve = data;
      state.selectedPreset = Object.keys(data.presets)[0] || null;
      renderPresetCards();
      renderDiffTable();
      showToast(`Generated ${Object.keys(data.presets).length} recovery plans`);
    } catch (err) {
      showToast(`Recovery error: ${err.message}`, true);
    } finally {
      state.isResolving = false;
      btn.disabled = false;
      btn.textContent = "Generate 3 Recovery Plans";
    }
  }

  function renderPresetCards() {
    const grid = $("presetCardsGrid");
    if (!state.resolve || !state.resolve.presets) {
      grid.innerHTML = "";
      return;
    }

    grid.innerHTML = Object.entries(state.resolve.presets)
      .map(([key, p]) => {
        const meta = PRESET_META[key] || { title: key, tagline: "" };
        const m = p.metrics || {};
        const selected = key === state.selectedPreset;
        const stCls = p.status === "OPTIMAL" || p.status === "FEASIBLE" ? "badge-success" : "badge-danger";
        const errCls = (m.validator_error_count || 0) === 0 ? "delta-good" : "delta-bad";
        const postpCls = (m.postponed_count || 0) === 0 ? "delta-good" : "delta-bad";
        const tierBadge = m.compression_tier
          ? `<div><span class="badge badge-info">${escapeHtml(m.compression_tier)}</span></div>`
          : "";

        return `<div class="preset-card ${selected ? "selected" : ""}">
          <div class="card-head" style="margin-bottom:0">
            <div>
              <h3 style="margin:0;font-size:15px">${escapeHtml(meta.title)}</h3>
              <p class="muted">${escapeHtml(meta.tagline)}</p>
            </div>
            <span class="badge ${stCls}">${escapeHtml(p.status)} • ${p.solve_seconds.toFixed(2)}s</span>
          </div>
          ${tierBadge}
          <div class="preset-metrics">
            <div class="pm-box"><div class="pm-label">Moved</div><div class="pm-val">${m.moved_count ?? 0}</div></div>
            <div class="pm-box"><div class="pm-label">Unchanged</div><div class="pm-val">${m.unaffected_count ?? 0}</div></div>
            <div class="pm-box"><div class="pm-label">Postponed</div><div class="pm-val ${postpCls}">${m.postponed_count ?? 0}</div></div>
            <div class="pm-box"><div class="pm-label">Conflicts Left</div><div class="pm-val ${errCls}">${m.validator_error_count ?? 0}</div></div>
          </div>
          <ul class="preset-summary">${(p.summary || []).slice(0, 4).map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ul>
          <button type="button" class="btn ${selected ? "btn-secondary" : "btn-outline"} view-diff-btn" data-preset="${escapeHtml(key)}">
            ${selected ? "Viewing Changes ✓" : "Inspect Changes"}
          </button>
        </div>`;
      })
      .join("");

    grid.querySelectorAll(".view-diff-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedPreset = btn.dataset.preset;
        renderPresetCards();
        renderDiffTable();
      });
    });
  }

  function renderDiffFilterChip() {
    const chip = $("diffActiveGameFilter");
    if (!chip) return;
    if (state.diffGameFilterIds && state.diffGameFilterIds.size > 0) {
      chip.classList.remove("hidden");
      chip.innerHTML = `<span>Showing: ${escapeHtml(state.diffFilterLabel)}</span><button type="button" id="clearDiffGameFilterBtn" aria-label="Show all games">Show all ✕</button>`;
      const clearBtn = $("clearDiffGameFilterBtn");
      if (clearBtn) {
        clearBtn.addEventListener("click", () => {
          state.diffGameFilterIds = null;
          state.diffFilterLabel = "";
          renderDiffTable();
        });
      }
    } else {
      chip.classList.add("hidden");
      chip.innerHTML = "";
    }
  }

  function renderDiffTable() {
    renderDiffFilterChip();
    const tbody = $("diffTable").querySelector("tbody");
    if (!state.resolve || !state.selectedPreset || !state.resolve.presets[state.selectedPreset]) {
      $("diffTableSubtitle").textContent = `Click "Generate 3 Recovery Plans" to inspect every moved, postponed, or forfeited game.`;
      tbody.innerHTML = `<tr><td colspan="8" class="empty-cell">No recovery plan generated yet. Click <strong>Generate 3 Recovery Plans</strong> above.</td></tr>`;
      return;
    }

    const p = state.resolve.presets[state.selectedPreset];
    const meta = PRESET_META[state.selectedPreset] || { title: state.selectedPreset };
    const diffs = (p.diffs || []).filter((d) => {
      if (state.diffGameFilterIds && state.diffGameFilterIds.size > 0 && !state.diffGameFilterIds.has(d.game_id)) {
        return false;
      }
      if (state.diffFilter === "all") return true;
      const st = String(d.new_status || "").toLowerCase();
      if (state.diffFilter === "moved") return d.old_start !== d.new_start || d.old_field_id !== d.new_field_id;
      if (state.diffFilter === "postponed") return st.includes("postponed");
      if (state.diffFilter === "forfeit") return st === "forfeit";
      if (state.diffFilter === "cancelled") return st === "cancelled";
      return true;
    });

    $("diffTableSubtitle").textContent = `Showing ${diffs.length} game diff(s) for ${meta.title} (as of ${formatDirectorDateTime(state.resolve.now)})`;
    if (!diffs.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="empty-cell">No games match this filter.</td></tr>`;
      return;
    }

    tbody.innerHTML = diffs
      .map((d) => {
        const fieldChg =
          d.old_field_id !== d.new_field_id
            ? `${escapeHtml(d.old_field_name || "TBD")} → <strong>${escapeHtml(d.new_field_name || "TBD")}</strong>`
            : escapeHtml(d.new_field_name || "TBD");
        const timeChg =
          d.old_start !== d.new_start
            ? `${escapeHtml(formatTimeShort(d.old_start))} → <strong>${escapeHtml(formatTimeShort(d.new_start))}</strong>`
            : escapeHtml(formatTimeShort(d.new_start));
        let durTxt = "—";
        if (d.duration_change && d.old_duration && d.new_duration) {
          let label = "";
          if (d.new_duration <= 60) label = " (1h drop-dead)";
          else if (d.new_duration === 75) label = " (1h 15m)";
          else if (d.new_duration === 90) label = " (1h 30m)";
          durTxt = `${d.old_duration}m → <strong>${d.new_duration}m</strong>${label}`;
        } else if (d.new_duration) {
          durTxt = `Full (${d.new_duration}m)`;
        }
        const stCls = String(d.new_status).toLowerCase().includes("postponed")
          ? "badge-warning"
          : String(d.new_status).toLowerCase() === "forfeit" || String(d.new_status).toLowerCase() === "cancelled"
          ? "badge-danger"
          : "badge-info";

        return `<tr>
          <td><strong>G${d.game_id}</strong></td>
          <td>${escapeHtml(formatRound(d.round))}</td>
          <td>${escapeHtml((d.teams_affected || []).join(" vs "))}</td>
          <td>${fieldChg}</td>
          <td>${timeChg}</td>
          <td>${durTxt}</td>
          <td><span class="badge ${stCls}">${escapeHtml(d.new_status)}</span></td>
          <td>${escapeHtml(d.reason)}</td>
        </tr>`;
      })
      .join("");
  }

  /* ================= WEEKEND STEPS ================= */
  async function selectStep(stepKey) {
    state.activeStep = stepKey;
    renderContextGuideBar();

    if (stepKey === "pre") {
      await loadScenario("best_case");
      switchTab("overview");
    } else if (stepKey === "storm") {
      await loadScenario("bad_storms");
      switchTab("overview");
      showToast("Friday storm active — review affected fields or compare recovery plans.");
    } else if (stepKey === "finals") {
      await loadScenario("best_case");
      switchTab("optimizer");
      $("optStageSelect").value = "2";
      $("optAssignUmpires").checked = true;
      await runOptimize();
    }
    renderContextGuideBar();
  }

  /* ================= WIRE UP ================= */
  function bindEvents() {
    document.querySelectorAll(".story-card").forEach((card) => {
      card.addEventListener("click", () => selectStep(card.dataset.step));
    });

    const hideWelcomeBtn = $("hideWelcomeBtn");
    const showWelcomeBtn = $("showWelcomeBtn");
    const welcomeCard = $("welcomeCard");
    if (hideWelcomeBtn && showWelcomeBtn && welcomeCard) {
      hideWelcomeBtn.addEventListener("click", () => {
        welcomeCard.classList.add("hidden");
        showWelcomeBtn.classList.remove("hidden");
      });
      showWelcomeBtn.addEventListener("click", () => {
        welcomeCard.classList.remove("hidden");
        showWelcomeBtn.classList.add("hidden");
      });
    }

    const brokenBtn = $("loadBrokenImportBtn");
    if (brokenBtn) {
      brokenBtn.addEventListener("click", async () => {
        state.activeStep = "custom_import";
        await loadScenario("legacy_messy_baseline");
        switchTab("overview");
        renderContextGuideBar();
        showToast("Loaded broken 84-team schedule import — 358 issues flagged!");
      });
    }

    const dropoutBtn = $("loadDropoutScenarioBtn");
    if (dropoutBtn) {
      dropoutBtn.addEventListener("click", async () => {
        state.activeStep = "custom_dropouts";
        await loadScenario("team_dropouts");
        switchTab("resolver");
        renderContextGuideBar();
        showToast("Loaded 4-team dropout scenario — compare recovery plans or view Pool B.");
      });
    }

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("validationSeverityFilters").querySelectorAll(".pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.valSeverity = btn.dataset.sev;
        $("validationSeverityFilters").querySelectorAll(".pill-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderValidationList();
      });
    });

    $("capRecalcBtn").addEventListener("click", triggerCapacityRecalc);
    $("capGuaranteeSelect").addEventListener("change", triggerCapacityRecalc);
    $("capBracketFormatSelect").addEventListener("change", () => {
      const isCustom = $("capBracketFormatSelect").value === "top_n";
      $("capCustomBracketWrap").classList.toggle("hidden", !isCustom);
      if (!isCustom) triggerCapacityRecalc();
    });
    $("capBracketInput").addEventListener("change", triggerCapacityRecalc);
    $("capFieldsInput").addEventListener("change", triggerCapacityRecalc);
    $("capExtraHoursSelect").addEventListener("change", triggerCapacityRecalc);
    const capResetBtn = $("capResetBtn");
    if (capResetBtn) {
      capResetBtn.addEventListener("click", () => {
        loadScenario(state.scenarioId, { preserveResults: true });
      });
    }

    $("resolveNowInput").addEventListener("input", (e) => {
      const clockEl = $("resolveClockDisplay");
      if (clockEl) {
        clockEl.textContent = e.target.value.trim() ? formatDirectorDateTime(e.target.value.trim()) : "Not set";
      }
    });

    const engineToggle = $("engineDetailsToggle");
    const engineDrawer = $("engineDetailsDrawer");
    if (engineToggle && engineDrawer) {
      engineToggle.addEventListener("click", () => {
        const isHidden = engineDrawer.classList.toggle("hidden");
        engineToggle.setAttribute("aria-expanded", isHidden ? "false" : "true");
        engineToggle.textContent = isHidden ? "About / Engine Details ▾" : "About / Engine Details ▴";
      });
    }

    // Live seeding toggles
    $("applySeedingBtn").addEventListener("click", () => fetchSeeding(true));
    ["forfeitPolicySelect", "rankingMetricSelect", "revertH2hToggle", "poolWinnersFirstToggle", "runDiffCapInput"].forEach((id) => {
      $(id).addEventListener("change", () => fetchSeeding(true));
    });

    // Optimizer
    $("runOptimizeBtn").addEventListener("click", runOptimize);
    document.querySelectorAll("#gridCompareToggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        state.gridMode = btn.dataset.mode;
        renderOptimizerTab();
      });
    });
    $("highlightTopSeedsToggle").addEventListener("change", renderOptimizerTab);

    // Resolver
    $("resolveDelaySlider").addEventListener("input", (e) => {
      $("delayValueLabel").textContent = `${e.target.value} min`;
    });
    $("teamFilterInput").addEventListener("input", (e) => renderTeamCheckboxes(e.target.value));
    $("runResolveAllBtn").addEventListener("click", runResolveAll);

    $("diffFilterPills").querySelectorAll(".pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.diffFilter = btn.dataset.diff;
        $("diffFilterPills").querySelectorAll(".pill-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderDiffTable();
      });
    });
  }

  async function init() {
    bindEvents();
    try {
      const health = await apiGet("/api/health");
      $("apiHealthBadge").classList.toggle("offline", health.status !== "ok");
      await selectStep("pre");
    } catch (err) {
      $("apiHealthBadge").classList.add("offline");
      showToast(`Backend unavailable: ${err.message}`, true);
    }
  }

  init();
})();
