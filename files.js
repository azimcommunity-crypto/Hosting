(() => {
  const { apiFetch, copyText, toast, confirmModal } = window.FireAzim;

  const tbody = document.getElementById("filesTableBody");
  const breadcrumbEl = document.getElementById("fileBreadcrumb");
  const mainFileEl = document.getElementById("fmMainFileDisplay");
  const editorPanel = document.getElementById("fileEditorPanel");
  const editorTitle = document.getElementById("editorFileName");
  const editorMeta = document.getElementById("editorFileMeta");
  const editorTextarea = document.getElementById("fileEditorTextarea");

  if (!tbody) return;

  let currentPath = "";
  let editingPath = "";

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderBreadcrumbs(path) {
    if (!breadcrumbEl) return;
    const parts = path ? path.split("/").filter(Boolean) : [];
    let html = '<button type="button" class="crumb-btn" data-path="">root</button>';
    let acc = "";
    parts.forEach((part) => {
      acc = acc ? `${acc}/${part}` : part;
      html += `<span>/</span><button type="button" class="crumb-btn" data-path="${escapeHtml(acc)}">${escapeHtml(part)}</button>`;
    });
    breadcrumbEl.innerHTML = html;
  }

  async function loadDirectory(path = "") {
    try {
      const res = await apiFetch(`/api/files/list?path=${encodeURIComponent(path)}`);
      currentPath = res.current_path || "";
      if (mainFileEl) mainFileEl.textContent = res.main_file || "None";
      renderBreadcrumbs(currentPath);

      if (!res.items || !res.items.length) {
        tbody.innerHTML = '<tr><td colspan="4" class="muted-text">This folder is empty.</td></tr>';
        return;
      }

      tbody.innerHTML = res.items
        .map((item) => {
          const icon = item.is_dir ? "📁" : "📄";
          const mainBadge = item.is_main_file ? ' <span class="provider-chip">MAIN</span>' : "";
          const encodedPath = escapeHtml(item.path);
          const encodedName = escapeHtml(item.name);

          let actions = "";
          if (item.is_dir) {
            actions += `<button type="button" class="btn btn-sm btn-ghost fm-open-dir" data-path="${encodedPath}">Open</button>`;
          } else {
            if (item.editable) {
              actions += `<button type="button" class="btn btn-sm btn-outline-red fm-edit-file" data-path="${encodedPath}">Open / Edit</button>`;
            }
            actions += `<button type="button" class="btn btn-sm btn-ghost fm-set-main" data-path="${encodedPath}">Set Main</button>`;
            actions += `<a href="/api/files/download?path=${encodeURIComponent(item.path)}" class="btn btn-sm btn-ghost">Download</a>`;
          }
          actions += `<button type="button" class="btn btn-sm btn-ghost fm-rename" data-path="${encodedPath}" data-name="${encodedName}">Rename</button>`;
          actions += `<button type="button" class="btn btn-sm btn-red fm-delete" data-path="${encodedPath}" data-name="${encodedName}">Delete</button>`;

          return `
            <tr>
              <td>${icon} <strong>${encodedName}</strong>${mainBadge}</td>
              <td>${escapeHtml(item.size_human)}</td>
              <td>${escapeHtml(item.modified_at)}</td>
              <td class="text-right"><div class="table-actions">${actions}</div></td>
            </tr>
          `;
        })
        .join("");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function openEditor(relPath) {
    try {
      const res = await apiFetch(`/api/files/read?path=${encodeURIComponent(relPath)}`);
      editingPath = res.path;
      editorTitle.textContent = res.name;
      editorMeta.textContent = `${res.path} · ${res.size_human}`;
      editorTextarea.value = res.content;
      editorPanel.hidden = false;
      editorPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      toast(err.message, "error");
    }
  }

  breadcrumbEl?.addEventListener("click", (e) => {
    const btn = e.target.closest(".crumb-btn");
    if (!btn) return;
    loadDirectory(btn.getAttribute("data-path") || "");
  });

  tbody.addEventListener("click", async (e) => {
    const openDir = e.target.closest(".fm-open-dir");
    if (openDir) {
      loadDirectory(openDir.getAttribute("data-path") || "");
      return;
    }

    const editBtn = e.target.closest(".fm-edit-file");
    if (editBtn) {
      openEditor(editBtn.getAttribute("data-path") || "");
      return;
    }

    const mainBtn = e.target.closest(".fm-set-main");
    if (mainBtn) {
      const path = mainBtn.getAttribute("data-path") || "";
      try {
        const res = await apiFetch("/api/files/main", {
          method: "POST",
          body: JSON.stringify({ path }),
        });
        toast(res.message || "Main file updated.", "success");
        loadDirectory(currentPath);
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }

    const renameBtn = e.target.closest(".fm-rename");
    if (renameBtn) {
      const path = renameBtn.getAttribute("data-path") || "";
      const oldName = renameBtn.getAttribute("data-name") || "";
      const newName = window.prompt("Enter new name:", oldName);
      if (!newName || newName.trim() === oldName) return;
      try {
        const res = await apiFetch("/api/files/rename", {
          method: "POST",
          body: JSON.stringify({ path, new_name: newName.trim() }),
        });
        toast(res.message || "Renamed.", "success");
        loadDirectory(currentPath);
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }

    const delBtn = e.target.closest(".fm-delete");
    if (delBtn) {
      const path = delBtn.getAttribute("data-path") || "";
      const name = delBtn.getAttribute("data-name") || path;
      const ok = await confirmModal("Delete Item", `Permanently delete "${name}"? This cannot be undone.`);
      if (!ok) return;
      try {
        const res = await apiFetch("/api/files/delete", {
          method: "POST",
          body: JSON.stringify({ path }),
        });
        if (editingPath === path) {
          editorPanel.hidden = true;
          editingPath = "";
        }
        toast(res.message || "Deleted.", "success");
        loadDirectory(currentPath);
      } catch (err) {
        toast(err.message, "error");
      }
    }
  });

  document.getElementById("refreshFilesBtn")?.addEventListener("click", () => loadDirectory(currentPath));

  document.getElementById("newFileBtn")?.addEventListener("click", async () => {
    const filename = window.prompt("Enter new filename (e.g. bot.py or config.json):");
    if (!filename || !filename.trim()) return;
    try {
      const res = await apiFetch("/api/files/create", {
        method: "POST",
        body: JSON.stringify({ parent_path: currentPath, filename: filename.trim(), content: "" }),
      });
      toast(res.message || "File created.", "success");
      loadDirectory(currentPath);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("newFolderBtn")?.addEventListener("click", async () => {
    const folderName = window.prompt("Enter new folder name:");
    if (!folderName || !folderName.trim()) return;
    try {
      const res = await apiFetch("/api/files/folder", {
        method: "POST",
        body: JSON.stringify({ parent_path: currentPath, folder_name: folderName.trim() }),
      });
      toast(res.message || "Folder created.", "success");
      loadDirectory(currentPath);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("fileUploadInput")?.addEventListener("change", async (e) => {
    const input = e.target;
    if (!input.files || !input.files.length) return;
    const formData = new FormData();
    formData.append("parent_path", currentPath);
    Array.from(input.files).forEach((f) => formData.append("files", f));
    try {
      const res = await apiFetch("/api/files/upload", { method: "POST", body: formData });
      toast(res.message || "Uploaded.", "success");
      loadDirectory(currentPath);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      input.value = "";
    }
  });

  document.getElementById("saveFileBtn")?.addEventListener("click", async () => {
    if (!editingPath) return;
    try {
      const res = await apiFetch("/api/files/save", {
        method: "POST",
        body: JSON.stringify({ path: editingPath, content: editorTextarea.value }),
      });
      toast(res.message || "File saved.", "success");
      loadDirectory(currentPath);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("closeEditorBtn")?.addEventListener("click", () => {
    editorPanel.hidden = true;
    editingPath = "";
  });

  ["editorCopyBtn", "editorCopyAllBtn", "editorFloatingCopyBtn"].forEach((id) => {
    document.getElementById(id)?.addEventListener("click", () => {
      copyText(editorTextarea.value || "");
    });
  });

  loadDirectory("");
})();