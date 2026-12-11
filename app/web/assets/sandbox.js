import { request } from "./api.js";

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

const storageKey = "wallet-sandbox-accounts";
const numberFormat = new Intl.NumberFormat("en-IN");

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

async function run(wallet, work) {
  if (busy) return;
  busy = true;
  render();
  try {
    await work();
  } catch (error) {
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
    const balance = await request(`/accounts/${wallet.id}/balance`);
    wallet.balance = balance.balance_paise;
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
    await readBalance(wallet);
    announce(wallet, `Balance read: ${rupees(wallet.balance)}.`, "success");
    return;
  }
  const account = await request("/accounts", { method: "POST" });
  wallet.id = account.id;
  wallet.balance = account.balance_paise;
  rememberAccounts();
  showAccountReadiness();
}

async function deposit(wallet, input) {
  const amount = amountFrom(input);
  const key = wallet.pendingDeposit?.amount === amount
    ? wallet.pendingDeposit.key
    : crypto.randomUUID();
  // Keep the key until the server answers, so a retry after a lost connection cannot pay twice.
  wallet.pendingDeposit = { amount, key };
  let balance;
  try {
    balance = await request(`/accounts/${wallet.id}/deposits`, {
      method: "POST",
      body: { amount_paise: amount },
      key,
    });
  } catch (error) {
    // A 4xx is a final answer saved with the key; a new attempt needs a new key.
    if (error.status < 500) wallet.pendingDeposit = null;
    throw error;
  }
  wallet.pendingDeposit = null;
  wallet.balance = balance.balance_paise;
  announce(wallet, `${rupees(amount)} added to the account.`, "success");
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
  const data = await request("/transfers", { method: "POST", body, key });
  if (replay) {
    // A replay returns the original receipt. Read current balances separately.
    await Promise.all([readBalance(source), readBalance(target)]);
    announce(source, "Retry completed. Current balances were refreshed.", "success");
    return;
  }
  source.balance = data.from_balance_paise;
  target.balance = data.to_balance_paise;
  announce(source, `${rupees(body.amount_paise)} sent to ${target.name}.`, "success");
  announce(target, `${rupees(body.amount_paise)} received from ${source.name}.`, "success");
}

for (const wallet of wallets) {
  wallet.card.querySelector("[data-account-action]").addEventListener("click", () => {
    run(wallet, () => createOrRead(wallet));
  });
  const depositForm = wallet.card.querySelector("[data-deposit]");
  depositForm.addEventListener("submit", (event) => {
    event.preventDefault();
    run(wallet, () => deposit(wallet, depositForm.elements.amount));
  });
  const transferForm = wallet.card.querySelector("[data-transfer]");
  transferForm.addEventListener("submit", (event) => {
    event.preventDefault();
    run(wallet, async () => {
      wallet.lastTransfer = transferCommand(wallet, amountFrom(transferForm.elements.amount));
      await sendTransfer(wallet.lastTransfer);
    });
  });
  wallet.card.querySelector("[data-overdraw]").addEventListener("click", () => {
    run(wallet, () => sendTransfer(transferCommand(wallet, wallet.balance + 1)));
  });
  wallet.card.querySelector("[data-replay]").addEventListener("click", () => {
    run(wallet, () => sendTransfer(wallet.lastTransfer, true));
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
    announce(wallet, result.reason.message, "error");
  });
  busy = false;
}
render();
