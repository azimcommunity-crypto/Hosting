(() => {
  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";

  const tabs = document.querySelectorAll(".auth-tab");
  const loginForm = document.getElementById("loginForm");
  const signupForm = document.getElementById("signupForm");
  const errBox = document.getElementById("authErrorBox");
  const okBox = document.getElementById("authSuccessBox");

  function showError(msg) {
    if (okBox) okBox.hidden = true;
    if (errBox) {
      errBox.textContent = msg;
      errBox.hidden = false;
    }
  }

  function showSuccess(msg) {
    if (errBox) errBox.hidden = true;
    if (okBox) {
      okBox.textContent = msg;
      okBox.hidden = false;
    }
  }

  function clearAlerts() {
    if (errBox) errBox.hidden = true;
    if (okBox) okBox.hidden = true;
  }

  function setLoading(btn, loading) {
    if (!btn) return;
    btn.disabled = loading;
    const spinner = btn.querySelector(".btn-spinner");
    if (spinner) spinner.hidden = !loading;
  }

  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      clearAlerts();
      tabs.forEach((t) => {
        t.classList.remove("active");
        t.setAttribute("aria-selected", "false");
      });
      tab.classList.add("active");
      tab.setAttribute("aria-selected", "true");
      const mode = tab.getAttribute("data-tab");
      if (mode === "signup") {
        loginForm.hidden = true;
        signupForm.hidden = false;
      } else {
        signupForm.hidden = true;
        loginForm.hidden = false;
      }
    });
  });

  // Pointer-position glow on submit buttons
  document.querySelectorAll(".auth-submit-btn").forEach((btn) => {
    const updatePos = (clientX, clientY) => {
      const rect = btn.getBoundingClientRect();
      const x = ((clientX - rect.left) / rect.width) * 100;
      const y = ((clientY - rect.top) / rect.height) * 100;
      btn.style.setProperty("--mx", `${x}%`);
      btn.style.setProperty("--my", `${y}%`);
    };
    btn.addEventListener("mousemove", (e) => updatePos(e.clientX, e.clientY));
    btn.addEventListener("touchstart", (e) => {
      if (e.touches[0]) updatePos(e.touches[0].clientX, e.touches[0].clientY);
    }, { passive: true });
  });

  loginForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    clearAlerts();
    const username = document.getElementById("loginUsername").value.trim();
    const password = document.getElementById("loginPassword").value;
    if (!username || !password) {
      showError("Please enter both username and password.");
      return;
    }
    const btn = document.getElementById("loginSubmitBtn");
    setLoading(btn, true);
    try {
      const resp = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
        body: JSON.stringify({ username, password }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        showError(data.error || "Sign in failed.");
        setLoading(btn, false);
        return;
      }
      showSuccess("Signed in. Redirecting...");
      window.location.href = data.redirect || "/dashboard";
    } catch {
      showError("Network error while signing in. Please try again.");
      setLoading(btn, false);
    }
  });

  signupForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    clearAlerts();
    const username = document.getElementById("signupUsername").value.trim();
    const password = document.getElementById("signupPassword").value;
    const confirmPassword = document.getElementById("signupConfirm").value;

    if (!username || !password || !confirmPassword) {
      showError("All registration fields are required.");
      return;
    }
    if (password.length < 8) {
      showError("Password must be at least 8 characters long.");
      return;
    }
    if (password !== confirmPassword) {
      showError("Password and Confirm Password do not match.");
      return;
    }

    const btn = document.getElementById("signupSubmitBtn");
    setLoading(btn, true);
    try {
      const resp = await fetch("/api/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
        body: JSON.stringify({ username, password, confirm_password: confirmPassword }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        showError(data.error || "Account creation failed.");
        setLoading(btn, false);
        return;
      }
      showSuccess("Account created. Launching dashboard...");
      window.location.href = data.redirect || "/dashboard";
    } catch {
      showError("Network error while creating account. Please try again.");
      setLoading(btn, false);
    }
  });

  // Lightweight snowfall respecting reduced-motion accessibility settings
  const canvas = document.getElementById("snowfallCanvas");
  const reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (canvas && !reducedMotion) {
    const ctx = canvas.getContext("2d");
    let width = (canvas.width = window.innerWidth);
    let height = (canvas.height = window.innerHeight);
    const flakeCount = Math.min(48, Math.max(20, Math.floor(width / 28)));
    const flakes = Array.from({ length: flakeCount }, () => ({
      x: Math.random() * width,
      y: Math.random() * height,
      r: 1 + Math.random() * 2.1,
      vy: 0.4 + Math.random() * 0.9,
      vx: (Math.random() - 0.5) * 0.35,
      alpha: 0.25 + Math.random() * 0.45,
    }));

    window.addEventListener("resize", () => {
      width = canvas.width = window.innerWidth;
      height = canvas.height = window.innerHeight;
    });

    function tick() {
      ctx.clearRect(0, 0, width, height);
      for (const f of flakes) {
        f.y += f.vy;
        f.x += f.vx;
        if (f.y > height) {
          f.y = -4;
          f.x = Math.random() * width;
        }
        if (f.x > width) f.x = 0;
        if (f.x < 0) f.x = width;
        ctx.beginPath();
        ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(255, 220, 225, ${f.alpha})`;
        ctx.fill();
      }
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  }
})();