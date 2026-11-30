(() => {
  const dialog = document.querySelector("#action-confirm");
  const title = document.querySelector("#confirm-title");
  const message = document.querySelector("#confirm-message");
  const confirm = document.querySelector("#confirm-action");
  let pending = null;
  let confirmedForm = null;

  // Mutating forms retain their native submitter values and keyboard behavior.
  document.addEventListener("submit", event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || form.method !== "post") return;
    if (form.getAttribute("aria-busy") === "true") {
      event.preventDefault();
      return;
    }

    const button = event.submitter;
    let confirmationTitle = button?.dataset.confirmTitle;
    let confirmationMessage = button?.dataset.confirmMessage;
    if (form.hasAttribute("data-settings")) {
      const live = form.dataset.wasDry === "true" && !form.elements.dry_run.checked;
      const paid = form.dataset.wasPaid === "false" && form.elements.paid_enabled.checked;
      if (live || paid) {
        confirmationTitle = "Save automation settings";
        confirmationMessage = [
          live ? "Turn on live Pinterest deliveries for approved pins." : "",
          paid ? "Allow configured providers to make billable API calls within the daily budget." : "",
        ].filter(Boolean).join(" ");
      }
    }

    if (confirmationMessage && dialog?.showModal && form !== confirmedForm) {
      event.preventDefault();
      title.textContent = confirmationTitle;
      message.textContent = confirmationMessage;
      confirm.textContent = confirmationTitle;
      dialog.returnValue = "";
      pending = {form, button};
      dialog.showModal();
      return;
    }
    confirmedForm = null;
    form.setAttribute("aria-busy", "true");
  });

  dialog?.addEventListener("close", () => {
    if (!pending) return;
    const {form, button} = pending;
    pending = null;
    if (dialog.returnValue === "confirm") {
      confirmedForm = form;
      form.requestSubmit(button || undefined);
    } else {
      button?.focus();
    }
  });

  // Restore submit state if browser history restores a cached page.
  window.addEventListener("pageshow", () => {
    document.querySelectorAll("form[aria-busy='true']").forEach(form => form.removeAttribute("aria-busy"));
  });
  document.querySelector(".notice[role='alert']")?.focus();
})();
