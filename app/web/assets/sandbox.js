const wallets = ["asha", "dev"].map((slug) => {
  const card = document.querySelector(`[data-wallet="${slug}"]`);
  return {
    slug,
    name: card.querySelector("[data-account-name]").textContent,
    card,
    id: null,
    balance: null,
    pendingDeposit: null,
    lastTransfer: null,
  };
});

const history = document.querySelector("#activity-list");
const emptyHistory = document.querySelector("#activity-empty");
const storageKey = "wallet-sandbox-accounts";
const numberFormat = new Intl.NumberFormat("en-IN");
const timeFormat = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });

let busy = false;

function amountFrom(input) {
  const raw = input.value.trim();
  const amount = Number(raw);
  if (!/^\d+$/.test(raw) || !Number.isSafeInteger(amount) || amount <= 0) {
    throw new Error("Enter a positive whole number of paise.");
  }
  return amount;
}

function rupees(paise) {
  const value = BigInt(paise);
  return `₹${numberFormat.format(value / 100n)}.${String(value % 100n).padStart(2, "0")}`;
}

function render() {
  const ready = wallets.every(({ id }) => id);
  for (const wallet of wallets) {
    const { card, balance, id, name, lastTransfer } = wallet;
    const accountAction = card.querySelector("[data-account-action]");
    accountAction.textContent = id ? "Read balance" : "Create account";
    accountAction.setAttribute("aria-label", id ? `Read ${name}'s balance` : `Create ${name}'s account`);
    accountAction.disabled = busy;
    const accountId = card.querySelector("[data-account-id]");
    accountId.textContent = id ?? "";
    accountId.title = id ?? "";
    card.querySelector("[data-balance]").textContent = balance === null ? "—" : rupees(balance);
    card.querySelector("[data-paise]").textContent = balance === null
      ? (id ? "Balance unavailable" : "Account pending")
      : `${numberFormat.format(balance)} paise`;
    for (const input of card.querySelectorAll("[data-deposit] input, [data-deposit] button")) {
      input.disabled = busy || !id;
    }
    for (const input of card.querySelectorAll("[data-transfer] input, [data-transfer] button")) {
      input.disabled = busy || !ready;
    }
    card.querySelector("[data-overdraw]").disabled =
      busy || !ready || balance === null || balance >= Number.MAX_SAFE_INTEGER;
    const canReplay = lastTransfer
      && lastTransfer.body.from_account_id === id
      && lastTransfer.body.to_account_id === lastTransfer.target.id;
    card.querySelector("[data-replay]").disabled = busy || !ready || !canReplay;
  }
}

function announce(wallet, message, tone = "neutral") {
  const note = wallet.card.querySelector("[data-note]");
  note.textContent = message;
  note.dataset.tone = tone;
}

function showAccountReadiness() {
  const message = wallets.every(({ id }) => id) ? "Ready to send." : "Create both accounts to transfer.";
  for (const wallet of wallets) announce(wallet, message);
}

function record(action, detail, status, failed = false) {
  const entry = document.createElement("li");
  entry.className = "activity-entry";
  entry.dataset.tone = failed ? "error" : "success";
  const text = document.createElement("div");
  const title = document.createElement("strong");
  title.textContent = action;
  const description = document.createElement("p");
  description.textContent = detail;
  text.append(title, description);
  const meta = document.createElement("span");
  meta.className = "activity-meta";
  meta.textContent = status ? `HTTP ${status}` : timeFormat.format(new Date());
  entry.append(text, meta);
  history.prepend(entry);
  if (history.children.length > 8) history.lastElementChild.remove();
  emptyHistory.hidden = true;
}

async function request(path, { method = "GET", body, key } = {}) {
  const headers = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (key) headers["Idempotency-Key"] = key;
  let response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(15000),
    });
  } catch {
    throw new Error("The connection was interrupted. Read the balances to check the result.");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const message = data?.detail?.message
      ?? (response.status === 422 ? "Check the amount and account details." : "The service could not complete this request.");
    throw Object.assign(new Error(message), { status: response.status });
  }
  if (data === null) throw new Error("The service returned an unreadable response.");
  return { data, status: response.status };
}

async function run(wallet, action, work) {
  if (busy) return;
  busy = true;
  render();
  try {
    await work();
  } catch (error) {
    record(action, error.message, error.status, true);
    announce(wallet, error.message, "error");
  } finally {
    busy = false;
    render();
  }
}

function rememberAccounts() {
  try {
    sessionStorage.setItem(storageKey, JSON.stringify(Object.fromEntries(
      wallets.map(({ slug, id }) => [slug, id]),
    )));
  } catch {
    // The live demo still works when browser storage is disabled.
  }
}

async function readBalance(wallet) {
  try {
    const response = await request(`/accounts/${wallet.id}/balance`);
    wallet.balance = response.data.balance_paise;
    return response;
  } catch (error) {
    if (error.status === 404) {
      wallet.id = null;
      wallet.balance = null;
      rememberAccounts();
      showAccountReadiness();
    }
    throw error;
  }
}

async function createOrRead(wallet) {
  if (wallet.id) {
    const response = await readBalance(wallet);
    record(`Read ${wallet.name}'s balance`, rupees(wallet.balance), response.status);
    return;
  }
  const response = await request("/accounts/create", { method: "POST" });
  wallet.id = response.data.id;
  wallet.balance = response.data.balance_paise;
  rememberAccounts();
  record(`${wallet.name}'s account created`, "Starting balance is ₹0.00.", response.status);
  showAccountReadiness();
}

async function deposit(wallet, input) {
  const amount = amountFrom(input);
  const key = wallet.pendingDeposit?.amount === amount
    ? wallet.pendingDeposit.key
    : crypto.randomUUID();
  // Reuse the deposit key if a failed connection leaves the outcome unknown.
  wallet.pendingDeposit = { amount, key };
  const response = await request(`/accounts/${wallet.id}/deposits`, {
    method: "POST",
    body: { amount_paise: amount },
    key,
  });
  wallet.pendingDeposit = null;
  wallet.balance = response.data.balance_paise;
  record(`Deposited to ${wallet.name}`, `${rupees(amount)} added to the account.`, response.status);
}

function transferCommand(source, amount) {
  const target = wallets.find((wallet) => wallet !== source);
  return {
    source,
    target,
    key: crypto.randomUUID(),
    body: { from_account_id: source.id, to_account_id: target.id, amount_paise: amount },
  };
}

async function sendTransfer(command, replay = false) {
  const { source, target, key, body } = command;
  const { data, status } = await request("/transfers", { method: "POST", body, key });
  const detail = `${source.name} → ${target.name} · ${rupees(body.amount_paise)}`;
  if (replay) {
    // A replay returns the original receipt. Read current balances separately.
    await Promise.all([readBalance(source), readBalance(target)]);
    record("Transfer replayed", detail, status);
    announce(source, "Retry completed. Current balances were refreshed.", "success");
    return;
  }
  source.balance = data.from_balance_paise;
  target.balance = data.to_balance_paise;
  record("Transfer completed", detail, status);
  announce(source, `${rupees(body.amount_paise)} sent to ${target.name}.`, "success");
  announce(target, `${rupees(body.amount_paise)} received from ${source.name}.`, "success");
}

for (const wallet of wallets) {
  wallet.card.querySelector("[data-account-action]").addEventListener("click", () => {
    run(wallet, `${wallet.name}'s account`, () => createOrRead(wallet));
  });
  const depositForm = wallet.card.querySelector("[data-deposit]");
  depositForm.addEventListener("submit", (event) => {
    event.preventDefault();
    run(wallet, `Deposit to ${wallet.name}`, () => deposit(wallet, depositForm.elements.amount));
  });
  const transferForm = wallet.card.querySelector("[data-transfer]");
  transferForm.addEventListener("submit", (event) => {
    event.preventDefault();
    run(wallet, "Transfer", async () => {
      wallet.lastTransfer = transferCommand(wallet, amountFrom(transferForm.elements.amount));
      await sendTransfer(wallet.lastTransfer);
    });
  });
  wallet.card.querySelector("[data-overdraw]").addEventListener("click", () => {
    run(wallet, "Overdraw check", () => sendTransfer(transferCommand(wallet, wallet.balance + 1)));
  });
  wallet.card.querySelector("[data-replay]").addEventListener("click", () => {
    run(wallet, "Transfer retry", () => sendTransfer(wallet.lastTransfer, true));
  });
}

try {
  const saved = JSON.parse(sessionStorage.getItem(storageKey));
  for (const wallet of wallets) wallet.id = saved?.[wallet.slug] ?? null;
} catch {
  // If stored data is unavailable, start with empty account cards.
}

const existingAccounts = wallets.filter(({ id }) => id);
if (existingAccounts.length) {
  busy = true;
  render();
  const restored = await Promise.allSettled(existingAccounts.map(readBalance));
  showAccountReadiness();
  restored.forEach((result, index) => {
    if (result.status !== "rejected") return;
    const wallet = existingAccounts[index];
    record(`Read ${wallet.name}'s balance`, result.reason.message, result.reason.status, true);
    announce(wallet, result.reason.message, "error");
  });
  busy = false;
}
render();
