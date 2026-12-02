// Ask for confirmation before submitting any form with a data-confirm
// attribute, e.g. <form method="post" data-confirm="Deactivate this product?">.
// This is a usability guard only; the server still enforces permissions.
document.addEventListener("submit", (event) => {
  const message = event.target.dataset.confirm;
  if (message && !window.confirm(message)) {
    event.preventDefault();
  }
});
