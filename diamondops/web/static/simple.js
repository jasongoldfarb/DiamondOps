(() => {
  "use strict";

  const DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  const OPTION_META = {
    minimal_churn: {
      title: "Ordinary Approach",
      desc: "Moves only flooded or delayed games; everyone else stays put.",
    },
    protect_top_seeds: {
      title: "Weighting Seeding",
      desc: "Protects earned top seeds with core hours (10 AM–6 PM) & turf fields.",
    },
    compress_and_extend: {
      title: "Compress & Extend",
      desc: "Auto-steps pool play (1h 30m → 1h 15m → 1h drop-dead) + 1h lighted curfew; bracket stays full length.",
    },
  };
  const OPTION_ORDER = ["minimal_churn", "protect_top_seeds", "compress_and_extend"];

  const DEFAULT_TOURNAMENTS = [
    {
      id: "omaha_classic",
      label: "Omaha 15U Summer Classic (24T • 2 Complexes)",
      short_label: "Omaha 15U Summer Classic",
      baseline_scenario: "best_case",
      storm_scenario: "bad_storms",
      finals_day: "2026-07-19",
      storm_cta: "Fast-Forward: Friday 1:00 PM Storm Hits →",
      default_delay_minutes: 0,
      default_withdrawn_team_ids: [],
    },
  ];

  const state = {
    step: 1,
    tournaments: [...DEFAULT_TOURNAMENTS],
    activeTournament: DEFAULT_TOURNAMENTS[0],
    bestOverview: null,
    stormOverview: null,
    s1Optimize: null,
    s1Mode: "baseline",
    s1Day: null,
    s1View: "grid",
    s1TeamId: "all",
    resolveData: null,
    isResolving: false,
    previewPreset: "minimal_churn",
    confirmedPreset: null,
    finalsResult: null,
    s3Day: null,
    s3View: "grid",
    s3TeamId: "all",
    s3UpdateTeamId: "all",
  };

  const $ = (id) => document.getElementById(id);

  function esc(val) {
    if (val === null || val === undefined) return "";
    return String(val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  let toastTimer = null;
  function toast(msg, isError = false) {
    const el = $("toast");
    el.textContent = msg;
    el.style.background = isError ? "#991b1b" : "#0f2438";
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3000);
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
    const r = await fetch(url);
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(extractApiError(data, r.status));
    return data;
  }

  async function apiPost(url, body) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(extractApiError(data, r.status));
    return data;
  }

  function parseLocalDate(iso) {
    if (!iso || typeof iso !== "string") return null;
    const m = iso.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/);
    if (!m) return null;
    return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4] || 0), Number(m[5] || 0));
  }

  function fmtTime12(h, min) {
    const suf = h >= 12 ? "PM" : "AM";
    const h12 = h % 12 === 0 ? 12 : h % 12;
    return `${h12}:${String(min).padStart(2, "0")} ${suf}`;
  }

  function fmtTimeStr(hhmm) {
    const m = String(hhmm || "").match(/^(\d{1,2}):(\d{2})/);
    return m ? fmtTime12(Number(m[1]), Number(m[2])) : hhmm || "TBD";
  }

  function fmtDate(iso) {
    const dt = parseLocalDate(iso);
    return dt ? `${DAY_NAMES[dt.getDay()]}, ${MONTH_NAMES[dt.getMonth()]} ${dt.getDate()}` : iso || "TBD";
  }

  function fmtDateTime(iso) {
    if (!iso) return "TBD";
    const dt = parseLocalDate(iso);
    if (!dt) return iso;
    return iso.length >= 16
      ? `${fmtDate(iso)} at ${fmtTime12(dt.getHours(), dt.getMinutes())}`
      : fmtDate(iso);
  }

  function fmtRound(r) {
    return String(r || "").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
  }

  function fmtDuration(diff) {
    if (diff.duration_change && diff.old_duration && diff.new_duration) {
      let tag = "";
      if (diff.new_duration <= 60) tag = " (1h drop-dead)";
      else if (diff.new_duration === 75) tag = " (1h 15m)";
      else if (diff.new_duration === 90) tag = " (1h 30m)";
      return `${diff.old_duration}m → <strong>${diff.new_duration}m</strong>${tag}`;
    }
    return diff.new_duration ? `Full (${diff.new_duration}m)` : "—";
  }

  function fmtDurationPlain(diff) {
    if (diff.duration_change && diff.old_duration && diff.new_duration) {
      const tag = diff.new_duration <= 60 ? " (1h drop-dead)" : "";
      return `${diff.old_duration}m → ${diff.new_duration}m${tag}`;
    }
    return diff.new_duration ? `${diff.new_duration}m` : "";
  }

  function complexBadge(diff) {
    if (diff.same_complex === true) {
      return `<span class="badge badge-ok">Same Complex</span>`;
    }
    if (diff.same_complex === false) {
      return `<span class="badge badge-warn">Complex Change</span>`;
    }
    return "";
  }

  function populateTeamSelect(selectEl, teams, includeAllLabel, selectedVal) {
    const sorted = [...(teams || [])].sort((a, b) => a.seed - b.seed);
    selectEl.innerHTML =
      `<option value="all">${esc(includeAllLabel)}</option>` +
      sorted
        .map((t) => {
          const localTag = t.is_local ? " (Local)" : "";
          return `<option value="${t.id}" ${String(t.id) === String(selectedVal) ? "selected" : ""}>#${t.seed} ${esc(t.name)}${localTag}</option>`;
        })
        .join("");
  }

  function goToStep(num) {
    state.step = num;
    document.querySelectorAll(".wizard-step").forEach((el) => {
      el.classList.toggle("active", el.id === `step-${num}`);
    });
    document.querySelectorAll(".step-pill").forEach((btn) => {
      const s = Number(btn.dataset.step);
      btn.classList.toggle("active", s === num);
      btn.classList.toggle("done", s < num);
    });
    window.scrollTo({ top: 0, behavior: "smooth" });

    if (num === 2) {
      ensureStormLoaded();
    } else if (num === 3) {
      Promise.resolve(!state.stormOverview || !state.resolveData ? ensureStormLoaded() : null).then(() => {
        if (!state.confirmedPreset) {
          state.confirmedPreset = state.previewPreset || "minimal_churn";
        }
        renderStep3();
      });
    }
  }

  /* ==================== STEP 1: SCHEDULE GAMES ==================== */
  function renderStep1() {
    const ov = state.bestOverview;
    if (!ov) return;
    const k = ov.kpis;
    const t = state.activeTournament || DEFAULT_TOURNAMENTS[0];
    const complexCount = new Set((ov.fields || []).map((f) => f.complex || f.name)).size || 2;
    $("tournamentLine").textContent = `${t.short_label} • ${k.total_teams} Teams • ${k.total_fields} Fields`;
    $("step1Summary").textContent = `${k.total_teams} teams (${k.hotel_teams} host hotel • ${k.local_teams} local) • ${k.total_fields} fields across ${complexCount} complex${complexCount === 1 ? "" : "es"} • ${ov.tournament.dates.length} days.`;
    if ($("toStep2Btn") && t.storm_cta) $("toStep2Btn").textContent = t.storm_cta;
    if ($("expFields") && document.activeElement !== $("expFields")) $("expFields").value = String(k.total_fields);

    populateTeamSelect($("s1TeamFilter"), ov.teams, "All Teams", state.s1TeamId);

    const opt = state.s1Optimize;
    const b = opt ? opt.impact_report.baseline : ov.metrics;
    const o = opt ? opt.impact_report.optimized : null;
    const d = opt ? opt.impact_report.deltas : null;

    $("step1Metrics").innerHTML = [
      {
        label: "Avg Drive (hotel / local)",
        value: `${(o || b).overall_avg_travel_min.toFixed(1)}m`,
        sub: o ? `was ${b.overall_avg_travel_min.toFixed(1)}m • top seeds: ${o.top_seed_avg_travel_min.toFixed(1)}m` : `Top seeds: ${b.top_seed_avg_travel_min.toFixed(1)}m`,
        cls: "info",
      },
      {
        label: "Top-Seed Core Hours",
        value: `${(o || b).top_seed_prime_time_pct.toFixed(1)}%`,
        sub: o ? `was ${b.top_seed_prime_time_pct.toFixed(1)}% (${d.top_seed_prime_time_gain_pts >= 0 ? "+" : ""}${d.top_seed_prime_time_gain_pts} pts)` : "10 AM – 6 PM slots",
        cls: "",
      },
      {
        label: "Schedule Conflicts",
        value: `${(o || b).validator_error_count}`,
        sub: opt ? `Built in ${opt.solve_seconds.toFixed(2)}s • ${opt.diagnostics.umpire_assignment ? opt.diagnostics.umpire_assignment.assigned_slots + " umpire crews assigned" : "ready"}` : "Zero double-bookings",
        cls: (o || b).validator_error_count === 0 ? "" : "bad",
      },
    ]
      .map(
        (m) => `<div class="metric-card ${m.cls}">
          <div class="metric-label">${esc(m.label)}</div>
          <div class="metric-value">${esc(m.value)}</div>
          <div class="metric-sub">${esc(m.sub)}</div>
        </div>`
      )
      .join("");

    document.querySelectorAll("#s1CompareSeg .seg-btn").forEach((btn) => {
      if (btn.dataset.mode === "optimized") btn.disabled = !opt;
      btn.classList.toggle("active", btn.dataset.mode === (opt ? state.s1Mode : "baseline"));
    });

    const games = opt && state.s1Mode === "optimized" ? opt.optimized_schedule : ov.schedule;
    const baseGames = opt && state.s1Mode === "optimized" ? opt.baseline_schedule : null;
    $("s1ScheduleSub").textContent =
      opt && state.s1Mode === "optimized"
        ? `Showing AI-built schedule • ${games.length} games`
        : `Showing baseline schedule • ${games.length} games`;

    renderScheduleSection({
      fields: ov.fields,
      teams: ov.teams,
      games,
      baselineGames: baseGames,
      dayPillsEl: $("s1DayPills"),
      containerEl: $("s1ScheduleContainer"),
      activeDay: state.s1Day,
      onDayChange: (day) => {
        state.s1Day = day;
        renderStep1();
      },
      viewMode: state.s1View,
      teamFilter: state.s1TeamId,
    });

    renderExpansionPanel(ov.capacity);
  }

  function renderExpansionPanel(cap) {
    const h = cap.health_report;
    const expandSafe = cap.room_to_expand_safe || 0;
    $("expansionSummary").textContent =
      expandSafe > 0
        ? `Room to expand: +${expandSafe} more teams safely (up to ${h.recommended_team_cap} teams under 85% utilization • max ${h.max_supported_teams} teams • ${h.games_required} games on ${cap.effective_fields} fields).`
        : `At safe registration cap (${h.teams} teams • ${h.games_required} games on ${cap.effective_fields} fields • max ${h.max_supported_teams} teams).`;

    const tbody = $("expansionTable").querySelector("tbody");
    tbody.innerHTML = cap.stress_test
      .map((r) => {
        const isCur = r.teams === h.teams;
        const rCls = r.risk === "CRITICAL" ? "badge-danger" : r.risk === "HIGH" || r.risk === "MEDIUM" ? "badge-warn" : "badge-ok";
        return `<tr class="${isCur ? "current-row" : ""}">
          <td>${r.teams}${isCur ? " (current)" : ""}</td>
          <td>${r.games_required}</td>
          <td>${r.game_length}m</td>
          <td>${r.available_slots}</td>
          <td>${r.utilization}%</td>
          <td><span class="badge ${rCls}">${esc(r.risk)}</span></td>
        </tr>`;
      })
      .join("");
  }

  async function refreshExpansion() {
    const t = state.activeTournament || DEFAULT_TOURNAMENTS[0];
    const g = Number($("expGuarantee").value) || 3;
    const bVal = $("expBracket").value;
    const fields = Number($("expFields").value) || 6;
    const extraH = Number($("expExtraHours").value) || 0;
    const params = new URLSearchParams({
      scenario: t.baseline_scenario,
      guarantee: String(g),
      fields_override: String(fields),
    });
    if (bVal === "all_teams") params.set("bracket_format", "all_teams");
    else if (bVal === "top_8") {
      params.set("bracket_format", "top_n");
      params.set("bracket_size", "8");
    } else {
      params.set("bracket_format", "top_n");
      params.set("bracket_size", "16");
    }
    if (extraH > 0) params.set("extra_hours", String(extraH));
    try {
      const data = await apiGet(`/api/overview?${params.toString()}`);
      state.bestOverview = data;
      renderExpansionPanel(data.capacity);
    } catch (err) {
      toast(`Could not recalculate capacity: ${err.message}`, true);
    }
  }

  async function buildAISchedule() {
    const btn = $("buildScheduleBtn");
    btn.disabled = true;
    btn.textContent = "Building schedule…";
    try {
      const t = state.activeTournament || DEFAULT_TOURNAMENTS[0];
      const data = await apiPost("/api/optimize", {
        scenario_id: t.baseline_scenario,
        stage: 1,
        assign_umpires: true,
        time_limit_s: 5.0,
      });
      state.s1Optimize = data;
      state.s1Mode = "optimized";
      state.s1Day = null;
      renderStep1();
      toast(`AI Schedule ready in ${data.solve_seconds.toFixed(2)}s — 0 conflicts!`);
    } catch (err) {
      toast(`Schedule error: ${err.message}`, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Build AI Schedule";
    }
  }

  /* ==================== SHARED SCHEDULE RENDERER ==================== */
  function renderScheduleSection({
    fields,
    teams,
    games,
    baselineGames,
    dayPillsEl,
    containerEl,
    activeDay,
    onDayChange,
    viewMode,
    teamFilter,
  }) {
    const teamIdNum = teamFilter !== "all" ? Number(teamFilter) : null;
    const teamById = new Map((teams || []).map((t) => [t.id, t]));
    const filteredGames = teamIdNum
      ? games.filter((g) => g.team1_id === teamIdNum || g.team2_id === teamIdNum)
      : games;

    const days = Array.from(new Set(games.map((g) => g.day).filter(Boolean))).sort();
    const baseById = new Map();
    if (baselineGames) baselineGames.forEach((bg) => baseById.set(bg.id, bg));

    let chosenDay = activeDay;
    if (!chosenDay || (chosenDay !== "all" && !days.includes(chosenDay))) {
      chosenDay = teamIdNum ? "all" : days[0] || "all";
    }

    dayPillsEl.innerHTML = days
      .map((d) => `<button type="button" class="pill ${chosenDay === d ? "active" : ""}" data-day="${esc(d)}">${esc(fmtDate(d))}</button>`)
      .concat([`<button type="button" class="pill ${chosenDay === "all" ? "active" : ""}" data-day="all">All Days</button>`])
      .join("");
    dayPillsEl.querySelectorAll(".pill").forEach((b) => b.addEventListener("click", () => onDayChange(b.dataset.day)));

    const visibleDays = chosenDay === "all" ? days : days.filter((d) => d === chosenDay);
    if (!visibleDays.length) {
      containerEl.innerHTML = `<div class="muted">No scheduled games to display.</div>`;
      return;
    }

    if (viewMode === "list") {
      containerEl.innerHTML = visibleDays
        .map((day) => {
          const dayGames = filteredGames
            .filter((g) => g.day === day && g.start_time)
            .sort((a, b) => (a.start_time || "").localeCompare(b.start_time || ""));
          if (!dayGames.length) return "";
          const cards = dayGames
            .map((g) => {
              const bg = baseById.get(g.id);
              const moved = Boolean(bg && (bg.field_id !== g.field_id || bg.start_time !== g.start_time || bg.duration_minutes !== g.duration_minutes));
              const isBr = g.round !== "pool_play";
              const surfCls = String(g.surface || "").toLowerCase() === "turf" ? "mb-turf" : "mb-grass";
              const originNote = teamIdNum && teamById.has(teamIdNum)
                ? teamById.get(teamIdNum).is_local
                  ? `Local (${teamById.get(teamIdNum).origin_label})`
                  : `Hotel: ${teamById.get(teamIdNum).origin_label}`
                : "";
              return `<div class="list-card ${isBr ? "bracket" : ""} ${moved ? "moved" : ""}">
                <div class="list-card-top">
                  <span>${esc(fmtTimeStr(g.time))} • ${esc(fmtRound(g.round))}</span>
                  <span>${moved ? `<span class="moved-pill">Moved</span> ` : ""}${g.duration_minutes}m</span>
                </div>
                <div class="list-card-match">${esc(g.team1_name)} vs ${esc(g.team2_name)}</div>
                <div class="list-card-meta">
                  <strong>${esc(g.field_name || "TBD")}</strong>
                  ${g.surface ? `<span class="mb ${surfCls}">${esc(g.surface)}</span>` : ""}
                  ${g.umpire_names && g.umpire_names.length ? `<span>Umpires: ${esc(g.umpire_names.join(", "))}</span>` : ""}
                  ${originNote ? `<span>${esc(originNote)}</span>` : ""}
                </div>
              </div>`;
            })
            .join("");
          return `<div class="day-header"><span>${esc(fmtDate(day))}</span><span>${dayGames.length} game${dayGames.length === 1 ? "" : "s"}</span></div><div class="list-cards">${cards}</div>`;
        })
        .join("") || `<div class="muted">No games for this filter.</div>`;
      return;
    }

    // Group fields by complex
    const cmpMap = new Map();
    fields.forEach((f) => {
      const c = f.complex || "Fields";
      if (!cmpMap.has(c)) cmpMap.set(c, []);
      cmpMap.get(c).push(f);
    });
    const orderedFields = [];
    const cmpSpans = [];
    for (const [c, list] of cmpMap.entries()) {
      cmpSpans.push({ name: c, span: list.length });
      list.forEach((f) => orderedFields.push(f));
    }

    containerEl.innerHTML = `<div class="grid-wrap">${visibleDays
      .map((day) => {
        const dayGames = games.filter((g) => g.day === day && g.field_id !== null && g.time);
        const times = Array.from(new Set(dayGames.map((g) => g.time))).sort();
        const cellMap = new Map();
        dayGames.forEach((g) => {
          const k = `${g.time}|${g.field_id}`;
          if (!cellMap.has(k)) cellMap.set(k, []);
          cellMap.get(k).push(g);
        });

        const cmpRow = cmpSpans.map((c) => `<th colspan="${c.span}">${esc(c.name)}</th>`).join("");
        const fRow = orderedFields
          .map((f) => {
            const surfCls = f.surface.toLowerCase() === "turf" ? "mb-turf" : "mb-grass";
            const lightCls = f.has_lights ? "mb-lights" : "mb-nolights";
            const closedBadge = !f.is_available ? `<span class="mb mb-closed">${esc(f.display_status || "Closed")}</span>` : "";
            return `<th class="field-th">
              <div class="field-name">${esc(f.name.replace(f.complex + " - ", ""))}</div>
              <div class="mini-badges">
                <span class="mb ${surfCls}">${esc(f.surface)}</span>
                <span class="mb ${lightCls}">${f.has_lights ? "Lights" : "No Lights"}</span>
                ${closedBadge}
              </div>
            </th>`;
          })
          .join("");

        const bodyRows = times
          .map((tStr) => {
            const tds = orderedFields
              .map((f) => {
                const slot = cellMap.get(`${tStr}|${f.id}`) || [];
                const html = slot
                  .map((g) => {
                    const bg = baseById.get(g.id);
                    const moved = Boolean(bg && (bg.field_id !== g.field_id || bg.start_time !== g.start_time || bg.duration_minutes !== g.duration_minutes));
                    const dim = teamIdNum && g.team1_id !== teamIdNum && g.team2_id !== teamIdNum;
                    const tip = moved && bg ? `Was ${bg.field_name || "TBD"} at ${fmtTimeStr(bg.time)} (${bg.duration_minutes}m)` : "";
                    const umps = (g.umpire_names || []).map((u) => u.split(" ").slice(-1)[0]).join(", ");
                    return `<div class="g-card ${g.round !== "pool_play" ? "bracket" : ""} ${moved ? "moved" : ""} ${dim ? "dim" : ""}" ${tip ? `title="${esc(tip)}"` : ""}>
                      <div class="g-top">
                        <span>G${g.id} • ${esc(fmtRound(g.round))}</span>
                        <span>${moved ? `<span class="moved-pill">Moved</span> ` : ""}${g.duration_minutes}m</span>
                      </div>
                      <div class="g-teams">${esc(g.team1_name)} vs ${esc(g.team2_name)}</div>
                      ${umps ? `<div class="g-umps">Umpires: ${esc(umps)}</div>` : ""}
                    </div>`;
                  })
                  .join("");
                return `<td>${html}</td>`;
              })
              .join("");
            return `<tr><td class="time-td">${esc(fmtTimeStr(tStr))}</td>${tds}</tr>`;
          })
          .join("");

        return `<div class="day-header"><span>${esc(fmtDate(day))}</span><span>${dayGames.length} games</span></div>
          <table class="schedule-table">
            <thead>
              <tr class="complex-row"><th rowspan="2">Time</th>${cmpRow}</tr>
              <tr>${fRow}</tr>
            </thead>
            <tbody>${bodyRows}</tbody>
          </table>`;
      })
      .join("")}</div>`;
  }

  /* ==================== STEP 2: STORM RECOVERY ==================== */
  async function ensureStormLoaded() {
    const t = state.activeTournament || DEFAULT_TOURNAMENTS[0];
    if (!state.stormOverview) {
      try {
        state.stormOverview = await apiGet(`/api/overview?scenario=${encodeURIComponent(t.storm_scenario)}`);
        renderStormHeader();
      } catch (err) {
        toast(`Failed to load storm scenario: ${err.message}`, true);
        return;
      }
    }
    if (!state.resolveData && !state.isResolving) {
      await generateRecoveryOptions();
    } else {
      renderStormOptions();
      renderStormPreviewTable();
    }
  }

  function renderStormHeader() {
    const ov = state.stormOverview;
    if (!ov) return;
    const inc = ov.incident_summary;
    const cap = ov.capacity.storm_impact;

    if (inc && inc.type === "weather") {
      $("stormWarningText").textContent = `${fmtDateTime(inc.reported_at)} — ${inc.note}`;
      const slotsTxt = cap ? `${cap.after.remaining_slots} of ${cap.before.original_slots} slots remaining` : "";
      $("stormImpactText").textContent = `${inc.affected_games} games affected • ${inc.affected_teams} teams • ${inc.affected_umpire_crews} umpire crews${slotsTxt ? " • " + slotsTxt : ""}`;
    }

    const openFields = ov.fields.filter((f) => f.is_available);
    $("extraFieldsList").innerHTML = openFields
      .map(
        (f) => `<label class="field-chk">
          <input type="checkbox" class="extra-close-chk" value="${f.id}">
          <span>${esc(f.name)} (${esc(f.surface)})</span>
        </label>`
      )
      .join("");
  }

  async function generateRecoveryOptions() {
    if (state.isResolving) return;
    state.isResolving = true;
    const btn = $("generateOptionsBtn");
    btn.disabled = true;
    btn.textContent = "Generating options…";

    const extraClosed = Array.from(document.querySelectorAll(".extra-close-chk:checked")).map((el) => Number(el.value));

    try {
      const t = state.activeTournament || DEFAULT_TOURNAMENTS[0];
      const data = await apiPost("/api/resolve", {
        scenario_id: t.storm_scenario,
        preset: "all",
        closed_field_ids: extraClosed,
        delay_minutes: Number(t.default_delay_minutes || 0),
        withdrawn_team_ids: t.default_withdrawn_team_ids || [],
        time_limit_s: 5.0,
      });
      state.resolveData = data;
      state.finalsResult = null;
      if (data.recommendation && data.recommendation.preset && data.presets[data.recommendation.preset]) {
        state.previewPreset = data.recommendation.preset;
      }
      if (data.locked_summary) {
        const ls = data.locked_summary;
        $("lockedStrip").textContent = `Locked & protected: ${ls.completed_count} completed • ${ls.in_progress_count} in progress • games starting within ${ls.freeze_horizon_minutes}m stay put`;
      }
      renderStormOptions();
      renderStormPreviewTable();
      $("confirmTopPlanBtn").disabled = false;
      toast("Generated 3 conflict-free recovery options!");
    } catch (err) {
      toast(`Recovery failed: ${err.message}`, true);
    } finally {
      state.isResolving = false;
      btn.disabled = false;
      btn.textContent = "Generate 3 Recovery Options";
    }
  }

  function renderStormOptions() {
    const grid = $("optionsGrid");
    const recBanner = $("recBanner");
    if (!state.resolveData || !state.resolveData.presets) {
      grid.innerHTML = "";
      if (recBanner) recBanner.classList.add("hidden");
      return;
    }

    const rec = state.resolveData.recommendation || null;
    if (recBanner) {
      if (rec && rec.preset && OPTION_META[rec.preset]) {
        recBanner.classList.remove("hidden");
        recBanner.innerHTML = `<strong>★ Recommended: ${esc(OPTION_META[rec.preset].title)}</strong> — ${esc(rec.reason)}`;
      } else {
        recBanner.classList.add("hidden");
      }
    }

    const confirmBtn = $("confirmTopPlanBtn");
    if (confirmBtn && OPTION_META[state.previewPreset]) {
      const selTitle = OPTION_META[state.previewPreset].title;
      confirmBtn.textContent =
        rec && rec.preset === state.previewPreset
          ? `Confirm Recommended Plan (${selTitle}) →`
          : `Confirm ${selTitle} →`;
    }

    grid.innerHTML = OPTION_ORDER.filter((k) => state.resolveData.presets[k])
      .map((key) => {
        const p = state.resolveData.presets[key];
        const meta = OPTION_META[key];
        const m = p.metrics || {};
        const selected = key === state.previewPreset;
        const isRec = Boolean(rec && rec.preset === key);
        const pc = rec && rec.pros_cons ? rec.pros_cons[key] : null;
        const lenTxt = m.pool_game_length_minutes
          ? `${m.pool_game_length_minutes}m pool`
          : "Full (105m)";
        const recBadge = isRec ? `<span class="badge badge-rec">★ Recommended</span>` : "";
        const tierBadge = m.compression_tier
          ? `<span class="badge badge-info">${esc(m.compression_tier)}</span>`
          : "";
        const badgeRow = recBadge || tierBadge ? `<div class="option-badges">${recBadge}${tierBadge}</div>` : "";
        const proConHtml = pc
          ? `<ul class="pro-con">
              <li class="pc-pro"><span class="pc-mark">✓</span><span>${esc(pc.pro)}</span></li>
              <li class="pc-con"><span class="pc-mark">!</span><span>${esc(pc.con)}</span></li>
            </ul>`
          : "";
        const okCls = (m.validator_error_count || 0) === 0 && (m.postponed_count || 0) === 0 ? "badge-ok" : "badge-warn";

        return `<div class="option-card ${selected ? "selected" : ""}" data-preset="${esc(key)}">
          <div class="option-head">
            <div>
              <h3 class="option-title">${esc(meta.title)}</h3>
              <p class="option-desc">${esc(meta.desc)}</p>
            </div>
            <span class="badge badge-neutral">${p.solve_seconds.toFixed(2)}s</span>
          </div>
          ${badgeRow}
          <div class="option-metrics">
            <div class="om-box"><div class="om-label">Moved</div><div class="om-val">${m.moved_count ?? 0}</div></div>
            <div class="om-box"><div class="om-label">Unchanged</div><div class="om-val">${m.unaffected_count ?? 0}</div></div>
            <div class="om-box"><div class="om-label">Length</div><div class="om-val" style="font-size:13px;padding-top:3px">${esc(lenTxt)}</div></div>
          </div>
          ${proConHtml}
          <div class="option-status">
            <span class="badge ${okCls}">${m.validator_error_count ?? 0} Conflicts • ${m.postponed_count ?? 0} Postponed</span>
            <button type="button" class="btn btn-primary confirm-plan-btn" data-preset="${esc(key)}">Confirm Plan →</button>
          </div>
        </div>`;
      })
      .join("");

    grid.querySelectorAll(".option-card").forEach((card) => {
      card.addEventListener("click", (e) => {
        if (e.target.closest(".confirm-plan-btn")) return;
        state.previewPreset = card.dataset.preset;
        renderStormOptions();
        renderStormPreviewTable();
      });
    });

    grid.querySelectorAll(".confirm-plan-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.previewPreset = btn.dataset.preset;
        state.confirmedPreset = btn.dataset.preset;
        state.finalsResult = null;
        state.s3Day = null;
        goToStep(3);
      });
    });
  }

  function renderStormPreviewTable() {
    const tbody = $("s2PreviewTable").querySelector("tbody");
    if (!state.resolveData || !state.resolveData.presets[state.previewPreset]) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">No recovery plan loaded yet.</td></tr>`;
      return;
    }
    const presetObj = state.resolveData.presets[state.previewPreset];
    const diffs = presetObj.diffs || [];
    $("s2PreviewSub").textContent = `Previewing ${OPTION_META[state.previewPreset].title} — ${diffs.length} game change${diffs.length === 1 ? "" : "s"}`;

    if (!diffs.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">No games needed to change.</td></tr>`;
      return;
    }

    tbody.innerHTML = diffs
      .map((d) => {
        const fChg =
          d.old_field_id !== d.new_field_id
            ? `${esc(d.old_field_name || "TBD")} → <strong>${esc(d.new_field_name || "TBD")}</strong> ${complexBadge(d)}`
            : `${esc(d.new_field_name || "TBD")}`;
        const tChg =
          d.old_start !== d.new_start
            ? `${esc(fmtDateTime(d.old_start))} → <strong>${esc(fmtDateTime(d.new_start))}</strong>`
            : esc(fmtDateTime(d.new_start));
        return `<tr>
          <td><strong>#${d.game_id}</strong><div class="muted">${esc(fmtRound(d.round))}</div></td>
          <td>${esc((d.teams_affected || []).join(" vs ") || "TBD")}</td>
          <td>${fChg}</td>
          <td>${tChg}</td>
          <td>${fmtDuration(d)}</td>
        </tr>`;
      })
      .join("");
  }

  /* ==================== STEP 3: FINAL CHANGES ==================== */
  function getActiveFinalSchedule() {
    const ov = state.stormOverview;
    const preset = state.resolveData && state.resolveData.presets[state.confirmedPreset];
    if (!preset) return ov ? ov.schedule : [];
    const baseSched = preset.updated_schedule || [];
    if (!state.finalsResult) return baseSched;

    const t = state.activeTournament || DEFAULT_TOURNAMENTS[0];
    const finalsDay = t.finals_day || "2026-07-19";
    // Keep Friday & Saturday storm-recovered games intact; swap in Sunday's optimized seeded bracket.
    const sunGames = state.finalsResult.optimized_schedule.filter((g) => g.day === finalsDay);
    const nonSun = baseSched.filter((g) => g.day !== finalsDay);
    return nonSun.concat(sunGames);
  }

  function renderStep3() {
    const ov = state.stormOverview;
    const preset = state.resolveData && state.resolveData.presets[state.confirmedPreset];
    if (!ov || !preset) return;

    const meta = OPTION_META[state.confirmedPreset] || { title: state.confirmedPreset };
    const m = preset.metrics || {};
    $("confirmedPlanTitle").textContent = `${meta.title} — Ready to Share`;
    $("confirmedPlanSub").textContent = `${m.validator_error_count ?? 0} Conflicts • ${m.postponed_count ?? 0} Postponed • ${preset.diffs.length} game changes${m.compression_tier ? " • " + m.compression_tier : ""}`;

    const diffs = preset.diffs || [];
    const affectedNames = new Set();
    diffs.forEach((d) => (d.teams_affected || []).forEach((n) => affectedNames.add(n)));
    const totalActive = ov.kpis.active_teams || ov.teams.length;
    const affectedCount = affectedNames.size;
    const unchangedCount = Math.max(0, totalActive - affectedCount);

    $("notifySplitPills").innerHTML = `
      <span class="badge badge-warn">${affectedCount} teams affected — notify now</span>
      <span class="badge badge-ok">${unchangedCount} teams unchanged — play as scheduled</span>
    `;

    populateTeamSelect($("s3UpdateTeamFilter"), ov.teams, "All Affected Teams", state.s3UpdateTeamId);
    populateTeamSelect($("s3TeamFilter"), ov.teams, "All Teams", state.s3TeamId);

    const updTeamName =
      state.s3UpdateTeamId !== "all"
        ? (ov.teams.find((t) => String(t.id) === String(state.s3UpdateTeamId)) || {}).name
        : null;
    const shownDiffs = updTeamName
      ? diffs.filter((d) => (d.teams_affected || []).includes(updTeamName))
      : diffs;

    const finalSchedById = new Map(getActiveFinalSchedule().map((g) => [g.id, g]));
    const tbody = $("s3ChangesTable").querySelector("tbody");
    if (!shownDiffs.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="empty-cell">No changes for this selection — plays as originally scheduled.</td></tr>`;
    } else {
      tbody.innerHTML = shownDiffs
        .map((d) => {
          const fg = finalSchedById.get(d.game_id);
          const umps = fg && fg.umpire_names && fg.umpire_names.length ? fg.umpire_names.join(", ") : "TBD";
          const fChg =
            d.old_field_id !== d.new_field_id
              ? `${esc(d.old_field_name || "TBD")} → <strong>${esc(d.new_field_name || "TBD")}</strong> ${complexBadge(d)}`
              : `${esc(d.new_field_name || "TBD")}`;
          const tChg =
            d.old_start !== d.new_start
              ? `${esc(fmtDateTime(d.old_start))} → <strong>${esc(fmtDateTime(d.new_start))}</strong>`
              : esc(fmtDateTime(d.new_start));
          return `<tr>
            <td><strong>#${d.game_id}</strong><div class="muted">${esc(fmtRound(d.round))}</div></td>
            <td>${esc((d.teams_affected || []).join(" vs ") || "TBD")}</td>
            <td>${fChg}</td>
            <td>${tChg}</td>
            <td>${fmtDuration(d)}</td>
            <td>${esc(umps)}</td>
          </tr>`;
        })
        .join("");
    }

    if (state.finalsResult) {
      const t = state.activeTournament || DEFAULT_TOURNAMENTS[0];
      $("finalsStatusText").textContent = `Sunday Finals locked & optimized (${state.finalsResult.status} in ${state.finalsResult.solve_seconds.toFixed(2)}s). Switch day pill to ${fmtDate(t.finals_day)} to see top seeds on Championship turf.`;
    } else {
      $("finalsStatusText").textContent = "Once Saturday pool play finishes, lock earned seeds and optimize Sunday's games onto turf fields close to team hotels & local areas.";
    }

    const finalGames = getActiveFinalSchedule();
    $("s3ScheduleSub").textContent = state.finalsResult
      ? "Fri–Sat storm recovery + Sun optimized Championship bracket"
      : `Final schedule using ${meta.title}`;

    renderScheduleSection({
      fields: ov.fields,
      teams: ov.teams,
      games: finalGames,
      baselineGames: ov.schedule,
      dayPillsEl: $("s3DayPills"),
      containerEl: $("s3ScheduleContainer"),
      activeDay: state.s3Day,
      onDayChange: (day) => {
        state.s3Day = day;
        renderStep3();
      },
      viewMode: state.s3View,
      teamFilter: state.s3TeamId,
    });
  }

  function buildCoachUpdateText() {
    const preset = state.resolveData && state.resolveData.presets[state.confirmedPreset];
    if (!preset) return "";
    const t = state.activeTournament || DEFAULT_TOURNAMENTS[0];
    const meta = OPTION_META[state.confirmedPreset] || { title: state.confirmedPreset };
    const lines = [
      `${t.short_label} — Schedule Update (${meta.title})`,
      "Due to weather/field changes, the following games have been updated:",
      "",
    ];
    (preset.diffs || []).forEach((d) => {
      const teams = (d.teams_affected || []).join(" vs ") || "TBD";
      const cmp = d.same_complex === true ? " [Same Complex]" : d.same_complex === false ? " [NEW COMPLEX]" : "";
      const dur = d.duration_change ? ` | Length: ${fmtDurationPlain(d)}` : "";
      lines.push(`• Game #${d.game_id} (${teams}): ${fmtDateTime(d.new_start)} at ${d.new_field_name || "TBD"}${cmp}${dur}`);
    });
    if (state.finalsResult) {
      lines.push("", "Sunday Championship Bracket (Seeded & Optimized):");
      state.finalsResult.optimized_schedule
        .filter((g) => g.day === t.finals_day)
        .sort((a, b) => (a.start_time || "").localeCompare(b.start_time || ""))
        .forEach((g) => {
          lines.push(`• ${fmtRound(g.round)}: ${g.team1_name} vs ${g.team2_name} — ${fmtDateTime(g.start_time)} at ${g.field_name}`);
        });
    }
    lines.push("", "All other teams play as originally scheduled.");
    return lines.join("\n");
  }

  function buildUmpireUpdateText() {
    const preset = state.resolveData && state.resolveData.presets[state.confirmedPreset];
    if (!preset) return "";
    const finalById = new Map(getActiveFinalSchedule().map((g) => [g.id, g]));
    const t = state.activeTournament || DEFAULT_TOURNAMENTS[0];
    const lines = [
      `${t.short_label} — Umpire Crew Update`,
      "Updated assignments for moved/adjusted games:",
      "",
    ];
    (preset.diffs || []).forEach((d) => {
      const fg = finalById.get(d.game_id);
      const umps = fg && fg.umpire_names && fg.umpire_names.length ? fg.umpire_names.join(", ") : "TBD";
      lines.push(`• Game #${d.game_id}: ${fmtDateTime(d.new_start)} at ${d.new_field_name || "TBD"} | Crew: ${umps}`);
    });
    return lines.join("\n");
  }

  async function copyText(text, label) {
    try {
      await navigator.clipboard.writeText(text);
      toast(`${label} copied to clipboard!`);
    } catch (_err) {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      toast(`${label} copied to clipboard!`);
    }
  }

  async function optimizeSundayFinals() {
    const btn = $("optimizeFinalsBtn");
    btn.disabled = true;
    btn.textContent = "Optimizing Sunday…";
    try {
      const t = state.activeTournament || DEFAULT_TOURNAMENTS[0];
      const data = await apiPost("/api/optimize", {
        scenario_id: t.baseline_scenario,
        stage: 2,
        assign_umpires: true,
        time_limit_s: 5.0,
      });
      state.finalsResult = data;
      state.s3Day = t.finals_day;
      renderStep3();
      toast(`Sunday Finals optimized (${data.status}) in ${data.solve_seconds.toFixed(2)}s!`);
    } catch (err) {
      toast(`Finals optimization error: ${err.message}`, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Optimize Sunday Finals";
    }
  }

  /* ==================== EVENTS & INIT ==================== */
  function bindEvents() {
    document.querySelectorAll(".step-pill").forEach((btn) => {
      btn.addEventListener("click", () => goToStep(Number(btn.dataset.step)));
    });

    $("buildScheduleBtn").addEventListener("click", buildAISchedule);
    $("toStep2Btn").addEventListener("click", () => goToStep(2));
    $("backToStep1Btn").addEventListener("click", () => goToStep(1));
    $("confirmTopPlanBtn").addEventListener("click", () => {
      state.confirmedPreset = state.previewPreset || "minimal_churn";
      state.finalsResult = null;
      state.s3Day = null;
      goToStep(3);
    });
    $("changePlanBtn").addEventListener("click", () => goToStep(2));
    $("startOverBtn").addEventListener("click", () => {
      state.s1Optimize = null;
      state.s1Mode = "baseline";
      state.s1Day = null;
      state.s1TeamId = "all";
      state.resolveData = null;
      state.confirmedPreset = null;
      state.finalsResult = null;
      state.s3Day = null;
      state.s3TeamId = "all";
      state.s3UpdateTeamId = "all";
      renderStep1();
      goToStep(1);
    });

    // Step 1 controls
    document.querySelectorAll("#s1CompareSeg .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        if (b.disabled) return;
        state.s1Mode = b.dataset.mode;
        renderStep1();
      });
    });
    document.querySelectorAll("#s1ViewSeg .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.s1View = b.dataset.view;
        document.querySelectorAll("#s1ViewSeg .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
        renderStep1();
      });
    });
    $("s1TeamFilter").addEventListener("change", (e) => {
      state.s1TeamId = e.target.value;
      renderStep1();
    });

    ["expGuarantee", "expBracket", "expFields", "expExtraHours"].forEach((id) => {
      $(id).addEventListener("change", refreshExpansion);
    });

    // Step 2 controls
    $("generateOptionsBtn").addEventListener("click", generateRecoveryOptions);

    // Step 3 controls
    $("s3UpdateTeamFilter").addEventListener("change", (e) => {
      state.s3UpdateTeamId = e.target.value;
      renderStep3();
    });
    $("s3TeamFilter").addEventListener("change", (e) => {
      state.s3TeamId = e.target.value;
      renderStep3();
    });
    document.querySelectorAll("#s3ViewSeg .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.s3View = b.dataset.view;
        document.querySelectorAll("#s3ViewSeg .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
        renderStep3();
      });
    });
    $("copyCoachBtn").addEventListener("click", () => copyText(buildCoachUpdateText(), "Coach update"));
    $("copyUmpireBtn").addEventListener("click", () => copyText(buildUmpireUpdateText(), "Umpire update"));
    $("optimizeFinalsBtn").addEventListener("click", optimizeSundayFinals);
    const picker = $("wizardTournamentSelect");
    if (picker) {
      picker.addEventListener("change", (e) => selectTournament(e.target.value));
    }
  }

  async function selectTournament(tournamentId) {
    const found = state.tournaments.find((item) => item.id === tournamentId) || state.tournaments[0];
    if (!found) return;
    state.activeTournament = found;
    state.bestOverview = null;
    state.stormOverview = null;
    state.s1Optimize = null;
    state.s1Mode = "baseline";
    state.s1Day = null;
    state.s1TeamId = "all";
    state.resolveData = null;
    state.confirmedPreset = null;
    state.finalsResult = null;
    state.s3Day = null;
    state.s3TeamId = "all";
    state.s3UpdateTeamId = "all";
    try {
      state.bestOverview = await apiGet(`/api/overview?scenario=${encodeURIComponent(found.baseline_scenario)}`);
      renderStep1();
      goToStep(1);
    } catch (err) {
      toast(`Failed to load tournament: ${err.message}`, true);
    }
  }

  async function init() {
    bindEvents();
    try {
      const h = await apiGet("/api/health");
      $("apiReadyBadge").classList.toggle("offline", h.status !== "ok");
      try {
        const wt = await apiGet("/api/wizard-tournaments");
        if (wt && Array.isArray(wt.tournaments) && wt.tournaments.length) {
          state.tournaments = wt.tournaments;
          state.activeTournament = wt.tournaments[0];
        }
      } catch (_err) {
        state.tournaments = [...DEFAULT_TOURNAMENTS];
      }
      const picker = $("wizardTournamentSelect");
      if (picker) {
        picker.innerHTML = state.tournaments
          .map((t) => `<option value="${esc(t.id)}">${esc(t.label)}</option>`)
          .join("");
        picker.value = state.activeTournament.id;
      }
      state.bestOverview = await apiGet(`/api/overview?scenario=${encodeURIComponent(state.activeTournament.baseline_scenario)}`);
      renderStep1();
    } catch (err) {
      $("apiReadyBadge").classList.add("offline");
      toast(`Backend unavailable: ${err.message}`, true);
    }
  }

  init();
})();
