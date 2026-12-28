export type Symbol = "ATLAS" | "MERIDIAN" | "NOVA";
export type Strategy = "cash" | "momentum" | "mean_reversion" | "volatility_target" | "regime_adaptive";
export type Order = {symbol: Symbol; side: "buy" | "sell"; quantity: number; limit?: number};
export type PaperOrder = Order & {
  id: string;
  mode: "paper";
  status: "open" | "partial" | "filled" | "cancelled" | "rejected";
  fills: Array<{quantity: number; price: string; fee: string; time: string}>;
  remaining: number;
  reasons: string[];
};
export type Research = {symbol?: Symbol; strategy?: Strategy; window?: number; cost_bps?: number};
export type Backtest = {
  id: string;
  mode: "synthetic";
  return: number;
  max_drawdown: number;
  equity: number[];
  critic: string[];
};

export class QuantError extends Error {
  constructor(readonly status: number, readonly details: unknown) {
    super("MC-1 Quant HTTP " + status);
  }
}

export class QuantClient {
  private endpoint: string;

  constructor(endpoint: string, private readonly token: string) {
    const url = new URL(endpoint);
    const loopback = ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname);
    if ((url.protocol !== "https:" && !(url.protocol === "http:" && loopback)) ||
        url.username || url.password || url.search || url.hash) {
      throw new TypeError("Use an HTTPS or loopback endpoint");
    }
    this.endpoint = endpoint.replace(/\/$/, "");
  }

  async request<T>(path: string, body?: unknown, key?: string): Promise<T> {
    if (!path.startsWith("/") || path.startsWith("//")) throw new TypeError("Use a relative API path");
    const headers = new Headers({Authorization: "Bearer " + this.token, "Content-Type": "application/json"});
    if (key) headers.set("Idempotency-Key", key);
    const response = await fetch(this.endpoint + "/v1" + path, {
      method: body === undefined ? "GET" : "POST",
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      redirect: "error",
    });
    const result: unknown = await response.json();
    if (!response.ok) throw new QuantError(response.status, result);
    return result as T;
  }

  backtest(config: Research = {}) {
    return this.request<Backtest>("/backtests", config);
  }

  risk(order: Order) {
    return this.request<{allowed: boolean; reasons: string[]; policy: number}>("/risk/evaluate", order);
  }

  paperOrder(order: Order, key: string = crypto.randomUUID()) {
    return this.request<PaperOrder>("/orders/paper", order, key);
  }
}
