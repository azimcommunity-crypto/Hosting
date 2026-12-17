window.FireAzimServer = (() => {
  const { apiFetch, toast, confirmModal } = window.FireAzim;

  function applyStatusToUI(st) {
    if (!st || !st.status) return;
    const status = String(st.status).toUpperCase();
    const cls = `status-badge status-${status.toLowerCase()}`;

    const badgePairs = [
      ["globalStatusBadge", "globalStatusText"],
      ["ovStatusBadge", "ovStatusText"],
      ["mgStatusBadge", "mgStatusText"],
    ];
    badgePairs.forEach(([badgeId, textId]) => {
      const b = document.getElementById(badgeId);
      const t = document.getElementById(textId);
      if (b) b.className = cls;
      if (t) t.textContent = status;
    });

    const cluster = document.getElementById("headerServerCluster");
    if (cluster) cluster.dataset.status = status;

    const opStatus = document.getElementById("threeDotOpStatus");
    if (opStatus) opStatus.textContent = `Status: ${status}`;

    const isRunning = status === "RUNNING";
    const isTransitioning = ["STARTING", "RESTARTING", "DEPLOYING"].includes(status);

    // Three-dot menu buttons
    const menuStart = document.getElementById("menuStartBtn");
    const menuStop = document.getElementById("menuStopBtn");
    const menuRestart = document.getElementById("menuRestartBtn");

    if (menuStart) {
      menuStart.disabled = isRunning || isTransitioning;
      menuStart.hidden = isRunning;
    }
    if (menuStop) {
      menuStop.disabled = !isRunning || isTransitioning;
      menuStop.hidden = !isRunning && !isTransitioning;
    }
    if (menuRestart) {
      menuRestart.disabled = !isRunning || isTransitioning;
      menuRestart.hidden = !isRunning && !isTransitioning;
    }

    // Overview & Manage buttons
    ["ovStartBtn", "mgStartBtn"].forEach((id) => {
      const btn = document.getElementById(id);
      if (btn) btn.disabled = isRunning || isTransitioning;
    });
    ["ovStopBtn", "mgStopBtn"].forEach((id) => {
      const btn = document.getElementById(id);
      if (btn) btn.disabled = !isRunning || isTransitioning;
    });
    ["ovRestartBtn", "mgRestartBtn"].forEach((id) => {
      const btn = document.getElementById(id);
      if (btn) btn.disabled = isTransitioning || status === "STOPPED";
    });

    // Live telemetry fields
    const setText = (id, value) => {
      const el = document.getElementById(id);
      if (el) el.textContent = value;
    };
    setText("ovHealthText", `Health: ${st.health || "UNKNOWN"}`);
    setText("ovUptime", st.uptime_human || "--");
    setText("ovStartedAt", st.started_at || "Not started yet");
    setText("ovCpu", st.cpu_percent !== null && st.cpu_percent !== undefined ? `${st.cpu_percent}%` : "--");
    setText("ovMem", st.memory_mb !== null && st.memory_mb !== undefined ? `${st.memory_mb} MB` : "--");
    setText("mgUptime", st.uptime_human || "--");
    setText("mgPid", st.pid || "--");
    setText("mgHealth", st.health || "--");
  }

  async function refreshStatus() {
    try {
      const data = await apiFetch("/api/server/status");
      if (data.status) applyStatusToUI(data.status);
    } catch {
      // Ignore transient poll errors
    }
  }

  async function runServerAction(action) {
    if (action === "stop") {
      const ok = await confirmModal("Stop Server", "Are you sure you want to stop the running server process?");
      if (!ok) return;
    } else if (action === "restart") {
      const ok = await confirmModal("Restart Server", "Restarting will briefly interrupt active connections. Continue?");
      if (!ok) return;
    }

    const menu = document.getElementById("threeDotMenu");
    if (menu) menu.classList.remove("open");

    try {
      const data = await apiFetch(`/api/server/${action}`, { method: "POST" });
      if (data.status) applyStatusToUI(data.status);
      toast(data.message || `Server ${action} requested.`, "success");
    } catch (err) {
      toast(err.message, "error");
      refreshStatus();
    }
  }

  function initServerControls() {
    const dotBtn = document.getElementById("threeDotMenuBtn");
    const menu = document.getElementById("threeDotMenu");

    dotBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      const open = menu?.classList.toggle("open");
      dotBtn.setAttribute("aria-expanded", open ? "true" : "false");
    });

    document.addEventListener("click", (e) => {
      if (menu && !menu.contains(e.target) && e.target !== dotBtn) {
        menu.classList.remove("open");
        dotBtn?.setAttribute("aria-expanded", "false");
      }
    });

    document.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-server-action]");
      if (!btn || btn.disabled) return;
      const action = btn.getAttribute("data-server-action");
      if (action) runServerAction(action);
    });

    const cluster = document.getElementById("headerServerCluster");
    if (cluster?.dataset.status) {
      applyStatusToUI({ status: cluster.dataset.status });
    }
    refreshStatus();
    setInterval(refreshStatus, 5000);
  }

  document.addEventListener("DOMContentLoaded", initServerControls);

  return { applyStatusToUI, refreshStatus, runServerAction };
})();