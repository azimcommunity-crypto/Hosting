(() => {
  const { apiFetch, copyText, projectId, toast, confirmModal } = window.FireAzim;

  const outputEl = document.getElementById("consoleOutput");
  const autoScrollEl = document.getElementById("consoleAutoScroll");
  const wsBadge = document.getElementById("wsConnectionBadge");
  const wsText = document.getElementById("wsConnectionText");

  if (!outputEl) return;

  function setConnectionState(connected, label) {
    if (wsBadge) {
      wsBadge.classList.toggle("connected", Boolean(connected));
    }
    if (wsText) {
      wsText.textContent = label;
    }
  }

  function appendLogEntry(entry) {
    const empty = document.getElementById("consoleEmptyState");
    if (empty) empty.remove();

    const line = document.createElement("div");
    const lvl = (entry.level || "INFO").toLowerCase();
    line.className = `log-line log-${lvl}`;

    const ts = document.createElement("span");
    ts.className = "log-ts";
    ts.textContent = `[${entry.timestamp || ""}] `;

    const lv = document.createElement("span");
    lv.className = "log-lvl";
    lv.textContent = `[${entry.level || "INFO"}] `;

    const src = document.createElement("span");
    src.className = "log-src";
    src.textContent = `[${entry.source || "runtime"}] `;

    const msg = document.createElement("span");
    msg.className = "log-msg";
    msg.textContent = entry.message || "";

    line.append(ts, lv, src, msg);
    outputEl.appendChild(line);

    while (outputEl.children.length > 1000) {
      outputEl.removeChild(outputEl.firstChild);
    }

    if (autoScrollEl?.checked) {
      outputEl.scrollTop = outputEl.scrollHeight;
    }
  }

  function getConsolePlainText() {
    const lines = Array.from(outputEl.querySelectorAll(".log-line"));
    if (!lines.length) {
      return outputEl.textContent || "";
    }
    return lines.map((el) => el.textContent).join("\n");
  }

  document.getElementById("consoleCopyBtn")?.addEventListener("click", () => {
    copyText(getConsolePlainText());
  });
  document.getElementById("consoleFloatingCopyBtn")?.addEventListener("click", () => {
    copyText(getConsolePlainText());
  });
  document.getElementById("consoleCopyAllBtn")?.addEventListener("click", () => {
    copyText(getConsolePlainText());
  });

  document.getElementById("consoleClearBtn")?.addEventListener("click", async () => {
    const ok = await confirmModal("Clear Console", "Clear all buffered and saved console logs for this project?");
    if (!ok) return;
    try {
      await apiFetch("/api/console/clear", { method: "POST" });
      outputEl.innerHTML = '<div class="log-empty" id="consoleEmptyState">Console cleared.</div>';
      toast("Console cleared.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("fetchRailwayLogsBtn")?.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/railway/logs", { method: "POST" });
      toast(`Synced ${res.count || 0} Railway log entries.`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  if (autoScrollEl?.checked) {
    outputEl.scrollTop = outputEl.scrollHeight;
  }

  // Real-time SocketIO connection
  if (typeof window.io === "function") {
    const socket = window.io({ transports: ["websocket", "polling"] });

    socket.on("connect", () => {
      setConnectionState(true, "Live Socket Connected");
      socket.emit("join_project", { project_id: projectId() });
    });

    socket.on("disconnect", () => {
      setConnectionState(false, "Disconnected — Reconnecting...");
    });

    socket.on("connect_error", () => {
      setConnectionState(false, "Polling Fallback Active");
    });

    socket.on("console_log", (payload) => {
      if (!payload || Number(payload.project_id) !== projectId()) return;
      appendLogEntry(payload.entry);
    });

    socket.on("console_cleared", (payload) => {
      if (!payload || Number(payload.project_id) !== projectId()) return;
      outputEl.innerHTML = '<div class="log-empty" id="consoleEmptyState">Console cleared.</div>';
    });

    socket.on("server_status", (payload) => {
      if (!payload || Number(payload.project_id) !== projectId()) return;
      window.FireAzimServer?.applyStatusToUI(payload.status);
    });
  } else {
    setConnectionState(false, "Polling Mode");
    setInterval(async () => {
      try {
        const res = await apiFetch("/api/console/logs");
        outputEl.innerHTML = "";
        if (!res.logs || !res.logs.length) {
          outputEl.innerHTML = '<div class="log-empty" id="consoleEmptyState">No runtime output recorded yet.</div>';
          return;
        }
        res.logs.forEach(appendLogEntry);
      } catch {
        // Ignore poll errors
      }
    }, 4000);
  }
})();