const byId = (id) => document.getElementById(id);
let token = "";
let current = "overview";
let bars = [];
let receipts = [];
let orderKey = null;
let orderIntent = null;
const symbol = () => byId("symbol").value;
const money = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
const percent = (value) => (100 * value).toFixed(2) + "%";
const element = (name, value) => {
  const node = document.createElement(name);
  if (value !== undefined) node.textContent = value;
  return node;
};

async function api(path, body, headers = {}) {
  const response = await fetch("/v1" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: {Authorization: "Bearer " + token, "Content-Type": "application/json", ...headers},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const payload = await response.json();
  if (!response.ok) throw Error(typeof payload.detail === "string" ? payload.detail : JSON.stringify(payload.detail));
  return payload;
}

const report = (message) => { byId("message").textContent = message; };
const run = (action) => async (event) => {
  event?.preventDefault();
  const control = event?.submitter || (event?.currentTarget instanceof HTMLButtonElement ? event.currentTarget : null);
  if (control) control.disabled = true;
  report("");
  try { await action(event); } catch (error) { report(error.message); }
  finally { if (control && control.id !== "advance" && control.id !== "halt") control.disabled = false; }
};
const values = (form) => Object.fromEntries(new FormData(form));
const render = (target, data) => byId(target).replaceChildren(element("pre", JSON.stringify(data, null, 2)));

function table(id, headers, rows) {
  const container = element("div");
  container.className = "table-wrap";
  const grid = element("table");
  const head = grid.createTHead().insertRow();
  headers.forEach((label) => head.append(element("th", label)));
  const body = grid.createTBody();
  rows.forEach((row) => {
    const tr = body.insertRow();
    row.forEach((value) => {
      const cell = tr.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value;
    });
  });
  container.append(grid);
  byId(id).replaceChildren(container);
}

function chart() {
  const canvas = byId("chart");
  const {width, height} = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const pen = canvas.getContext("2d");
  pen.scale(scale, scale);
  if (bars.length < 2) return;
  const left = 50, right = width - 12, top = 13, bottom = height - 29;
  const prices = bars.map((bar) => bar.close);
  const low = Math.min(...prices), high = Math.max(...prices);
  const x = (index) => left + index * (right - left) / (prices.length - 1);
  const y = (price) => bottom - (price - low) * (bottom - top) / (high - low || 1);
  pen.font = "11px monospace";
  pen.fillStyle = "#a0b0c3";
  pen.strokeStyle = "#273747";
  for (let step = 0; step <= 4; step++) {
    const price = low + (high - low) * step / 4;
    const row = y(price);
    pen.fillText(price.toFixed(1), 3, row + 4);
    pen.beginPath(); pen.moveTo(left, row); pen.lineTo(right, row); pen.stroke();
  }
  pen.fillText(bars[0].time.slice(0, 10), left, height - 7);
  pen.textAlign = "right";
  pen.fillText(bars.at(-1).time.slice(0, 10), right, height - 7);
  pen.strokeStyle = "#69e4b4";
  pen.lineWidth = 2;
  pen.beginPath();
  prices.forEach((price, index) => index ? pen.lineTo(x(index), y(price)) : pen.moveTo(x(index), y(price)));
  pen.stroke();
}

async function overview() {
  const [market, regimes, [portfolio]] = await Promise.all([
    api("/markets/" + symbol() + "/state"), api("/regimes"), api("/portfolios"),
  ]);
  bars = market.bars;
  byId("chart-caption").textContent = symbol() + " · Synthetic daily close";
  const metrics = [["Closing price", money.format(bars.at(-1).close)], ["Regime", market.regime.label.replaceAll("_", " ")],
    ["Annualized volatility", percent(market.regime.volatility)], ["Paper equity", money.format(portfolio.equity)]];
  byId("metrics").replaceChildren(...metrics.map(([label, value]) => {
    const tile = element("article"); tile.className = "metric"; tile.append(element("small", label), element("strong", value)); return tile;
  }));
  table("regime-table", ["Instrument", "Condition", "Confidence score", "Annualized volatility", "Break score"],
    Object.entries(regimes).map(([name, state]) => [name, state.label.replaceAll("_", " "), percent(state.confidence), percent(state.volatility), state.break_score]));
  chart();
}

async function refresh() {
  if (!token) return;
  const status = await api("/system/status");
  byId("system-status").textContent = (status.halted ? "Trading halted" : "Paper account") + " · " + status.clock.slice(0, 10);
  byId("advance").disabled = status.tick >= status.last_tick;
  if (current === "overview") await overview();
  if (current === "live") await liveData();
  if (current === "risk") {
    render("portfolio", await api("/portfolios"));
    render("policy", await api("/portfolios/paper/risk"));
    byId("halt").disabled = status.halted;
  }
  if (current === "world") {
    const beliefs = await api("/world/beliefs");
    byId("belief-form").elements.supersedes.replaceChildren(new Option("New belief", ""),
      ...beliefs.filter((belief) => belief.symbol === symbol()).map((belief) => new Option(belief.claim, belief.id)));
    table("beliefs", ["Instrument", "Belief", "Knowledge time", "Confidence", "Revision"],
      beliefs.map((belief) => [belief.symbol, belief.claim, belief.knowledge_time, percent(belief.confidence), belief.supersedes || "Initial"]));
  }
  if (current === "execution") {
    const orders = await api("/orders");
    table("orders", ["Instrument", "Side", "Quantity", "Filled", "Status", "Risk", "Action"], orders.map((order) => {
      const cancel = element("button", "Cancel");
      cancel.onclick = run(async () => { await api("/orders/" + order.id + "/cancel", {}); await refresh(); });
      return [order.symbol, order.side, order.quantity, order.quantity - order.remaining, order.status,
        order.reasons.join(", "), ["open", "partial"].includes(order.status) ? cancel : ""];
    }));
  }
  if (current === "trust") {
    receipts = await api("/trust/receipts");
    table("receipts", ["Sequence", "Action", "SHA-256", "Integrity"], receipts.map((receipt) => {
      const verify = element("button", "Verify");
      verify.onclick = run(async () => {
        const result = await api("/trust/verify/" + receipt.id);
        report(result.valid ? "Receipt chain verified." : "Receipt chain failed verification.");
      });
      return [receipt.sequence, receipt.action, receipt.hash, verify];
    }));
  }
}

async function liveData() {
  const results = await Promise.allSettled([
    api("/live/crypto/BTC-USD/ticker"), api("/live/crypto/ETH-USD/ticker"),
    api("/live/macro/DFF"), api("/live/filings/0000320193"),
  ]);
  const [btc, eth, macro, filings] = results;
  const quoteRow = (entry, symbol) => entry.status === "fulfilled"
    ? [symbol, money.format(entry.value.price), entry.value.event_time, entry.value.stale ? "Stale" : "Current"]
    : [symbol, "—", "—", entry.reason.message];
  table("live-crypto", ["Instrument", "Last trade", "Event time", "Status"],
    [quoteRow(btc, "BTC-USD"), quoteRow(eth, "ETH-USD")]);
  if (macro.status === "fulfilled") {
    table("live-macro", ["Observation date", "Rate"],
      macro.value.observations.slice(-5).reverse().map((row) => [row.observation_date, row.value + "%"]));
  } else {
    byId("live-macro").replaceChildren(element("p", macro.reason.message));
  }
  if (filings.status === "fulfilled") {
    table("live-filings", ["Form", "Filing date", "Accession"],
      filings.value.filings.slice(0, 5).map((row) => [row.form, row.filing_date, row.accession]));
  } else {
    byId("live-filings").replaceChildren(element("p", filings.reason.message));
  }
}

byId("auth").onsubmit = run(async () => {
  token = byId("token").value;
  try { await refresh(); } catch (error) { token = ""; throw error; }
  byId("token").value = "";
  byId("auth").hidden = true;
});
for (const button of document.querySelectorAll("[data-tab]")) {
  button.onclick = async () => {
    byId(current).hidden = true;
    document.querySelector("[aria-current]")?.removeAttribute("aria-current");
    current = button.dataset.tab;
    button.setAttribute("aria-current", "page");
    byId(current).hidden = false;
    await run(refresh)();
  };
}
byId("advance").onclick = run(async () => { await api("/replay", {steps: 10}); await refresh(); });
byId("symbol").onchange = run(refresh);
byId("refresh-live").onclick = run(refresh);
window.addEventListener("resize", chart);
function researchInput() {
  const data = values(byId("research-form"));
  return {...data, symbol: symbol(), window: Number(data.window), cost_bps: Number(data.cost_bps)};
}
byId("research-form").onsubmit = run(async () => {
  const {equity, weights, ...summary} = await api("/backtests", researchInput());
  render("research-result", {...summary, ending_equity: equity.at(-1)});
});
byId("hypothesis").onclick = run(async () => render("research-result", await api("/research/hypotheses", researchInput())));
byId("simulation-form").onsubmit = run(async (event) => {
  const data = values(event.currentTarget);
  render("simulation-result", await api("/simulations", {...data, symbol: symbol(), trials: Number(data.trials)}));
});
byId("belief-form").onsubmit = run(async (event) => {
  const data = values(event.currentTarget);
  await api("/world/beliefs", {...data, symbol: symbol(), confidence: Number(data.confidence), supersedes: data.supersedes || null});
  event.target.reset();
  await refresh();
});
byId("order-form").onsubmit = run(async (event) => {
  const data = values(event.currentTarget);
  const order = {...data, symbol: symbol(), quantity: Number(data.quantity), limit: data.limit ? Number(data.limit) : null};
  const intent = JSON.stringify(order);
  if (orderIntent !== intent) { orderIntent = intent; orderKey = crypto.randomUUID(); }
  const result = await api("/orders/paper", order, {"Idempotency-Key": orderKey});
  orderIntent = null; orderKey = null;
  await refresh();
  report("Paper order " + result.status + (result.reasons.length ? " · " + result.reasons.join(", ") : ""));
});
byId("halt").onclick = run(async () => {
  if (!window.confirm("Halt paper trading and cancel outstanding orders in this workspace?")) return;
  await api("/emergency/kill-switch", {});
  await refresh();
});
byId("export").onclick = run(async () => {
  const response = await fetch("/v1/trust/receipts", {headers: {Authorization: "Bearer " + token}});
  if (!response.ok) throw Error("Receipt export failed (HTTP " + response.status + ")");
  const link = element("a");
  const url = URL.createObjectURL(await response.blob());
  link.href = url; link.download = "mc1-quant-receipts.json"; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
byId("disconnect").onclick = () => window.location.reload();
