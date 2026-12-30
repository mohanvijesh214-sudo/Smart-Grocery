/* Smart Grocery client-side UI helpers: dark mode, modals, delete confirmation, HTMX CSRF */
(function () {
  function safeGetTheme() {
    try {
      return window.localStorage.getItem("sg-theme");
    } catch (_) {
      return null;
    }
  }

  function safeSetTheme(val) {
    try {
      window.localStorage.setItem("sg-theme", val);
    } catch (_) {
      /* ignore storage restrictions in private/sandboxed webviews */
    }
  }

  // Attach Django CSRF token to every HTMX request
  document.addEventListener("htmx:configRequest", function (event) {
    const csrfInput = document.querySelector("[name=csrfmiddlewaretoken]");
    const cookieMatch = document.cookie.match(/csrftoken=([^;]+)/);
    const token = csrfInput ? csrfInput.value : (cookieMatch ? cookieMatch[1] : "");
    if (token) {
      event.detail.headers["X-CSRFToken"] = token;
    }
  });

  // Dark / light theme toggle (never throws even when localStorage is blocked)
  window.toggleTheme = function () {
    const root = document.documentElement;
    const isDark = root.classList.toggle("dark");
    root.setAttribute("data-theme", isDark ? "dark" : "light");
    safeSetTheme(isDark ? "dark" : "light");
    updateThemeLabels(isDark);
    if (typeof window.sgRefreshCharts === "function") {
      try { window.sgRefreshCharts(); } catch (_) {}
    }
  };

  function updateThemeLabels(isDark) {
    document.querySelectorAll("[data-theme-icon]").forEach(function (el) {
      el.textContent = isDark ? "light_mode" : "dark_mode";
    });
    document.querySelectorAll("[data-theme-label]").forEach(function (el) {
      el.textContent = isDark ? "Light mode" : "Dark mode";
    });
  }

  // Modal helpers (toggle both classes AND explicit inline display for reliability)
  window.openModal = function (id) {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.remove("hidden");
    el.classList.add("flex", "sg-modal-open");
    el.style.display = "flex";
    document.body.classList.add("overflow-hidden");
    const firstInput = el.querySelector("input:not([type=hidden]), select, button[type=submit]");
    if (firstInput) setTimeout(function () { try { firstInput.focus(); } catch (_) {} }, 60);
  };

  window.closeModal = function (id) {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.add("hidden");
    el.classList.remove("flex", "sg-modal-open");
    el.style.display = "none";
    document.body.classList.remove("overflow-hidden");
  };

  // Global confirm-before-delete dialog
  window.confirmDelete = function (actionUrl, itemName, detailText) {
    const form = document.getElementById("sg-confirm-delete-form");
    const titleEl = document.getElementById("sg-confirm-delete-name");
    const detailEl = document.getElementById("sg-confirm-delete-detail");
    if (!form) return;
    form.action = actionUrl;
    if (titleEl) titleEl.textContent = itemName || "this item";
    if (detailEl) detailEl.textContent = detailText || "This action will remove it from your active list.";
    window.openModal("sg-confirm-delete-modal");
  };

  // Mark-as-purchased modal helper on Shopping List
  window.openPurchaseModal = function (entryId, name, qty, unit, expectedPrice) {
    const form = document.getElementById("sg-purchase-form");
    if (!form) return;
    form.action = "/shopping-list/entries/" + entryId + "/purchase/";
    const nameEl = document.getElementById("sg-purchase-name");
    const unitEl = document.getElementById("sg-purchase-unit");
    const qtyEl = document.getElementById("sg-purchase-qty");
    const priceEl = document.getElementById("sg-purchase-price");
    if (nameEl) nameEl.textContent = name;
    if (unitEl) unitEl.textContent = unit;
    if (qtyEl) qtyEl.value = qty;
    if (priceEl) priceEl.value = expectedPrice;
    window.openModal("sg-purchase-modal");
  };

  // Usage check-in stepper helper
  window.stepUsageQty = function (itemId, delta, maxStock) {
    const input = document.getElementById("usage-qty-" + itemId);
    if (!input) return;
    const current = parseFloat(input.value) || 0;
    let next = Math.round((current + delta) * 1000) / 1000;
    if (next < 0) next = 0;
    if (typeof maxStock === "number" && !isNaN(maxStock) && next > maxStock) next = maxStock;
    input.value = next;
  };

  // Delegated click handler so buttons work even if inline onclick attributes are blocked
  document.addEventListener("click", function (event) {
    const target = event.target.closest("[data-sg-action]");
    if (!target) return;
    const action = target.getAttribute("data-sg-action");
    if (action === "toggle-theme") {
      event.preventDefault();
      window.toggleTheme();
    } else if (action === "open-modal") {
      event.preventDefault();
      const closeFirst = target.getAttribute("data-close-first");
      if (closeFirst) window.closeModal(closeFirst);
      window.openModal(target.getAttribute("data-target"));
    } else if (action === "close-modal") {
      event.preventDefault();
      window.closeModal(target.getAttribute("data-target"));
    } else if (action === "dismiss-parent") {
      event.preventDefault();
      const parent = target.closest("[data-toast-item]") || target.parentElement;
      if (parent) parent.remove();
    }
  });

  // Close modal when clicking directly on dark backdrop
  document.addEventListener("click", function (event) {
    const el = event.target;
    if (el && el.hasAttribute && el.hasAttribute("data-sg-modal") && el.id) {
      window.closeModal(el.id);
    }
  });

  // Close modals on Escape key
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
      document.querySelectorAll("[data-sg-modal].sg-modal-open, [data-sg-modal].flex").forEach(function (m) {
        window.closeModal(m.id);
      });
    }
  });

  function initThemeAndToasts() {
    const isDark = document.documentElement.classList.contains("dark") || safeGetTheme() === "dark";
    if (isDark) {
      document.documentElement.classList.add("dark");
      document.documentElement.setAttribute("data-theme", "dark");
    } else {
      document.documentElement.setAttribute("data-theme", "light");
    }
    updateThemeLabels(isDark);

    // Auto-fade non-error toasts after 6s
    document.querySelectorAll("[data-toast-auto]").forEach(function (el) {
      setTimeout(function () {
        el.style.opacity = "0";
        el.style.transition = "opacity 300ms ease-out";
        setTimeout(function () { el.remove(); }, 320);
      }, 6000);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initThemeAndToasts);
  } else {
    initThemeAndToasts();
  }

  // Read CSS theme color for Chart.js
  window.sgCssVar = function (name, fallback) {
    const val = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return val || fallback;
  };
})();
