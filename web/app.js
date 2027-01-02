const $ = (id) => document.getElementById(id),
  esc = (v) =>
    String(v ?? "").replace(
      /[&<>"']/g,
      (x) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[x],
    );
const pct = (v) => (100 * v).toFixed(1) + "%",
  clock = (v) =>
    String(Math.floor((v % 1440) / 60)).padStart(2, "0") +
    ":" +
    String(v % 60).padStart(2, "0"),
  stamp = (v) =>
    v == null ? "—" : "D" + (Math.floor(v / 1440) + 1) + " " + clock(v);
const colors = ["#117c76", "#4b66bb", "#9252af", "#bc6328", "#32698e"];
const color = (i) =>
  colors[
    { BIO: 0, SYS: 1, MED: 2, EVA: 3, ROB: 4, OPS: 1, LAB: 0 }[
      i.split("-")[0]
    ] ?? 3
  ];
let comparison = "",
  demo,
  d,
  snap,
  result,
  tab = "timeline",
  day = 0,
  full = false,
  selected,
  project = 0,
  working = false,
  before,
  seed = 42027,
  fatigue = false,
  policy = "REACTIVE_ORDER",
  overrides = {},
  elapsed;
async function api(path, data) {
  const r = await fetch(
    "/api/" + path,
    data === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(data),
        },
  );
  const v = await r.json();
  if (!r.ok) throw Error(v.message || r.statusText);
  return v;
}
function message(text, error = false) {
  $("message").className = error ? "error" : "";
  $("message").innerHTML = text
    ? esc(text) + (error ? "" : '<div class="progress"></div>')
    : "";
}
let generation = 0, polling = false, mission;
async function committedSnapshot() {
  const p = await api("visualization/snapshot?previews=false");
  if (p.mission_revision !== mission) throw Error("Mission changed. Reload to continue.");
  return p;
}
async function job(title, fn) {
  if (working) return;
  const token = ++generation;
  working = true;
  if ($("export")) $("export").disabled = true;
  document.querySelectorAll(".controls>*").forEach((e) => (e.disabled = true));
  $("signal").textContent = "Computing";
  message(title);
  const t = Date.now();
  let timer = setInterval(async () => {
    if (polling) return;
    polling = true;
    try {
      const p = await api("visualization/snapshot");
      if (token !== generation || mission !== p.mission_revision) return;
      if (!working || !p.busy) return;
      let n = p.incumbents.length;
      message(
        title +
          " · " +
          ((Date.now() - t) / 1000).toFixed(1) +
          " s" +
          (n
            ? " · " +
              n +
              " improvements · " +
              p.assignments.length +
              " reservations"
            : ""),
      );
      if (p.preview && n && !result) {
        snap = p;
        render();
      }
    } catch {} finally { polling = false; }
  }, 650);
  try {
    await fn();
    message("");
    $("signal").textContent = "System online";
  } catch (e) {
    // A disruption may have committed even when its repair failed.
    if (mission && result && token === generation) {
      try {
        snap = await committedSnapshot();
        render();
      } catch { /* Keep the original job error visible. */ }
    }
    message(e.message, true);
    $("signal").textContent = "Action needed";
  } finally {
    clearInterval(timer);
    working = false;
    if ($("export")) $("export").disabled = !snap?.plan_revision;
    document
      .querySelectorAll(".controls>*")
      .forEach((e) => (e.disabled = false));
  }
}
async function plan(load = false, event = null) {
  comparison = "";
  if (load) {
    mission = (await api("scenario/load", d)).mission_revision;
    snap = null;
    result = null;
    before = null;
    selected = null;
    day = 0;
    project = Math.min(project, d.projects.length - 1);
  }
  if (event) {
    before = snap;
    const applied = await api("events/inject", {
      current_time_min: event.time_min,
      events: [event],
    });
    if (applied.events_rejected.length)
      throw Error("Event rejected. Check the mission clock and event ID.");
    d = (await api("session")).scenario;
    day = Math.floor(event.time_min / 1440);
    tab = "timeline";
  }
  const repair = event || (!load && snap?.current_time_min > 0);
  result = await api("schedule/" + (repair ? "reoptimize" : "optimize"), {
    seed,
    policy_preference: policy,
    fatigue_bonus_enabled: fatigue,
    time_budget_sec: repair ? 5 : 20,
    distribution_override: Object.keys(overrides).length
      ? { by_activity: overrides }
      : null,
  });
  snap = await committedSnapshot();
  render();
}
function start(key) {
  job("Building mission plan", async () => {
    if (!demo) demo = await api("demo");
    d =
      key === "synthetic"
        ? await api("synthetic")
        : structuredClone(demo.scenario);
    overrides = {};
    await plan(true);
  });
}
$("scenario").onchange = (e) =>
  e.target.value === "file" ? $("file").click() : start(e.target.value);
$("file").onchange = (e) =>
  job("Loading scenario", async () => {
    d = JSON.parse(await e.target.files[0].text());
    overrides = {};
    await plan(true);
  });
$("run").onclick = () => job("Searching schedules", () => plan());
document.querySelectorAll("nav button").forEach(
  (el) =>
    (el.onclick = () => {
      tab = el.dataset.tab;
      render();
    }),
);
function metric(name, num, detail, art = "") {
  return (
    '<div class="metric"><div class="small">' +
    name +
    "</div><b>" +
    num +
    '</b><div class="muted">' +
    detail +
    "</div>" +
    art +
    "</div>"
  );
}
function ring(v) {
  return (
    '<svg viewBox="0 0 74 38"><g fill="none" stroke-width="6" stroke-linecap="round"><path stroke="#e1e9ee" d="M6 34a31 31 0 0 1 62 0"/><path stroke="#0c8976" stroke-dasharray="' +
    v * 97.4 +
    ' 100" d="M6 34a31 31 0 0 1 62 0"/></g></svg>'
  );
}
function render() {
  if (!snap) return;
  document
    .querySelectorAll("nav button")
    .forEach((e) => e.classList.toggle("active", e.dataset.tab === tab));
  $("title").textContent = {
    timeline: "Mission timeline",
    resources: "Station resources",
    network: "Project network",
    audit: "Decision log",
  }[tab];
  $("sub").textContent = d.scenario_id + "  /  " + stamp(snap.current_time_min);
  let m = snap.metrics;
  const bar = snap.lanes
    .filter((x) => x.type === "CREW")
    .map((x, j) => {
      let v = Math.min(35, (35 * x.work[day]) / x.cap);
      return (
        '<rect x="' +
        j * 10 +
        '" y="' +
        (36 - v) +
        '" width="7" height="' +
        v +
        '" rx="2" fill="#4682a4"/>'
      );
    })
    .join("");
  $("metrics").innerHTML =
    metric(
      "Robustness",
      pct(m.robustness_est),
      "95% CI &nbsp; " + m.ci_95.map(pct).join(" – "),
      ring(m.robustness_est),
    ) +
    metric(
      "Scheduled tasks",
      snap.assignments.length +
        " <small>/ " +
        d.projects.flatMap((p) => p.activities).length +
        "</small>",
      (result?.dropped_optional_projects.length ?? "…") +
        " optional projects omitted",
    ) +
    metric(
      "Tail loss",
      m.cvar_95_loss.toFixed(1) + " <small>min</small>",
      "CVaR 95% · " + m.mc_samples + " samples",
    ) +
    metric(
      "Workload balance",
      pct(m.wellness),
      "Day " + (day + 1) + " crew loads at right",
      '<svg viewBox="0 0 76 38">' + bar + "</svg>",
    );
  let dif = result?.diff_summary;
  $("diff").innerHTML = dif
    ? "<details><summary><b>Replanned</b> &nbsp; " +
      dif.length +
      " changes &nbsp; · &nbsp; Churn " +
      pct(result.churn_score) +
      " &nbsp; · &nbsp; Robustness " +
      pct(result.robustness_before) +
      " → " +
      pct(result.robustness_after) +
      " &nbsp; · &nbsp; " +
      result.locked_activity_count +
      " locked &nbsp; · &nbsp; " +
      snap.faults.length +
      ' faults</summary><div class="scroll"><table><tr><th>Task</th><th>Before</th><th>After</th><th>Event</th></tr>' +
      dif
        .map(
          (x) =>
            "<tr><td>" +
            esc(x.activity_id) +
            "</td><td>" +
            stamp(x.old_start) +
            " " +
            esc(x.old_crew) +
            "</td><td>" +
            stamp(x.new_start) +
            " " +
            esc(x.new_crew) +
            "</td><td>" +
            esc(x.reason) +
            "</td></tr>",
        )
        .join("") +
      "</table></div></details>"
    : "";
  if (tab === "timeline") timeline();
  if (tab === "resources") resources();
  if (tab === "network") network();
  if (tab === "audit") audit();
}
function timeline() {
  const start = day * 1440 + (full ? 0 : 360),
    len = full ? 1440 : 840;
  const span = (a, b) =>
    "left:" +
    (100 * (a - start)) / len +
    "%;width:" +
    (100 * (b - a)) / len +
    "%;";
  const band = (a, b, cl, tip = "") =>
    '<i title="' +
    esc(tip) +
    '" class="' +
    cl +
    '" style="' +
    span(a, b) +
    '"></i>';
  const track = (label, html, cl = "") =>
    '<div class="track ' +
    cl +
    '"><div class="name">' +
    label +
    '</div><div class="lane">' +
    html +
    "</div></div>";
  const eclipse = d.windows.capacity_profiles
    .filter((r) => r.reason === "ORBITAL_ECLIPSE")
    .flatMap((r) => r.intervals);
  const comm = snap.windows.find((r) => r.type === "COMMS")?.intervals || [];
  const strips = (ranges, cl) =>
    ranges.map(([l, h]) => band(l, h, cl)).join("");
  let body = track(
    "UTC / DAY " + (day + 1),
    Array.from(
      { length: len / 60 },
      (_, j) =>
        '<span class="tick" style="left:' +
        (j * 6000) / len +
        '%">' +
        clock(start + j * 60) +
        "</span>",
    ).join(""),
    "axis",
  );
  body +=
    track("ECLIPSE", strips(eclipse, "band"), "tiny") +
    track(
      "COMMS OPEN",
      strips(comm, "band").replaceAll('style="', 'style="background:#36af94;'),
      "tiny",
    );
  for (const lane of snap.lanes) {
    const crew = lane.type === "CREW";
    let label = crew
      ? '<span class="avatar">' +
        esc(lane.id) +
        "</span><div>" +
        esc(lane.name).replace("_", " ") +
        "<small>" +
        lane.work[day] +
        " / " +
        lane.cap +
        " min</small></div>"
      : esc(lane.id);
    let html = strips(eclipse, "shade");
    for (let b of d.windows.protected_blocks.filter(
      (b) => b.crew_id === lane.id,
    )) {
      let s = day * 1440 + b.start_min_of_day;
      html += band(s, s + b.dur_min, "block", b.block);
    }
    for (let g of snap.setups.filter((g) => g.resource_id === lane.id))
      html += band(
        g.start,
        g.end,
        "gap",
        g.kind + " · " + (g.end - g.start) + " min",
      );
    if (result?.diff_summary && before) {
      for (let x of before.lanes.find((a) => a.id === lane.id)?.items || [])
        if (result.diff_summary.some((r) => r.activity_id === x.activity_id))
          html += band(x.start, x.end, "before");
    }
    for (let x of lane.items) {
      if (x.end <= start || x.start >= start + len) continue;
      let id = esc(x.activity_id),
        bg = color(x.activity_id),
        tip =
          id +
          " · " +
          clock(x.start) +
          "–" +
          clock(x.end) +
          " · P05–95 " +
          clock(x.p05) +
          "–" +
          clock(x.p95);
      if (snap.faults.some((f) => f.activity_id === x.activity_id))
        tip = "⚠ " + tip;
      let moved = result?.diff_summary?.some(
        (r) => r.activity_id === x.activity_id,
      );
      html +=
        '<i class="whisk" style="' +
        span(x.p05, x.p95) +
        "background:" +
        bg +
        '"></i><button title="' +
        tip +
        '" aria-label="' +
        tip +
        '" data-id="' +
        id +
        '" class="bar ' +
        (x.perishable ? "hot " : "") +
        (moved ? "moved" : "") +
        '" style="' +
        span(x.start, x.end) +
        "background:" +
        bg +
        '">' +
        (tip.startsWith("⚠") ? "⚠ " : x.locked ? "◆ " : "") +
        id.replace(/-\d+-/, " ") +
        "</button>";
    }
    html +=
      band(0, snap.current_time_min, "past") +
      band(snap.current_time_min, snap.current_time_min, "now");
    body += track(label, html, crew ? "" : "hw");
  }
  $("page").innerHTML =
    '<section class="panel"><div class="row"><div class="group"><h2>Crew & hardware</h2><span class="pill">' +
    snap.lanes.length +
    ' lanes</span></div><div class="group"><div class="segment">' +
    Array.from(
      { length: Math.ceil(snap.horizon_min / 1440) },
      (_, j) =>
        '<button data-day="' +
        j +
        '" class="' +
        (j === day ? "on" : "") +
        '">D' +
        (j + 1) +
        "</button>",
    ).join("") +
    '</div><button id="zoom">' +
    (full ? "Shift hours" : "Full day") +
    '</button><button id="step">+30 min</button><button id="export" aria-label="Export plan">↓ JSON</button></div></div><div class="scroll"><div class="chart" style="--step:' +
    6000 / len +
    '%">' +
    body +
    '</div></div><div class="legend">' +
    ["Biology", "Systems", "Medical", "Fieldwork", "Robotics"]
      .map(
        (t, j) =>
          '<span><i style="background:' + colors[j] + '"></i>' + t + "</span>",
      )
      .join("") +
    '<span><i class="rest"></i>Protected</span><span><i style="background:#f1b043"></i>Setup / flush</span><span>▥ P05–95</span><span>🟠 Perishable edge</span><span>◆ Locked</span></div></section><section class="split"><div class="panel" id="reason"></div><div class="panel"><div class="row"><h2>Risk drivers</h2><div class="group"><button id="compare">Compare shocks</button><button id="assess">Evaluate × 2,000</button></div></div>' +
    comparison +
    '<div class="list">' +
    snap.metrics.top_risk_activities
      .slice(0, 5)
      .map(
        (r) =>
          '<button data-id="' +
          esc(r.activity_id) +
          '">' +
          esc(r.activity_id) +
          "<small>" +
          pct(r.failure_contrib) +
          " of failed runs ↗</small></button>",
      )
      .join("") +
    '</div><p class="pad muted">A run may involve several failures. Select a task to inspect its margin.</p></div></section>';
  document.querySelectorAll("[data-day]").forEach(
    (e) =>
      (e.onclick = () => {
        day = +e.dataset.day;
        render();
      }),
  );
  $("zoom").onclick = () => {
    full = !full;
    timeline();
  };
  $("export").disabled = working || !snap.plan_revision;
  $("export").onclick = async () => {
    const displayed = snap;
    if (working || !displayed.plan_revision) return;
    let plan;
    try {
      plan = await api("schedule/export?mission_revision=" + displayed.mission_revision +
                       "&plan_revision=" + displayed.plan_revision);
    } catch (e) {
      message(e.message, true);
      return;
    }
    if (working || displayed !== snap) return;
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([JSON.stringify(plan, null, 2)],
                                            { type: "application/json" }));
    link.download = "chronos-plan.json";
    link.click();
    URL.revokeObjectURL(link.href);
  };
  $("step").onclick = () =>
    job("Advancing clock", async () => {
      const update = await api("simulate/step", {
        delta_min: Math.min(30, snap.horizon_min - snap.current_time_min),
      });
      if (update.requires_replan) {
        before = snap;
        d = (await api("session")).scenario;
        result = await api("schedule/reoptimize", {
          current_time_min: update.current_time_min,
          seed,
          time_budget_sec: 5,
        });
      }
      snap = await committedSnapshot();
      day = Math.min(
        Math.ceil(snap.horizon_min / 1440) - 1,
        Math.floor(snap.current_time_min / 1440),
      );
      render();
    });
  $("compare").onclick = () =>
    job(
      "Comparing the same schedule with and without shared delays",
      async () => {
        const a = await api("schedule/evaluate", {
          num_samples: 1000,
          seed: 99101,
          include_correlated_shocks: false,
        });
        const b = await api("schedule/evaluate", {
          num_samples: 1000,
          seed: 99101,
          include_correlated_shocks: true,
        });
        comparison =
          '<div class="pad"><h3>Shared delays · 1,000 runs per model</h3><table><tr><th>Model</th><th>Success</th><th>Tail loss</th></tr>' +
          [a, b]
            .map(
              (r, j) =>
                "<tr><td>" +
                (j ? "Correlated" : "Independent") +
                "</td><td>" +
                pct(r.robustness) +
                "</td><td>" +
                r.cvar_95_loss.toFixed(1) +
                " min</td></tr>",
            )
            .join("") +
          "</table></div>";
        snap = await committedSnapshot();
        render();
      },
    );
  $("assess").onclick = () =>
    job("Sampling correlated durations", async () => {
      await api("schedule/evaluate", { num_samples: 2000, seed: 99101 });
      snap = await committedSnapshot();
      render();
    });
  document
    .querySelectorAll("[data-id]")
    .forEach((e) => (e.onclick = () => inspect(e.dataset.id, true)));
  if (result)
    inspect(
      selected ||
        snap.metrics.top_risk_activities[0]?.activity_id ||
        snap.assignments[0]?.activity_id,
    );
}
async function inspect(id, scroll = false) {
  if (!id) return;
  const displayed = snap;
  selected = id;
  const why = await api(
    "schedule/explain?activity_id=" + encodeURIComponent(id),
  );
  if (displayed !== snap || !$("reason") || id !== selected) return;
  document
    .querySelectorAll(".bar")
    .forEach((e) => e.classList.toggle("focus", e.dataset.id === id));
  $("reason").innerHTML =
    '<div class="row"><h2>' +
    esc(id) +
    '</h2><span class="pill">Decision trace</span></div><div class="pad"><b>' +
    esc(why.placement_summary) +
    "</b><p>" +
    esc(why.critical_chain?.join(" → ")) +
    "</p><ul>" +
    why.binding_constraints.map((t) => "<li>" + esc(t) + "</li>").join("") +
    '</ul><div class="note">' +
    esc(why.risk_note) +
    "</div><h3>What if?</h3>" +
    why.counterfactuals
      .map(
        (c) =>
          "<p>" +
          esc(c.change) +
          (c.delta_mean_min == null
            ? ""
            : " · " + c.delta_mean_min + " min on average") +
          "</p>",
      )
      .join("") +
    "</div>";
  if (scroll)
    $("reason").scrollIntoView({ behavior: "smooth", block: "nearest" });
}
function resources() {
  const horizon = snap.horizon_min;
  let html =
    '<div class="stack"><section class="panel"><div class="row"><h2>Crew hours & fatigue</h2><small>Work / daily cap · peak modeled fatigue</small></div><div class="scroll"><table><tr><th>Crew</th>' +
    Array.from(
      { length: Math.ceil(horizon / 1440) },
      (_, i) => "<th>Day " + (i + 1) + "</th>",
    ).join("") +
    "<th>Peak</th></tr>";
  for (let c of snap.lanes.filter((v) => v.type === "CREW")) {
    html +=
      "<tr><td>" +
      esc(c.id) +
      "</td>" +
      c.work
        .map(
          (t) =>
            '<td style="background:rgba(25,153,136,' +
            (t / c.cap) * 0.28 +
            ')">' +
            (t / 60).toFixed(1) +
            ' h <meter min="0" max="' +
            c.cap +
            '" value="' +
            t +
            '"></meter></td>',
        )
        .join("") +
      "<td>" +
      pct(Math.max(0, ...c.fatigue.map((x) => x[1]))) +
      "</td></tr>";
  }
  html += "</table></div></section>";
  for (let [id, curves] of Object.entries(snap.resource_curves)) {
    let top = Math.max(
      1,
      ...Object.values(curves)
        .flat()
        .map((r) => r[1]),
    );
    const y = (v) => 116 - (108 * v) / top;
    let plot = "";
    for (let [name, c] of Object.entries(curves)) {
      let points = c
        .map(
          ([t, v], j) =>
            (t * 1000) / horizon +
            "," +
            y(v) +
            " " +
            ((c[j + 1]?.[0] ?? horizon) * 1000) / horizon +
            "," +
            y(v),
        )
        .join(" ");
      plot +=
        '<polyline stroke="' +
        (name === "capacity" ? "#d47432" : "#0b8976") +
        '" points="' +
        points +
        '"/>';
    }
    let v = curves.inventory || curves.load;
    html +=
      '<section class="panel"><div class="row"><h2>' +
      esc(id) +
      '</h2><span class="muted">' +
      (curves.inventory
        ? "Remaining " + v.at(-1)[1]
        : "Peak load " +
          Math.max(...v.map((x) => x[1])) +
          " · capacity " +
          top +
          " in orange") +
      '</span></div><div class="pad"><svg viewBox="0 0 1000 120" preserveAspectRatio="none" class="plot">' +
      plot +
      '</svg><div class="row muted"><span>Day 1 · 00:00</span><span>Mission end</span></div></div></section>';
  }
  $("page").innerHTML = html + "</div>";
}
const options = (values, v) =>
  values
    .map(
      (x) =>
        "<option " +
        (x === v ? "selected" : "") +
        ' value="' +
        esc(x) +
        '">' +
        esc(x) +
        "</option>",
    )
    .join("");
function network() {
  let p = d.projects[project];
  if (!p) return;
  const nodes = p.activities.map((a) => {
    let x = snap.assignments.find((x) => x.activity_id === a.activity_id),
      m = a.modes.find((m) => x?.mode_id === m.mode_id) || a.modes[0];
    return (
      '<button class="node" data-edit="' +
      esc(a.activity_id) +
      '">' +
      esc(a.activity_id) +
      "<small>" +
      esc(m.mode_id) +
      " · " +
      esc(m.duration_dist.type) +
      "</small><small>" +
      (x ? stamp(x.planned_start_min) : "Omitted") +
      " · Edit ↗</small></button>"
    );
  });
  let levels = {},
    i = 0;
  while (Object.keys(levels).length < nodes.length && i++ < nodes.length + 1) {
    for (let a of p.activities) {
      let pred = p.temporal_constraints.filter((e) => e.tgt === a.activity_id);
      if (pred.every((e) => e.src in levels))
        levels[a.activity_id] = Math.max(
          0,
          ...pred.map((e) => levels[e.src] + 1),
        );
    }
  }
  let rows = {},
    pos = p.activities.map((a) => {
      let col = levels[a.activity_id] || 0,
        row = rows[col] || 0;
      rows[col] = row + 1;
      return [20 + col * 290, 20 + row * 132];
    });
  const loc = (id) => pos[p.activities.findIndex((a) => a.activity_id === id)];
  let graph =
    '<div style="position:relative;min-width:' +
    (Math.max(...pos.map((v) => v[0])) + 210) +
    "px;height:" +
    (Math.max(...pos.map((v) => v[1])) + 120) +
    'px"><svg width="100%" height="100%">';
  for (let e of p.temporal_constraints) {
    let [x, y] = loc(e.src),
      [u, v] = loc(e.tgt);
    x += 175;
    y += 41;
    v += 41;
    graph +=
      '<path d="M' +
      x +
      " " +
      y +
      " C " +
      (x + 58) +
      " " +
      y +
      " " +
      (u - 58) +
      " " +
      v +
      " " +
      u +
      " " +
      v +
      '" fill="none" stroke="#879caf" stroke-width="2"/><text x="' +
      (u - 51) +
      '" y="' +
      (v - 7) +
      '" font-size="12" fill="#455973">' +
      esc(e.type) +
      " →</text>";
  }
  graph +=
    "</svg>" +
    nodes
      .map((el, j) =>
        el.replace(
          "<button",
          '<button style="position:absolute;left:' +
            pos[j][0] +
            "px;top:" +
            pos[j][1] +
            'px;width:175px"',
        ),
      )
      .join("") +
    "</div>";
  $("page").innerHTML =
    '<section class="panel"><div class="row"><select id="project">' +
    d.projects
      .map(
        (x, j) =>
          '<option value="' +
          j +
          '" ' +
          (j === project ? "selected" : "") +
          ">" +
          esc(x.name) +
          "</option>",
      )
      .join("") +
    '</select><span class="pill">' +
    (p.mandatory ? "Mandatory" : "Optional") +
    " · " +
    p.priority_weight +
    ' points</span><button id="add">＋ Add science</button></div><div class="graph">' +
    graph +
    '</div><div class="scroll"><table><tr><th>From → To</th><th>Relation</th><th>Minimum lag</th><th>Maximum</th><th>Same day</th></tr>' +
    p.temporal_constraints
      .map(
        (e) =>
          "<tr><td>" +
          esc(e.src) +
          " → " +
          esc(e.tgt) +
          "</td><td>" +
          esc(e.type) +
          "</td><td>" +
          esc(e.min_lag_dist.type) +
          " · " +
          esc(Object.values(e.min_lag_dist.params).join(" / ")) +
          "</td><td>" +
          (e.max_lag ?? "∞") +
          "</td><td>" +
          (e.same_day ? "Yes" : "No") +
          "</td></tr>",
      )
      .join("") +
    "</table></div></section>";
  $("project").onchange = (e) => {
    project = +e.target.value;
    network();
  };
  document
    .querySelectorAll("[data-edit]")
    .forEach(
      (el) =>
        (el.onclick = () =>
          edit(p.activities.find((a) => a.activity_id === el.dataset.edit))),
    );
  $("add").onclick = () => inject("OPPORTUNISTIC_SCI");
}
async function audit() {
  let { entries } = await api("logs");
  if (tab !== "audit") return;
  $("page").innerHTML =
    '<section class="panel scroll"><table><tr><th>ID</th><th>Time</th><th>Type</th><th>Decision</th></tr>' +
    entries
      .reverse()
      .map(
        (x) =>
          "<tr><td>" +
          x.id +
          "</td><td>" +
          stamp(x.time_min) +
          "</td><td>" +
          esc(x.kind) +
          "</td><td><details><summary>" +
          esc(x.message) +
          '</summary><code style="overflow-wrap:anywhere">' +
          esc(JSON.stringify(x.data)) +
          "</code></details></td></tr>",
      )
      .join("") +
    "</table></section>";
}
const field = (name, label, value, type = "number") =>
  "<label>" +
  esc(label) +
  '<input id="' +
  name +
  '" type="' +
  type +
  '" value="' +
  esc(value) +
  '" required step="any"></label>';
const select = (name, label, values, v) =>
  "<label>" +
  esc(label) +
  '<select id="' +
  name +
  '">' +
  options(values, v) +
  "</select></label>";
const val = (id) => $(id).value,
  num = (id) => +val(id);
function modal(title, body, submit, fn) {
  $("modalTitle").textContent = title;
  $("editor").innerHTML =
    body + '<button class="primary">' + submit + "</button>";
  $("editor").onsubmit = (e) => {
    e.preventDefault();
    $("modal").close();
    fn();
  };
  $("modal").showModal();
}
function edit(a) {
  if (snap.current_time_min > 0)
    return message(
      "Reset the scenario before editing the baseline. Current work is locked.",
      true,
    );
  let modes = a._modes || a.modes;
  let m = modes[0],
    dist;
  modal(
    "Edit " + a.activity_id,
    select(
      "mode",
      "Execution mode",
      modes.map((m) => m.mode_id),
    ) +
      select("family", "Duration family", Object.keys(demo.examples)) +
      '<div id="params" class="stack"></div><small>Locks this mode and rebuilds the baseline. Leave bounds blank for natural support.</small>',
    "Apply & optimize",
    () => {
      const get = (p, path) =>
        Object.fromEntries(
          Object.entries(p).map(([k, v]) => [
            k,
            Array.isArray(v)
              ? val(path + k)
                  .split(",")
                  .map(Number)
              : num(path + k),
          ]),
        );
      let params =
        dist.type === "mixture"
          ? {
              components: dist.params.components.map((c, j) => ({
                weight: num("w" + j),
                dist: { ...c.dist, params: get(c.dist.params, "c" + j) },
              })),
            }
          : get(dist.params, "p");
      let duration_dist = { type: dist.type, params };
      if (val("lo") && val("hi")) duration_dist.bounds = [num("lo"), num("hi")];
      a._modes = modes;
      a.modes = [{ ...m, duration_dist }];
      job("Updating mode and uncertainty", () => plan(true));
    },
  );
  function params() {
    const fields = (p, path) =>
      Object.entries(p)
        .map(([k, v]) =>
          field(path + k, k, v, Array.isArray(v) ? "text" : "number"),
        )
        .join("");
    dist =
      val("family") === m.duration_dist.type
        ? m.duration_dist
        : demo.examples[val("family")];
    $("params").innerHTML =
      (dist.type === "mixture"
        ? dist.params.components
            .map(
              (c, j) =>
                field("w" + j, c.dist.type + " weight", c.weight) +
                fields(c.dist.params, "c" + j),
            )
            .join("")
        : fields(dist.params, "p")) +
      field("lo", "Lower bound", dist.bounds?.[0]).replace("required", "") +
      field("hi", "Upper bound", dist.bounds?.[1]).replace("required", "");
  }
  $("mode").onchange = () => {
    m = modes.find((x) => x.mode_id === val("mode"));
    $("family").value = m.duration_dist.type;
    params();
  };
  $("family").onchange = params;
  $("mode").onchange();
}
$("configure").onclick = () =>
  modal(
    "Plan settings",
    field("seed", "Sampling seed", seed) +
      select(
        "policy",
        "Dispatch policy",
        ["REACTIVE_ORDER", "EARLIEST_SAFE_ASAP", "FIXED_BUFFER"],
        policy,
      ) +
      '<label><span><input type="checkbox" id="fatigue" ' +
      (fatigue ? "checked" : "") +
      "> Model fatigue and duration coupling</span></label>",
    "Apply & optimize",
    () => {
      seed = num("seed");
      policy = val("policy");
      fatigue = $("fatigue").checked;
      job("Updating policy", () => plan());
    },
  );
function inject(type = "CREW_UNAVAILABLE") {
  let now = snap.current_time_min,
    idx = Date.now().toString(36);
  modal(
    "Inject disruption",
    select(
      "kind",
      "Event",
      [
        "CREW_UNAVAILABLE",
        "RESOURCE_OUTAGE",
        "ACTIVITY_OVERRUN",
        "OPPORTUNISTIC_SCI",
        "POWER_DERATING",
      ],
      type,
    ) + '<div class="stack" id="fields"></div><small id="eventnote"></small>',
    "Inject & replan",
    () => {
      let kind = val("kind"),
        t = num("epoch"),
        p;
      if (kind === "CREW_UNAVAILABLE")
        p = {
          crew_id: val("target"),
          start: t,
          end: t + num("duration"),
          reason: "ILLNESS",
        };
      if (kind === "RESOURCE_OUTAGE")
        p = { resource_id: val("target"), start: t, end: t + num("duration") };
      if (kind === "POWER_DERATING")
        p = {
          resource_id: val("target"),
          profile: [
            { start: t, end: t + num("duration"), capacity: num("cap") },
          ],
        };
      if (kind === "ACTIVITY_OVERRUN") {
        const x = snap.assignments.find((x) => x.activity_id === val("target"));
        p = {
          activity_id: x.activity_id,
          ref_start_min: x.planned_start_min,
          actual_end: x.planned_end_min + num("duration"),
          overrun_min: num("duration"),
        };
      }
      if (kind === "OPPORTUNISTIC_SCI") {
        let m = num("duration"),
          h = num("expiry");
        p = {
          expiry: h,
          project_def: {
            project_id: "P-" + idx,
            name: val("science"),
            mandatory: false,
            priority_weight: num("weight"),
            omission_penalty: 0,
            release_min: t,
            due_min: h,
            temporal_constraints: [],
            activities: [
              {
                activity_id: "SCI-" + idx,
                zone: val("zone"),
                preemptible: true,
                same_shift: true,
                load_kappa: 1,
                tags: [],
                latent_factor: null,
                rho: 0,
                modes: [
                  {
                    mode_id: "STD",
                    crew_count: 1,
                    skills: [val("skill")],
                    duration_dist: {
                      type: "triangular",
                      params: { a: m * 0.75, m, b: m * 1.35 },
                    },
                    unary_resources: [],
                    cumulative: {},
                    consumables: {},
                    failure_prob: 0,
                  },
                ],
              },
            ],
          },
        };
      }
      job("Locking past work and repairing the schedule", () =>
        plan(false, {
          event_id: "UI-" + idx,
          time_min: t,
          event_type: kind,
          payload: p,
        }),
      );
    },
  );
  function fields() {
    const kind = val("kind"),
      crew = kind === "CREW_UNAVAILABLE",
      out = kind === "RESOURCE_OUTAGE",
      power = kind === "POWER_DERATING",
      over = kind === "ACTIVITY_OVERRUN";
    const choices = crew
      ? d.crew.map((x) => x.crew_id)
      : over
        ? snap.assignments
            .filter((x) => x.planned_end_min > now)
            .map((x) => x.activity_id)
        : d.resources
            .filter((x) => x.class === (power ? "CUMULATIVE" : "UNARY"))
            .map((x) => x.resource_id);
    let time = crew && now <= 2880 && d.horizon_min > 2880 ? 2880 : now;
    $("fields").innerHTML =
      (kind === "OPPORTUNISTIC_SCI"
        ? field("science", "Project name", "Aurora imaging", "text") +
          select("skill", "Skill", [
            ...new Set(
              d.crew.flatMap((c) =>
                Array.isArray(c.skills) ? c.skills : c.skills.split("|"),
              ),
            ),
          ]) +
          field("zone", "Module", "CUPOLA", "text") +
          field("weight", "Value", 110) +
          field("expiry", "Expiry minute", d.horizon_min)
        : select(
            "target",
            crew ? "Crew member" : over ? "Activity" : "Resource",
            choices,
            crew ? choices[1] : choices[0],
          )) +
      field("epoch", "Decision minute", time) +
      field(
        "duration",
        over ? "Extra minutes" : "Duration in minutes",
        crew ? 1440 : out ? 210 : 45,
      ) +
      (power ? field("cap", "Maximum capacity", 7) : "");
    function update() {
      if (over)
        $("epoch").value = Math.max(
          now,
          snap.assignments.find((x) => x.activity_id === val("target"))
            ?.planned_start_min || now,
        );
      $("eventnote").textContent =
        "At " +
        stamp(num("epoch")) +
        " · All started work will be locked. Reset by reloading the scenario.";
    }
    if (over) $("target").onchange = update;
    $("epoch").oninput = update;
    update();
  }
  $("kind").onchange = fields;
  fields();
}
$("inject").onclick = () => inject();
async function boot() {
  const token = generation;
  let session = await api("session");
  if (token !== generation) return;
  mission = session.mission_revision;
  if (!session.plan?.assignments) return start("starter");
  const initial = await api("demo");
  if (token !== generation) return;
  const current = await committedSnapshot();
  if (token !== generation) return;
  if (current.plan_revision && current.plan_revision !== session.plan.plan_revision) return boot();
  demo = initial;
  d = session.scenario;
  result = session.plan;
  policy = session.policy;
  fatigue = session.fatigue;
  snap = current;
  $("scenario").value = d.scenario_id.startsWith("SYNTHETIC")
    ? "synthetic"
    : d.scenario_id === demo.scenario.scenario_id
      ? "starter"
      : "file";
  day = Math.min(
    Math.ceil(snap.horizon_min / 1440) - 1,
    Math.floor(snap.current_time_min / 1440),
  );
  $("signal").textContent = "System online";
  render();
}
boot().catch((e) => message(e.message, true));
$("reset").onclick = () =>
  modal(
    "Reset mission",
    "<p>Start a fresh baseline and clear the current mission clock and disruptions?</p>",
    "Reset",
    () => {
      if ($("scenario").value === "file") $("file").click();
      else start($("scenario").value);
    },
  );
