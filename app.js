window.FireAzim = (() => {
  function csrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  }

  function projectId() {
    return Number(document.body.dataset.projectId || 0);
  }

  function toast(message, type = "info") {
    const container = document.getElementById("toastContainer");
    if (!container) return;
    const el = document.createElement("div");
    el.className = `toast toast-${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 3200);
  }

  async function copyText(text) {
    const value = String(text ?? "");
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(value);
      } else {
        throw new Error("Fallback copy");
      }
    } catch {
      const ta = document.createElement("textarea");
      ta.value = value;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "-9999px";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    toast("Copied Successfully", "success");
  }

  async function apiFetch(url, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const headers = new Headers(options.headers || {});
    if (method !== "GET" && method !== "HEAD") {
      headers.set("X-CSRF-Token", csrfToken());
      if (!(options.body instanceof FormData) && !headers.has("Content-Type")) {
        headers.set("Content-Type", "application/json");
      }
    }

    const resp = await fetch(url, { ...options, method, headers });
    let data = {};
    try {
      data = await resp.json();
    } catch {
      data = { ok: resp.ok, error: `HTTP ${resp.status}` };
    }
    if (!resp.ok || data.ok === false) {
      throw new Error(data.error || `Request failed (${resp.status})`);
    }
    return data;
  }

  function confirmModal(title, message) {
    return new Promise((resolve) => {
      const modal = document.getElementById("confirmModal");
      const titleEl = document.getElementById("confirmModalTitle");
      const msgEl = document.getElementById("confirmModalMessage");
      const okBtn = document.getElementById("confirmModalOk");
      const cancelBtn = document.getElementById("confirmModalCancel");
      const closeBtn = document.getElementById("confirmModalClose");
      if (!modal) {
        resolve(window.confirm(message));
        return;
      }

      titleEl.textContent = title;
      msgEl.textContent = message;
      modal.hidden = false;

      const cleanup = (result) => {
        modal.hidden = true;
        okBtn.removeEventListener("click", onOk);
        cancelBtn.removeEventListener("click", onCancel);
        closeBtn.removeEventListener("click", onCancel);
        resolve(result);
      };
      const onOk = () => cleanup(true);
      const onCancel = () => cleanup(false);

      okBtn.addEventListener("click", onOk);
      cancelBtn.addEventListener("click", onCancel);
      closeBtn.addEventListener("click", onCancel);
    });
  }

  function initGlobalUI() {
    // Mobile sidebar drawer
    const sidebar = document.getElementById("sidebar");
    const backdrop = document.getElementById("sidebarBackdrop");
    const openBtn = document.getElementById("openSidebarBtn");
    const closeBtn = document.getElementById("closeSidebarBtn");

    const closeDrawer = () => {
      sidebar?.classList.remove("open");
      backdrop?.classList.remove("open");
    };

    openBtn?.addEventListener("click", () => {
      sidebar?.classList.add("open");
      backdrop?.classList.add("open");
    });
    closeBtn?.addEventListener("click", closeDrawer);
    backdrop?.addEventListener("click", closeDrawer);

    // Project switcher
    const switcher = document.getElementById("projectSwitcher");
    switcher?.addEventListener("change", async () => {
      try {
        await apiFetch("/api/projects/select", {
          method: "POST",
          body: JSON.stringify({ project_id: Number(switcher.value) }),
        });
        window.location.reload();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // New Project modal
    const npModal = document.getElementById("newProjectModal");
    const npForm = document.getElementById("newProjectForm");
    const npRuntime = document.getElementById("newProjRuntime");
    const npMainFile = document.getElementById("newProjMainFile");

    const openNewProject = () => {
      if (npModal) npModal.hidden = false;
    };
    const closeNewProject = () => {
      if (npModal) npModal.hidden = true;
    };

    document.getElementById("openNewProjectModalBtn")?.addEventListener("click", openNewProject);
    document.getElementById("menuNewProjectBtn")?.addEventListener("click", openNewProject);
    document.getElementById("newProjectModalClose")?.addEventListener("click", closeNewProject);
    document.getElementById("newProjectCancelBtn")?.addEventListener("click", closeNewProject);

    npRuntime?.addEventListener("change", () => {
      if (!npMainFile) return;
      if (npRuntime.value === "nodejs" && npMainFile.value === "main.py") {
        npMainFile.value = "index.js";
      } else if (npRuntime.value === "python" && npMainFile.value === "index.js") {
        npMainFile.value = "main.py";
      }
    });

    npForm?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await apiFetch("/api/projects", {
          method: "POST",
          body: JSON.stringify({
            name: document.getElementById("newProjName").value.trim(),
            runtime_type: npRuntime.value,
            runtime_provider: document.getElementById("newProjProvider").value,
            main_file: npMainFile.value.trim(),
          }),
        });
        toast(res.message || "Project created.", "success");
        window.location.reload();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // Logout
    document.getElementById("logoutBtn")?.addEventListener("click", async () => {
      try {
        const res = await apiFetch("/api/auth/logout", { method: "POST" });
        window.location.href = res.redirect || "/login";
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // Copy target buttons
    document.addEventListener("click", (e) => {
      const btn = e.target.closest(".copy-target-btn");
      if (!btn) return;
      const targetId = btn.getAttribute("data-copy-target");
      const targetEl = targetId ? document.getElementById(targetId) : null;
      if (targetEl) {
        copyText(targetEl.textContent || "");
      }
    });
  }

  document.addEventListener("DOMContentLoaded", initGlobalUI);

  return { csrfToken, projectId, toast, copyText, apiFetch, confirmModal };
})();