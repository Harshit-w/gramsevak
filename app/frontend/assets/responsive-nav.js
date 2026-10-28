// Shared presentation-only navigation for the existing user and admin shells.
document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll("[data-responsive-nav]").forEach(function (sidebar) {
    const shell = sidebar.parentElement;
    const toggle = shell.querySelector("[data-nav-toggle]");
    const closeButton = sidebar.querySelector("[data-nav-close]");
    const backdrop = shell.querySelector("[data-nav-backdrop]");
    const main = shell.querySelector("main");
    const bar = shell.querySelector(".mobile-nav-bar");
    const compact = window.matchMedia("(max-width: 1023px)");

    function isOpen() {
      return shell.hasAttribute("data-nav-open");
    }

    function focusableItems() {
      return Array.from(sidebar.querySelectorAll("button, a[href], input, select, textarea, [tabindex]"))
        .filter(function (item) {
          return !item.disabled && item.tabIndex >= 0 && item.getClientRects().length > 0;
        });
    }

    function close(restoreFocus) {
      shell.removeAttribute("data-nav-open");
      toggle.setAttribute("aria-expanded", "false");
      backdrop.hidden = true;
      main.inert = false;
      bar.inert = false;
      sidebar.inert = compact.matches;
      sidebar.removeAttribute("role");
      sidebar.removeAttribute("aria-modal");
      if (compact.matches) sidebar.setAttribute("aria-hidden", "true");
      else sidebar.removeAttribute("aria-hidden");
      if (restoreFocus && compact.matches && toggle.getClientRects().length) toggle.focus();
    }

    function open() {
      if (!compact.matches) return;
      sidebar.inert = false;
      sidebar.removeAttribute("aria-hidden");
      sidebar.setAttribute("role", "dialog");
      sidebar.setAttribute("aria-modal", "true");
      shell.setAttribute("data-nav-open", "");
      toggle.setAttribute("aria-expanded", "true");
      backdrop.hidden = false;
      main.inert = true;
      bar.inert = true;
      requestAnimationFrame(function () {
        if (isOpen()) closeButton.focus();
      });
    }

    toggle.addEventListener("click", open);
    closeButton.addEventListener("click", function () { close(true); });
    backdrop.addEventListener("click", function () { close(true); });
    sidebar.addEventListener("click", function (event) {
      if (compact.matches && event.target.closest("[data-tab], #logoutBtn, #adminLogoutBtn")) close(true);
    });
    document.addEventListener("keydown", function (event) {
      if (!isOpen()) return;
      if (event.key === "Escape") {
        event.preventDefault();
        close(true);
      } else if (event.key === "Tab") {
        const items = focusableItems();
        const first = items[0] || sidebar;
        const last = items[items.length - 1] || sidebar;
        if (event.shiftKey && (document.activeElement === first || !sidebar.contains(document.activeElement))) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && (document.activeElement === last || !sidebar.contains(document.activeElement))) {
          event.preventDefault();
          first.focus();
        }
      }
    });
    document.addEventListener("focusin", function (event) {
      if (isOpen() && !sidebar.contains(event.target)) (focusableItems()[0] || sidebar).focus();
    });
    compact.addEventListener("change", function () {
      const navigationHadFocus = sidebar.contains(document.activeElement) || bar.contains(document.activeElement);
      close(false);
      if (navigationHadFocus) {
        const destination = compact.matches ? toggle : sidebar.querySelector("[data-tab].is-active");
        if (destination) destination.focus();
      }
    });
    new MutationObserver(function () {
      if (isOpen() && getComputedStyle(shell).display === "none") close(false);
    }).observe(shell, { attributes: true, attributeFilter: ["class", "style"] });
    close(false);
  });
});
