/* Pure Vanilla JS for WhatsApp Web UI & HTML5 Canvas Data Analysis */

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const ct = res.headers.get("content-type") || "";
  const body = ct.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) throw new Error(body?.error || body || `HTTP ${res.status}`);
  return body;
}

function regionFlag(code) {
  if (!code || code.length !== 2) return "🌐";
  return [...code.toUpperCase()].map(c => String.fromCodePoint(127397 + c.charCodeAt(0))).join("");
}

function formatRegionCheck(info) {
  if (info.bulk) {
    const flags = info.results.map(r => `${regionFlag(r.region_code)} ${r.region_code || "?"}`).join(", ");
    return {
      ok: info.valid_count === info.total && info.total > 0,
      text: `${info.valid_count}/${info.total} valid (${flags}) • Default: ${info.default_region}`,
    };
  }
  const flag = regionFlag(info.region_code);
  if (info.valid) {
    const cc = info.country_code ? `+${info.country_code}` : "";
    const loc = info.location && info.location !== info.country_name ? ` • ${info.location}` : "";
    return {
      ok: true,
      text: `${flag} ${info.country_name || info.region_code} (${info.region_code} ${cc})${loc} • ${info.number_type} • ${info.e164}`,
    };
  }
  return {
    ok: false,
    text: `${flag} ${info.error || "Invalid number"} (Region: ${info.region_code || info.default_region})`,
  };
}

function bindLiveRegionCheck(inputEl, hintEl, shouldCheck = () => true, onResult = null) {
  let timer = null;
  const run = async () => {
    const val = inputEl.value.trim();
    if (!val || !shouldCheck(val)) {
      hintEl.classList.add("hidden");
      return;
    }
    try {
      const info = await api(`/api/phone/check?phone=${encodeURIComponent(val)}`);
      const formatted = formatRegionCheck(info);
      hintEl.textContent = formatted.text;
      hintEl.className = `region-hint ${formatted.ok ? "ok" : "warn"}`;
      if (onResult) onResult(info);
    } catch {
      hintEl.classList.add("hidden");
    }
  };
  inputEl.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(run, 180);
  });
  return run;
}

const state = {
  chats: [],
  contacts: [],
  groups: [],
  templates: [],
  jobs: [],
  analytics: null,
  activeChatId: null,
  adHocChat: null,
  filter: "all",
  uploadedMediaPath: "",
  uploadedMediaName: "",
  defaultRegion: "US",
  lastSearchPhoneInfo: null,
};

function showToast(msg, isError = false) {
  const el = document.getElementById("composerToast");
  el.textContent = msg;
  el.className = `wa-toast${isError ? " err" : ""}`;
  setTimeout(() => el.classList.add("hidden"), 4500);
}

function formatTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(11, 16);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function tickHtml(status) {
  if (status === "sent") return `<span class="tick-sent" title="Delivered">✓✓</span>`;
  if (status === "sending") return `<span title="Sending">✓</span>`;
  if (status === "failed") return `<span class="tick-failed" title="Failed">⚠</span>`;
  if (status === "skipped") return `<span title="Opted Out (Skipped)">⊘</span>`;
  if (status === "cancelled") return `<span title="Cancelled">✕</span>`;
  return `<span title="Scheduled / Pending">🕒</span>`;
}

function statusPill(status) {
  if (["completed", "sent"].includes(status)) return `<span class="pill pill-ok">${status}</span>`;
  if (["failed", "cancelled"].includes(status)) return `<span class="pill pill-err">${status}</span>`;
  if (["running", "partial_failure", "sending"].includes(status)) return `<span class="pill pill-warn">${status}</span>`;
  return `<span class="pill">${status}</span>`;
}

function initials(name) {
  return (name || "?").trim().split(/\s+/).slice(0, 2).map(w => w[0]?.toUpperCase() || "").join("") || "?";
}

function getActiveChat() {
  if (state.adHocChat && state.adHocChat.id === state.activeChatId) return state.adHocChat;
  return state.chats.find(c => c.id === state.activeChatId) || null;
}

async function refreshAll() {
  try {
    const [health, chats, contacts, groups, templates, jobs, analytics] = await Promise.all([
      api("/api/health"),
      api("/api/chats"),
      api("/api/contacts"),
      api("/api/groups"),
      api("/api/templates"),
      api("/api/jobs"),
      api("/api/analytics"),
    ]);

    state.chats = chats;
    state.contacts = contacts;
    state.groups = groups;
    state.templates = templates;
    state.jobs = jobs;
    state.analytics = analytics;
    if (health.default_country_code) state.defaultRegion = health.default_country_code;

    const dot = document.getElementById("workerDot");
    dot.className = `status-dot ${health.scheduler_running ? "dot-ok" : "dot-warn"}`;
    document.getElementById("workerLabel").textContent = health.scheduler_running ? "Active" : "Paused";

    const pendingCount = jobs.filter(j => j.status === "scheduled" || j.status === "running").length;
    const badge = document.getElementById("railPendingBadge");
    badge.textContent = pendingCount;
    badge.classList.toggle("hidden", pendingCount === 0);

    renderChatList();
    renderActiveChat();
    renderJobsTable();
    renderContactsAndGroups();
    renderTemplates();
    renderAnalytics();
  } catch (err) {
    console.error("Refresh error:", err);
  }
}

function renderChatList() {
  const query = document.getElementById("chatSearchInput").value.trim().toLowerCase();
  const listEl = document.getElementById("chatList");

  let items = [...state.chats];
  if (state.adHocChat && !items.some(c => c.id === state.adHocChat.id)) {
    items.unshift(state.adHocChat);
  }

  items = items.filter(c => {
    if (state.filter === "contact" && c.kind !== "contact" && c.kind !== "phone") return false;
    if (state.filter === "group" && c.kind !== "group" && c.kind !== "whatsapp_group") return false;
    if (state.filter === "scheduled" && !c.messages.some(m => m.status === "pending")) return false;
    if (!query) return true;
    return c.title.toLowerCase().includes(query) || c.subtitle.toLowerCase().includes(query);
  });

  let html = "";
  if (query && /^\+?\d[\d\s\-()]{5,}$/.test(query)) {
    const info = state.lastSearchPhoneInfo;
    const targetNum = info && info.valid && info.e164 ? info.e164 : query;
    const regionSub = info && info.valid
      ? `${regionFlag(info.region_code)} ${info.country_name} (${info.region_code}) • ${info.number_type}`
      : "Start instant or scheduled dispatch";
    html += `<div class="chat-row" onclick="openAdHocPhone('${targetNum.replace(/'/g, "")}')">
      <div class="avatar">+</div>
      <div class="chat-row-body">
        <div class="chat-row-top"><span class="chat-row-name">Message ${targetNum}</span></div>
        <div class="chat-row-sub">${regionSub}</div>
      </div>
    </div>`;
  }

  html += items.map(chat => {
    const last = chat.messages[chat.messages.length - 1];
    const avClass = chat.kind === "group" ? "av-group" : chat.kind === "whatsapp_group" ? "av-wa" : "";
    const preview = last
      ? `${tickHtml(last.status)} ${last.media_name ? "📎 " + last.media_name + " " : ""}${last.text || ""}`
      : chat.subtitle;
    return `<div class="chat-row ${chat.id === state.activeChatId ? "active" : ""}" onclick="selectChat('${chat.id.replace(/'/g, "\\'")}')">
      <div class="avatar ${avClass}">${initials(chat.title)}</div>
      <div class="chat-row-body">
        <div class="chat-row-top">
          <span class="chat-row-name">${chat.title}</span>
          <span class="chat-row-time">${last ? formatTime(last.timestamp) : ""}</span>
        </div>
        <div class="chat-row-sub">${preview}</div>
      </div>
    </div>`;
  }).join("");

  listEl.innerHTML = html || `<div class="muted" style="padding:18px;text-align:center;">No chats found. Click <b>Demo Data</b> or <b>+</b> above.</div>`;
}

window.selectChat = function (chatId) {
  state.activeChatId = chatId;
  renderChatList();
  renderActiveChat();
};

window.openAdHocPhone = function (phone) {
  const id = `phone:${phone}`;
  state.adHocChat = {
    id,
    kind: "phone",
    target_type: "phone",
    target_value: phone,
    title: phone,
    subtitle: "Direct Phone Dispatch",
    messages: [],
  };
  state.activeChatId = id;
  renderChatList();
  renderActiveChat();
};

function renderActiveChat() {
  const chat = getActiveChat();
  document.getElementById("chatWelcome").classList.toggle("hidden", Boolean(chat));
  document.getElementById("chatActive").classList.toggle("hidden", !chat);
  if (!chat) return;

  const av = document.getElementById("activeAvatar");
  av.textContent = initials(chat.title);
  av.className = `avatar ${chat.kind === "group" ? "av-group" : chat.kind === "whatsapp_group" ? "av-wa" : ""}`;
  document.getElementById("activeTitle").textContent = chat.title;
  document.getElementById("activeSubtitle").textContent = chat.opted_out
    ? `${chat.subtitle} • Opted Out (DND)`
    : chat.subtitle;

  const canvas = document.getElementById("chatMessages");
  if (!chat.messages.length) {
    canvas.innerHTML = `<div class="wa-date-pill">NEW CONVERSATION</div>
      <div class="wa-date-pill">Type a message below, attach media (📎), or click 🕒 to schedule a future reminder.</div>`;
    return;
  }

  canvas.innerHTML = `<div class="wa-date-pill">WHATSAPP AUTOMATION TIMELINE</div>` +
    chat.messages.map(m => {
      const isSched = m.status === "pending" && m.scheduled_at;
      const tag = m.recurrence && m.recurrence !== "none"
        ? `🕒 ${m.job_type.toUpperCase()} • ${m.recurrence} • ${m.engine}`
        : `${m.job_type === "reminder" ? "🔔" : m.job_type === "campaign" ? "📢" : "💬"} ${m.engine}`;

      let mediaHtml = "";
      if (m.media_name) {
        if (m.media_type === "image") {
          mediaHtml = `<img class="bubble-media-img" src="/api/media/${encodeURIComponent(m.media_name)}" alt="${m.media_name}" />`;
        } else {
          mediaHtml = `<div class="bubble-media-doc">📄 ${m.media_name}</div>`;
        }
      }

      const summaryNote = m.summary ? ` • ${m.summary.sent || 0}/${m.summary.total || 0} sent` : "";
      const schedNote = isSched ? `Sched ${formatTime(m.scheduled_at)} • ` : "";
      const errHtml = m.error ? `<div class="bubble-error">${m.error}</div>` : "";

      return `<div class="wa-bubble-row">
        <div class="wa-bubble">
          <div class="bubble-tag">${tag}${summaryNote}</div>
          ${mediaHtml}
          <div class="bubble-text">${escapeHtml(m.text || "")}</div>
          ${errHtml}
          <div class="bubble-meta">
            <span>${schedNote}${formatTime(m.timestamp)}</span>
            ${tickHtml(m.status)}
          </div>
        </div>
      </div>`;
    }).join("");

  canvas.scrollTop = canvas.scrollHeight;
}

function escapeHtml(str) {
  return str.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

document.getElementById("waComposeForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const chat = getActiveChat();
  if (!chat) return;

  const text = document.getElementById("waMessageInput").value.trim();
  const schedTime = document.getElementById("trayScheduleTime").value;
  const recurrence = document.getElementById("trayRecurrence").value;
  const tplVal = document.getElementById("trayTemplateSelect").value;
  const rawVars = document.getElementById("trayVariables").value.trim();

  if (!text && !state.uploadedMediaPath && !tplVal) {
    showToast("Type a message, pick a template, or attach media.", true);
    return;
  }

  let variables = {};
  if (rawVars) {
    try { variables = JSON.parse(rawVars); }
    catch { showToast("Template variables must be valid JSON.", true); return; }
  }

  try {
    const job = await api("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: `${chat.title} (${schedTime ? "Scheduled" : "Instant"})`,
        job_type: document.getElementById("activeJobTypeSelect").value,
        engine: document.getElementById("activeEngineSelect").value,
        target_type: chat.target_type,
        target_value: chat.target_value,
        message_body: text,
        template_id: tplVal ? Number(tplVal) : null,
        media_path: state.uploadedMediaPath || null,
        scheduled_at: schedTime || null,
        recurrence: schedTime ? recurrence : "none",
        variables,
        send_now: !schedTime,
      }),
    });

    document.getElementById("waMessageInput").value = "";
    state.uploadedMediaPath = "";
    state.uploadedMediaName = "";
    document.getElementById("trayFileInput").value = "";
    document.getElementById("trayFileStatus").textContent = "";
    showToast(schedTime ? `Scheduled job #${job.id} (${job.recurrence})` : `Dispatched job #${job.id}: ${job.status}`);
    await refreshAll();
  } catch (err) {
    showToast(err.message, true);
  }
});

document.getElementById("waMessageInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    document.getElementById("waComposeForm").requestSubmit();
  }
});

function toggleTray(sectionId, btnId) {
  const tray = document.getElementById("composeTray");
  const target = document.getElementById(sectionId);
  const wasHidden = target.classList.contains("hidden");
  document.querySelectorAll(".tray-section").forEach(s => s.classList.add("hidden"));
  document.querySelectorAll(".compose-icon-btn").forEach(b => b.classList.remove("active"));
  if (wasHidden) {
    tray.classList.remove("hidden");
    target.classList.remove("hidden");
    document.getElementById(btnId).classList.add("active");
  } else {
    tray.classList.add("hidden");
  }
}

document.getElementById("btnToggleSchedule").addEventListener("click", () => toggleTray("traySchedule", "btnToggleSchedule"));
document.getElementById("btnToggleTemplate").addEventListener("click", () => toggleTray("trayTemplate", "btnToggleTemplate"));
document.getElementById("btnToggleMedia").addEventListener("click", () => toggleTray("trayMedia", "btnToggleMedia"));

document.getElementById("clearScheduleBtn").addEventListener("click", () => {
  document.getElementById("trayScheduleTime").value = "";
  document.getElementById("trayRecurrence").value = "none";
});

document.getElementById("trayFileInput").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  try {
    const up = await api("/api/media/upload", { method: "POST", body: fd });
    state.uploadedMediaPath = up.path;
    state.uploadedMediaName = up.filename;
    document.getElementById("trayFileStatus").textContent = `Attached: ${file.name}`;
  } catch (err) {
    showToast(err.message, true);
  }
});

document.getElementById("clearMediaBtn").addEventListener("click", () => {
  state.uploadedMediaPath = "";
  state.uploadedMediaName = "";
  document.getElementById("trayFileInput").value = "";
  document.getElementById("trayFileStatus").textContent = "";
});

document.getElementById("trayTemplateSelect").addEventListener("change", () => {
  const id = Number(document.getElementById("trayTemplateSelect").value);
  const tpl = state.templates.find(t => t.id === id);
  if (tpl) document.getElementById("waMessageInput").value = tpl.body;
});

function renderJobsTable() {
  document.getElementById("jobsTbody").innerHTML = state.jobs.map(j => {
    const s = j.dispatch_summary || { sent: 0, total: 0 };
    return `<tr>
      <td>#${j.id}</td>
      <td>${j.title}</td>
      <td>${j.target_type}: ${j.target_value}</td>
      <td>${j.engine}</td>
      <td>${(j.scheduled_at || "").slice(0, 19).replace("T", " ")}</td>
      <td>${j.recurrence}</td>
      <td>${s.sent}/${s.total}</td>
      <td>${statusPill(j.status)}</td>
      <td>
        <button class="btn btn-sm btn-secondary" onclick="inspectJob(${j.id})">Inspect</button>
        <button class="btn btn-sm btn-primary" onclick="runJobNow(${j.id})">Run</button>
        <button class="btn btn-sm btn-danger" onclick="cancelJob(${j.id})">Cancel</button>
      </td>
    </tr>`;
  }).join("");
}

window.inspectJob = async function (jobId) {
  const job = await api(`/api/jobs/${jobId}`);
  const drawer = document.getElementById("jobDetailsDrawer");
  drawer.classList.remove("hidden");
  drawer.innerHTML = `<div class="page-head" style="margin-bottom:8px;">
    <strong>Job #${job.id}: ${job.title}</strong>
    <a class="btn btn-sm btn-secondary" href="/api/jobs/${job.id}/export">Export CSV</a>
  </div>
  <table>
    <thead><tr><th>Recipient</th><th>Target</th><th>Status</th><th>Attempts</th><th>Error</th></tr></thead>
    <tbody>${(job.items || []).map(it => `<tr>
      <td>${it.recipient_label}</td><td>${it.recipient_target}</td><td>${statusPill(it.status)}</td><td>${it.attempts}</td><td>${it.last_error || "-"}</td>
    </tr>`).join("")}</tbody>
  </table>`;
};

window.runJobNow = async function (id) { await api(`/api/jobs/${id}/run`, { method: "POST" }); await refreshAll(); };
window.cancelJob = async function (id) { await api(`/api/jobs/${id}/cancel`, { method: "POST" }); await refreshAll(); };

function renderContactsAndGroups() {
  document.getElementById("contactsTbody").innerHTML = state.contacts.map(c => `<tr>
    <td>${c.name}</td><td>${c.phone}</td><td>${(c.tags || []).join(", ")}</td>
    <td>${c.opted_out ? '<span class="pill pill-err">Opted Out</span>' : '<span class="pill pill-ok">Active</span>'}</td>
    <td>
      <button class="btn btn-sm btn-secondary" onclick="toggleOptOut(${c.id}, ${!c.opted_out})">${c.opted_out ? "Opt-In" : "Opt-Out"}</button>
      <button class="btn btn-sm btn-danger" onclick="deleteContact(${c.id})">Delete</button>
    </td>
  </tr>`).join("");

  document.getElementById("groupsTbody").innerHTML = state.groups.map(g => `<tr>
    <td>${g.name}</td><td>${g.member_count}</td><td>${g.description || "-"}</td>
    <td><button class="btn btn-sm btn-danger" onclick="deleteGroup(${g.id})">Delete</button></td>
  </tr>`).join("");

  document.getElementById("gmGroupSelect").innerHTML = state.groups.map(g => `<option value="${g.id}">${g.name}</option>`).join("");
  document.getElementById("gmContactSelect").innerHTML = state.contacts.map(c => `<option value="${c.id}">${c.name} (${c.phone})</option>`).join("");
}

window.toggleOptOut = async function (id, val) {
  await api(`/api/contacts/${id}/opt-out`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ opted_out: val }) });
  await refreshAll();
};
window.deleteContact = async function (id) { await api(`/api/contacts/${id}`, { method: "DELETE" }); await refreshAll(); };
window.deleteGroup = async function (id) { await api(`/api/groups/${id}`, { method: "DELETE" }); await refreshAll(); };

function renderTemplates() {
  const sel = document.getElementById("trayTemplateSelect");
  const cur = sel.value;
  sel.innerHTML = `<option value="">-- Select Template --</option>` +
    state.templates.map(t => `<option value="${t.id}">${t.name} (${t.category})</option>`).join("");
  if (cur) sel.value = cur;

  document.getElementById("templatesTbody").innerHTML = state.templates.map(t =>
    `<tr><td>${t.name}</td><td>${t.category}</td><td>${t.body}</td></tr>`
  ).join("");
}

// ============================================================================
// PURE HTML5 CANVAS DATA ANALYSIS CHARTS
// ============================================================================
function prepCanvas(canvas) {
  const rect = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const width = Math.max(300, rect.width || 420);
  const height = 240;
  canvas.width = width * dpr;
  canvas.height = height * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, width, height);
  return { ctx, width, height };
}

function themeColors() {
  const light = document.documentElement.getAttribute("data-theme") === "light";
  return {
    text: light ? "#111b21" : "#e9edef",
    muted: light ? "#667781" : "#8696a0",
    grid: light ? "#e2e8f0" : "#222e35",
  };
}

function drawStackedBarChart(canvasId, series) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const { ctx, width, height } = prepCanvas(canvas);
  const c = themeColors();
  const pad = { top: 20, right: 14, bottom: 32, left: 36 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  const totals = series.map(d => d.sent + d.pending + d.failed);
  const maxVal = Math.max(1, ...totals);

  ctx.strokeStyle = c.grid;
  ctx.fillStyle = c.muted;
  ctx.font = "11px Segoe UI, sans-serif";
  for (let i = 0; i <= 4; i++) {
    const y = pad.top + (plotH * i) / 4;
    ctx.beginPath(); ctx.moveTo(pad.left, y); ctx.lineTo(width - pad.right, y); ctx.stroke();
    const val = Math.round(maxVal * (1 - i / 4));
    ctx.fillText(String(val), 6, y + 4);
  }

  const slot = plotW / Math.max(1, series.length);
  const barW = Math.max(6, Math.min(22, slot * 0.65));

  series.forEach((d, idx) => {
    const x = pad.left + idx * slot + (slot - barW) / 2;
    let yCursor = pad.top + plotH;

    const segments = [
      { v: d.sent, color: "#00a884" },
      { v: d.pending, color: "#53bdeb" },
      { v: d.failed, color: "#ef4444" },
    ];
    segments.forEach(seg => {
      if (seg.v <= 0) return;
      const h = (seg.v / maxVal) * plotH;
      yCursor -= h;
      ctx.fillStyle = seg.color;
      ctx.fillRect(x, yCursor, barW, h);
    });

    if (series.length <= 15 || idx % 2 === 0) {
      ctx.fillStyle = c.muted;
      ctx.font = "10px Segoe UI, sans-serif";
      ctx.fillText(d.label, x - 4, height - 10);
    }
  });
}

function drawDonutChart(canvasId, slices) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const { ctx, width, height } = prepCanvas(canvas);
  const c = themeColors();
  const total = slices.reduce((acc, s) => acc + s.count, 0);

  const cx = Math.min(130, width * 0.34);
  const cy = height / 2;
  const r = 78;

  if (total === 0) {
    ctx.strokeStyle = c.grid;
    ctx.lineWidth = 22;
    ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.stroke();
    ctx.fillStyle = c.muted;
    ctx.font = "13px Segoe UI, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("No data yet", cx, cy + 5);
    ctx.textAlign = "left";
    return;
  }

  let angle = -Math.PI / 2;
  slices.forEach(s => {
    if (s.count <= 0) return;
    const sweep = (s.count / total) * Math.PI * 2;
    ctx.beginPath();
    ctx.arc(cx, cy, r, angle, angle + sweep);
    ctx.strokeStyle = s.color;
    ctx.lineWidth = 24;
    ctx.stroke();
    angle += sweep;
  });

  ctx.fillStyle = c.text;
  ctx.font = "bold 20px Segoe UI, sans-serif";
  ctx.textAlign = "center";
  ctx.fillText(String(total), cx, cy + 4);
  ctx.fillStyle = c.muted;
  ctx.font = "11px Segoe UI, sans-serif";
  ctx.fillText("Total", cx, cy + 20);
  ctx.textAlign = "left";

  let ly = 56;
  const lx = cx + r + 34;
  slices.forEach(s => {
    const pct = total ? ((s.count / total) * 100).toFixed(1) : "0.0";
    ctx.fillStyle = s.color;
    ctx.fillRect(lx, ly - 9, 10, 10);
    ctx.fillStyle = c.text;
    ctx.font = "12px Segoe UI, sans-serif";
    ctx.fillText(`${s.status}: ${s.count} (${pct}%)`, lx + 16, ly);
    ly += 28;
  });
}

function drawEngineBarChart(canvasId, engines) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const { ctx, width, height } = prepCanvas(canvas);
  const c = themeColors();

  if (!engines.length) {
    ctx.fillStyle = c.muted;
    ctx.font = "13px Segoe UI, sans-serif";
    ctx.fillText("Dispatch messages with Selenium, PyWhatKit, or Mock to compare engines.", 20, height / 2);
    return;
  }

  const pad = { top: 24, right: 16, bottom: 34, left: 40 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;
  const maxVal = Math.max(1, ...engines.map(e => e.sent + e.failed + e.pending));
  const slot = plotW / engines.length;
  const barW = Math.min(48, slot * 0.45);

  engines.forEach((e, idx) => {
    const x = pad.left + idx * slot + (slot - barW) / 2;
    const total = e.sent + e.failed + e.pending;
    const h = (total / maxVal) * plotH;
    const y = pad.top + plotH - h;

    ctx.fillStyle = e.engine === "selenium" ? "#00a884" : e.engine === "pywhatkit" ? "#53bdeb" : "#a855f7";
    ctx.fillRect(x, y, barW, h);

    ctx.fillStyle = c.text;
    ctx.font = "bold 11px Segoe UI, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(`${e.success_rate_pct}% (${total})`, x + barW / 2, Math.max(14, y - 6));
    ctx.fillStyle = c.muted;
    ctx.fillText(e.engine.toUpperCase(), x + barW / 2, height - 12);
    ctx.textAlign = "left";
  });
}

function drawHourlyChart(canvasId, hours) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const { ctx, width, height } = prepCanvas(canvas);
  const c = themeColors();
  const pad = { top: 18, right: 12, bottom: 30, left: 32 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;
  const maxVal = Math.max(1, ...hours.map(h => h.total));
  const slot = plotW / 24;
  const barW = Math.max(4, slot * 0.68);

  hours.forEach((h, idx) => {
    const x = pad.left + idx * slot + (slot - barW) / 2;
    const barH = (h.total / maxVal) * plotH;
    ctx.fillStyle = h.total > 0 ? "#00a884" : c.grid;
    ctx.fillRect(x, pad.top + plotH - Math.max(2, barH), barW, Math.max(2, barH));

    if (idx % 3 === 0) {
      ctx.fillStyle = c.muted;
      ctx.font = "10px Segoe UI, sans-serif";
      ctx.fillText(`${String(idx).padStart(2, "0")}h`, x - 2, height - 10);
    }
  });
}

function renderAnalytics() {
  const a = state.analytics;
  if (!a) return;
  const s = a.summary;

  document.getElementById("kTotal").textContent = s.total_dispatches;
  document.getElementById("kSent").textContent = s.sent;
  document.getElementById("kRate").textContent = `${s.delivery_success_rate_pct}%`;
  document.getElementById("kRetry").textContent = `${s.retry_recovery_rate_pct}%`;
  document.getElementById("kSkipped").textContent = s.skipped;

  document.getElementById("insightsList").innerHTML = a.insights.map(line => `<li>${line}</li>`).join("");

  document.getElementById("topRecipientsTbody").innerHTML = a.top_recipients.length
    ? a.top_recipients.map(r => `<tr><td>${r.label}</td><td>${r.target}</td><td>${r.sent}</td><td>${r.pending}</td><td>${r.failed}</td></tr>`).join("")
    : `<tr><td colspan="5" class="muted">No recipient activity yet.</td></tr>`;

  document.getElementById("topErrorsTbody").innerHTML = a.top_errors.length
    ? a.top_errors.map(er => `<tr><td>${er.error}</td><td>${er.count}</td></tr>`).join("")
    : `<tr><td colspan="2" class="muted">No delivery failures recorded.</td></tr>`;

  if (document.getElementById("analyticsView").classList.contains("active")) {
    drawStackedBarChart("chartDailyTrend", a.daily_trend);
    drawDonutChart("chartStatusDonut", a.status_breakdown);
    drawEngineBarChart("chartEnginePerf", a.engine_comparison);
    drawHourlyChart("chartHourlyDist", a.hourly_distribution);
  }
}

document.querySelectorAll(".rail-btn[data-view]").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".rail-btn[data-view]").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".view-pane").forEach(v => v.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(btn.dataset.view).classList.add("active");
    if (btn.dataset.view === "analyticsView") renderAnalytics();
  });
});

document.getElementById("themeToggleBtn").addEventListener("click", () => {
  const html = document.documentElement;
  const next = html.getAttribute("data-theme") === "light" ? "dark" : "light";
  html.setAttribute("data-theme", next);
  renderAnalytics();
});

document.querySelectorAll(".filter-pill").forEach(pill => {
  pill.addEventListener("click", () => {
    document.querySelectorAll(".filter-pill").forEach(p => p.classList.remove("active"));
    pill.classList.add("active");
    state.filter = pill.dataset.filter;
    renderChatList();
  });
});
document.getElementById("chatSearchInput").addEventListener("input", renderChatList);

bindLiveRegionCheck(
  document.getElementById("chatSearchInput"),
  document.getElementById("searchRegionHint"),
  val => /^\+?\d[\d\s\-()]{2,}$/.test(val),
  info => {
    state.lastSearchPhoneInfo = info;
    renderChatList();
  }
);

bindLiveRegionCheck(
  document.getElementById("cPhone"),
  document.getElementById("cPhoneRegionHint"),
  val => val.length >= 2
);

const runModalRegionCheck = bindLiveRegionCheck(
  document.getElementById("ncTargetValue"),
  document.getElementById("ncRegionHint"),
  () => document.getElementById("ncTargetType").value !== "whatsapp_group"
);
document.getElementById("ncTargetType").addEventListener("change", runModalRegionCheck);

async function loadDemo() {
  await api("/api/demo/seed", { method: "POST" });
  await refreshAll();
  if (state.chats.length && !state.activeChatId) selectChat(state.chats[0].id);
}

document.getElementById("seedDemoBtn").addEventListener("click", loadDemo);
document.getElementById("welcomeDemoBtn").addEventListener("click", loadDemo);
document.getElementById("analyticsDemoBtn").addEventListener("click", loadDemo);

document.getElementById("runDueTopBtn").addEventListener("click", async () => {
  await api("/api/scheduler/run-due", { method: "POST" });
  await refreshAll();
});
document.getElementById("queueRunDueBtn").addEventListener("click", async () => {
  await api("/api/scheduler/run-due", { method: "POST" });
  await refreshAll();
});
document.getElementById("queueRefreshBtn").addEventListener("click", refreshAll);
document.getElementById("analyticsRefreshBtn").addEventListener("click", refreshAll);

document.getElementById("workerToggleBtn").addEventListener("click", async () => {
  await api("/api/scheduler/toggle", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  await refreshAll();
});

document.getElementById("analyticsExportBtn").addEventListener("click", () => {
  if (!state.analytics) return;
  const blob = new Blob([JSON.stringify(state.analytics, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "whatsapp_analytics_report.json";
  a.click();
});

const modal = document.getElementById("newChatModal");
document.getElementById("newBroadcastBtn").addEventListener("click", () => modal.classList.remove("hidden"));
document.getElementById("welcomeNewBtn").addEventListener("click", () => modal.classList.remove("hidden"));
document.getElementById("closeModalBtn").addEventListener("click", () => modal.classList.add("hidden"));

document.getElementById("newChatForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const targetType = document.getElementById("ncTargetType").value;
  const targetValue = document.getElementById("ncTargetValue").value.trim();
  const title = document.getElementById("ncTitle").value.trim() || targetValue;
  const id = `${targetType}:${targetValue}`;
  state.adHocChat = {
    id,
    kind: targetType === "whatsapp_group" ? "whatsapp_group" : "phone",
    target_type: targetType,
    target_value: targetValue,
    title,
    subtitle: targetType === "whatsapp_group" ? "WhatsApp Group Chat" : targetType === "bulk_phones" ? "Bulk Phone List" : targetValue,
    messages: [],
  };
  state.activeChatId = id;
  modal.classList.add("hidden");
  renderChatList();
  renderActiveChat();
});

document.getElementById("contactForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/contacts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: document.getElementById("cName").value,
      phone: document.getElementById("cPhone").value,
      email: document.getElementById("cEmail").value,
      tags: document.getElementById("cTags").value,
    }),
  });
  e.target.reset();
  await refreshAll();
});

document.getElementById("csvImportForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData();
  fd.append("file", document.getElementById("csvFileInput").files[0]);
  const g = document.getElementById("csvGroupName").value.trim();
  if (g) fd.append("group_name", g);
  const res = await api("/api/contacts/import-csv", { method: "POST", body: fd });
  alert(`Imported ${res.imported_count} contacts (${res.error_count} errors).`);
  e.target.reset();
  await refreshAll();
});

document.getElementById("groupForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/groups", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: document.getElementById("gName").value, description: document.getElementById("gDesc").value }),
  });
  e.target.reset();
  await refreshAll();
});

document.getElementById("groupMemberForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const gid = document.getElementById("gmGroupSelect").value;
  const cid = document.getElementById("gmContactSelect").value;
  await api(`/api/groups/${gid}/members`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ contact_id: Number(cid) }),
  });
  await refreshAll();
});

document.getElementById("templateForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/templates", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: document.getElementById("tName").value,
      category: document.getElementById("tCategory").value,
      body: document.getElementById("tBody").value,
    }),
  });
  e.target.reset();
  await refreshAll();
});

window.addEventListener("resize", () => {
  if (document.getElementById("analyticsView").classList.contains("active")) renderAnalytics();
});

refreshAll();
setInterval(refreshAll, 5000);
