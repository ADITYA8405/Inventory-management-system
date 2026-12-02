// Live line totals, order total and stock warnings on the sales order form.
// Display only: prices are recalculated and stock is re-checked on the server
// when the order is saved and confirmed. Money is handled in integer paise to
// avoid floating-point rounding.
(() => {
  const table = document.querySelector("[data-sales-lines]");
  if (!table) return;
  const totalCell = document.querySelector("[data-sales-total]");
  const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });

  const toPaise = (text) => {
    const [whole, fraction = ""] = String(text || "0").split(".");
    return Number(whole) * 100 + Number((fraction + "00").slice(0, 2));
  };
  const formatPaise = (paise) => inr.format(paise / 100);

  const update = () => {
    let total = 0;
    table.querySelectorAll("tbody tr").forEach((row) => {
      const select = row.querySelector("select");
      const qtyInput = row.querySelector('input[type="number"]');
      const removed = row.querySelector('input[type="checkbox"]')?.checked;
      const lineCell = row.querySelector("[data-line-total]");
      const warning = row.querySelector("[data-stock-warning]");
      const option = select?.selectedOptions[0];
      const quantity = parseInt(qtyInput?.value, 10);
      if (!option?.dataset.price || !(quantity > 0) || removed) {
        if (lineCell) lineCell.textContent = "—";
        if (warning) warning.hidden = true;
        return;
      }
      const line = toPaise(option.dataset.price) * quantity;
      total += line;
      if (lineCell) lineCell.textContent = formatPaise(line);
      if (warning) {
        const stock = parseInt(option.dataset.stock, 10);
        warning.hidden = !(quantity > stock);
        warning.textContent = `Only ${stock} in stock`;
      }
    });
    if (totalCell) totalCell.textContent = formatPaise(total);
  };

  table.addEventListener("input", update);
  table.addEventListener("change", update);
  update();
})();
