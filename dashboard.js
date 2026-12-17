(() => {
  const { apiFetch, toast, confirmModal } = window.FireAzim;

  // ------------------------------------------------------------------
  // Addons Page
  // ------------------------------------------------------------------
  const addonOutputPre = document.getElementById("addonOutputPre");

  document.querySelectorAll(".addon-form").forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const runtime = form.getAttribute("data-addon-runtime");
      const input = form.querySelector("input");
      const packages = (input?.value || "").trim();
      if (!packages) {
        toast("Enter at least one package name.", "error");
        return;
      }
      const ok = await confirmModal(
        "Install Packages",
        `Install ${runtime} packages: "${packages}"? Only install trusted packages.`
      );
      if (!ok) return;

      if (addonOutputPre) addonOutputPre.textContent = `Installing ${packages}...`;
      try {
        const res = await apiFetch("/api/addons/install", {
          method: "POST",
          body: JSON.stringify({ runtime, packages, from_manifest: false }),
        });
        if (addonOutputPre) addonOutputPre.textContent = res.output || res.message || "Completed.";
        toast(res.message || "Packages installed.", "success");
      } catch (err) {
        if (addonOutputPre) addonOutputPre.textContent = err.message;
        toast(err.message, "error");
      }
    });
  });

  document.querySelectorAll(".install-manifest-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const runtime = btn.getAttribute("data-runtime");
      const manifest = runtime === "nodejs" ? "package.json" : "requirements.txt";
      const ok = await confirmModal("Install Dependencies", `Install dependencies from ${manifest}?`);
      if (!ok) return;

      if (addonOutputPre) addonOutputPre.textContent = `Installing from ${manifest}...`;
      try {
        const res = await apiFetch("/api/addons/install", {
          method: "POST",
          body: JSON.stringify({ runtime, from_manifest: true }),
        });
        if (addonOutputPre) addonOutputPre.textContent = res.output || res.message || "Completed.";
        toast(res.message || "Dependencies installed.", "success");
      } catch (err) {
        if (addonOutputPre) addonOutputPre.textContent = err.message;
        toast(err.message, "error");
      }
    });
  });

  // ------------------------------------------------------------------
  // Backups Page
  // ------------------------------------------------------------------
  document.getElementById("createBackupForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const note = document.getElementById("backupNoteInput")?.value.trim() || "";
    try {
      const res = await apiFetch("/api/backups/create", {
        method: "POST",
        body: JSON.stringify({ note }),
      });
      toast(res.message || "Backup created.", "success");
      window.location.reload();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("refreshBackupsBtn")?.addEventListener("click", () => {
    window.location.reload();
  });

  document.addEventListener("click", async (e) => {
    const restoreBtn = e.target.closest(".backup-restore-btn");
    if (restoreBtn) {
      const id = restoreBtn.getAttribute("data-backup-id");
      const name = restoreBtn.getAttribute("data-backup-name");
      const ok = await confirmModal(
        "Restore Backup",
        `Restoring "${name}" will replace all current project files. Make sure the server is stopped. Continue?`
      );
      if (!ok) return;
      try {
        const res = await apiFetch(`/api/backups/${id}/restore`, { method: "POST" });
        toast(res.message || "Backup restored.", "success");
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }

    const delBtn = e.target.closest(".backup-delete-btn");
    if (delBtn) {
      const id = delBtn.getAttribute("data-backup-id");
      const name = delBtn.getAttribute("data-backup-name");
      const ok = await confirmModal("Delete Backup", `Permanently delete backup "${name}"?`);
      if (!ok) return;
      try {
        const res = await apiFetch(`/api/backups/${id}`, { method: "DELETE" });
        toast(res.message || "Backup deleted.", "success");
        window.location.reload();
      } catch (err) {
        toast(err.message, "error");
      }
    }
  });

  // ------------------------------------------------------------------
  // Settings: Account, Project, Env Vars
  // ------------------------------------------------------------------
  document.getElementById("changePasswordForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await apiFetch("/api/account/password", {
        method: "POST",
        body: JSON.stringify({
          current_password: document.getElementById("curPasswordInput").value,
          new_password: document.getElementById("newPasswordInput").value,
          confirm_password: document.getElementById("confirmNewPasswordInput").value,
        }),
      });
      toast(res.message || "Password updated.", "success");
      e.target.reset();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("projectSettingsForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await apiFetch("/api/projects/settings", {
        method: "PATCH",
        body: JSON.stringify({
          name: document.getElementById("setProjectName").value.trim(),
          server_name: document.getElementById("setServerName").value.trim(),
          runtime_type: document.getElementById("setRuntimeType").value,
          runtime_provider: document.getElementById("setRuntimeProvider").value,
          main_file: document.getElementById("setMainFile").value.trim(),
          startup_command: document.getElementById("setStartupCommand").value.trim(),
        }),
      });
      toast(res.message || "Project settings saved.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("envVarForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await apiFetch("/api/env", {
        method: "POST",
        body: JSON.stringify({
          key: document.getElementById("envKeyInput").value.trim(),
          value: document.getElementById("envValueInput").value,
          is_secret: document.getElementById("envSecretToggle").checked,
        }),
      });
      toast(res.message || "Environment variable saved.", "success");
      window.location.reload();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.addEventListener("click", async (e) => {
    const delEnv = e.target.closest(".delete-env-btn");
    if (delEnv) {
      const id = delEnv.getAttribute("data-env-id");
      const key = delEnv.getAttribute("data-env-key");
      const ok = await confirmModal("Delete Variable", `Delete environment variable "${key}"?`);
      if (!ok) return;
      try {
        const res = await apiFetch(`/api/env/${id}`, { method: "DELETE" });
        toast(res.message || "Deleted.", "success");
        window.location.reload();
      } catch (err) {
        toast(err.message, "error");
      }
    }
  });

  // ------------------------------------------------------------------
  // GitHub Integration
  // ------------------------------------------------------------------
  const ghRepoSelect = document.getElementById("githubRepoSelect");
  const ghBranchSelect = document.getElementById("githubBranchSelect");

  document.getElementById("loadGithubReposBtn")?.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/github/repos");
      ghRepoSelect.innerHTML = res.repos
        .map((r) => `<option value="${r.full_name}" data-default-branch="${r.default_branch}">${r.full_name}${r.private ? " (private)" : ""}</option>`)
        .join("");
      if (ghRepoSelect.value) {
        ghRepoSelect.dispatchEvent(new Event("change"));
      }
      toast(`Loaded ${res.repos.length} repositories.`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  ghRepoSelect?.addEventListener("change", async () => {
    const repo = ghRepoSelect.value;
    if (!repo) return;
    try {
      const res = await apiFetch(`/api/github/branches?repo=${encodeURIComponent(repo)}`);
      ghBranchSelect.innerHTML = res.branches.map((b) => `<option value="${b}">${b}</option>`).join("");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("importGithubBtn")?.addEventListener("click", async () => {
    const repo = ghRepoSelect?.value;
    const branch = ghBranchSelect?.value || "main";
    if (!repo) {
      toast("Select a GitHub repository first.", "error");
      return;
    }
    const ok = await confirmModal("Import Repository", `Import files from ${repo} (${branch}) into this project workspace?`);
    if (!ok) return;
    try {
      const res = await apiFetch("/api/github/import", {
        method: "POST",
        body: JSON.stringify({ repo, branch }),
      });
      toast(res.message || "Repository imported.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("disconnectGithubBtn")?.addEventListener("click", async () => {
    const ok = await confirmModal("Disconnect GitHub", "Remove your connected GitHub OAuth token from FIRE AZIM?");
    if (!ok) return;
    try {
      const res = await apiFetch("/api/github/disconnect", { method: "POST" });
      toast(res.message || "Disconnected.", "success");
      window.location.reload();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // ------------------------------------------------------------------
  // Railway Integration
  // ------------------------------------------------------------------
  let railwayProjectsCache = [];
  const rwProjSel = document.getElementById("rwProjectSelect");
  const rwSvcSel = document.getElementById("rwServiceSelect");
  const rwEnvSel = document.getElementById("rwEnvSelect");

  document.getElementById("railwayConnectForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const apiToken = document.getElementById("railwayTokenInput").value.trim();
    if (!apiToken) {
      toast("Paste your Railway API token first.", "error");
      return;
    }
    try {
      const res = await apiFetch("/api/railway/connect", {
        method: "POST",
        body: JSON.stringify({ api_token: apiToken }),
      });
      toast(res.message || "Railway connected.", "success");
      window.location.reload();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("disconnectRailwayBtn")?.addEventListener("click", async () => {
    const ok = await confirmModal("Disconnect Railway", "Remove your stored Railway API token?");
    if (!ok) return;
    try {
      const res = await apiFetch("/api/railway/disconnect", { method: "POST" });
      toast(res.message || "Railway disconnected.", "success");
      window.location.reload();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  function populateRailwayChildren() {
    const chosen = railwayProjectsCache.find((p) => p.id === rwProjSel?.value);
    if (!chosen) return;
    rwSvcSel.innerHTML = chosen.services.map((s) => `<option value="${s.id}">${s.name}</option>`).join("");
    rwEnvSel.innerHTML = chosen.environments.map((e) => `<option value="${e.id}">${e.name}</option>`).join("");
  }

  rwProjSel?.addEventListener("change", populateRailwayChildren);

  document.getElementById("loadRailwayProjectsBtn")?.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/railway/projects");
      railwayProjectsCache = res.projects || [];
      if (!railwayProjectsCache.length) {
        toast("No Railway projects found for this token.", "error");
        return;
      }
      rwProjSel.innerHTML = railwayProjectsCache.map((p) => `<option value="${p.id}">${p.name}</option>`).join("");
      populateRailwayChildren();
      toast(`Loaded ${railwayProjectsCache.length} Railway project(s).`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("saveRailwayLinkBtn")?.addEventListener("click", async () => {
    if (!rwProjSel?.value || !rwSvcSel?.value || !rwEnvSel?.value) {
      toast("Load and select a Railway project, service, and environment first.", "error");
      return;
    }
    try {
      const res = await apiFetch("/api/railway/select", {
        method: "POST",
        body: JSON.stringify({
          railway_project_id: rwProjSel.value,
          railway_project_name: rwProjSel.options[rwProjSel.selectedIndex]?.text || "",
          railway_service_id: rwSvcSel.value,
          railway_service_name: rwSvcSel.options[rwSvcSel.selectedIndex]?.text || "",
          railway_environment_id: rwEnvSel.value,
        }),
      });
      toast(res.message || "Railway service linked.", "success");
      window.location.reload();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("deployRailwayBtn")?.addEventListener("click", async () => {
    const ok = await confirmModal("Deploy to Railway", "Trigger a Railway deployment for the linked service?");
    if (!ok) return;
    try {
      const res = await apiFetch("/api/railway/deploy", { method: "POST" });
      toast(res.message || "Deployment triggered.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // ------------------------------------------------------------------
  // Termux Connection System
  // ------------------------------------------------------------------
  document.getElementById("termuxPairForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const deviceName = document.getElementById("termuxDeviceName")?.value.trim() || "Android Termux Node";
    try {
      const res = await apiFetch("/api/termux/pair-token", {
        method: "POST",
        body: JSON.stringify({ device_name: deviceName }),
      });
      const out = document.getElementById("termuxTokenOutput");
      if (out) {
        out.textContent = `One-Time Pairing Token (expires in 15 min): ${res.pairing_token}`;
        out.hidden = false;
      }
      const cmds = document.getElementById("termuxSetupCmds");
      if (cmds && res.pairing_token) {
        cmds.textContent = cmds.textContent.replace("YOUR_ONE_TIME_TOKEN", res.pairing_token);
      }
      toast("One-time pairing token generated.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.addEventListener("click", async (e) => {
    const discBtn = e.target.closest(".disconnect-termux-btn");
    if (discBtn) {
      const id = discBtn.getAttribute("data-device-id");
      const ok = await confirmModal("Disconnect Termux", "Disconnect and revoke this Termux device?");
      if (!ok) return;
      try {
        const res = await apiFetch(`/api/termux/devices/${id}/disconnect`, { method: "POST" });
        toast(res.message || "Device disconnected.", "success");
        window.location.reload();
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }

    const revBtn = e.target.closest(".revoke-session-btn");
    if (revBtn) {
      const id = revBtn.getAttribute("data-session-id");
      try {
        const res = await apiFetch(`/api/account/sessions/${id}/revoke`, { method: "POST" });
        toast(res.message || "Session revoked.", "success");
        window.location.reload();
      } catch (err) {
        toast(err.message, "error");
      }
    }
  });

  // ------------------------------------------------------------------
  // Danger Zone
  // ------------------------------------------------------------------
  document.getElementById("deleteProjectBtn")?.addEventListener("click", async (e) => {
    const id = e.currentTarget.getAttribute("data-project-id");
    const name = e.currentTarget.getAttribute("data-project-name");
    const ok = await confirmModal("Delete Project", `Permanently delete project "${name}" and all its files/backups?`);
    if (!ok) return;
    try {
      const res = await apiFetch(`/api/projects/${id}`, { method: "DELETE" });
      toast(res.message || "Project deleted.", "success");
      window.location.reload();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("deleteAccountForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const password = document.getElementById("deleteAccountPassword").value;
    const ok = await confirmModal("Delete Account", "This permanently deletes your account and ALL projects. Continue?");
    if (!ok) return;
    try {
      const res = await apiFetch("/api/account/delete", {
        method: "POST",
        body: JSON.stringify({ password }),
      });
      window.location.href = res.redirect || "/login";
    } catch (err) {
      toast(err.message, "error");
    }
  });
})();