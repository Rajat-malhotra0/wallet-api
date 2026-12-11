import { startActivity } from "./activity.js";

export async function request(path, { method = "GET", body, key } = {}) {
  const finish = startActivity({ method, path, body, key });
  const headers = { Accept: "application/json", "X-Wallet-Trace": "1" };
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
    const message = "The connection was interrupted. Read the balances to check the result.";
    finish({ message });
    throw new Error(message);
  }

  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const message = data?.detail?.message
      ?? (response.status === 422 ? "Check the amount and account details." : "The service could not complete this request.");
    finish({ response, data, message });
    throw Object.assign(new Error(message), { status: response.status });
  }
  if (data === null) {
    const message = "The service returned an unreadable response.";
    finish({ response, message });
    throw new Error(message);
  }
  finish({ response, data });
  return data;
}
