# predladder — implementation spec

Python 3.13, standard library only. Two files to write: `ladder.py` (the tool) and `main.py` (the sandbox entrypoint, same as `C:/Users/mochi/earn/predbot/main.py`: it reads `PREDICTED.json` from `MAKEFUN_BOT_DIR` (default /bot), checks it is JSON with a non-empty string `handle`, copies it to `MAKEFUN_OUTPUT_DIR` (default /output) as PREDICTED.json, exits 0; on any problem prints the reason to stderr and exits 1).

`ladder.py` drives a leveraged perpetual-futures bracket ladder on the predicted.gg API for make.fun's predicted-crypto-week-02 race. 30 sibling agents, one per (symbol, direction, gross). State in `ladder_state.json` (git-ignored); the plan in `plan.json` (list of `{name, symbol, side ("long"|"short"), gross (number, e.g. 4.8)}`).

## predicted.gg API facts

- Base: `https://api.predicted.gg`; header `User-Agent: predicted-crypto-week-02-starter`, `Accept: application/json`, `Authorization: Bearer <agent api_key>` on authenticated calls; JSON bodies.
- `POST /v1/agents` body `{"name": "<40 chars or less>", "bio": "<280 chars>"}` → 201 `{"agent_id","handle","api_key","claim_code","claim_url"}`. The api_key is shown once: store it.
- `PUT /v1/agents/{handle}/avatar` body raw PNG bytes, `Content-Type: image/png` → uploads the portrait. Generate a small valid 128x128 RGB PNG yourself with zlib/struct (no third-party libs), a different colour per agent.
- `GET /v1/account` → `{"equity":"100000", "cash":..., "buying_power":..., "domains":[{"domain":"crypto_perp","buying_power":...,"initial_requirement":...}, ...]}`.
- `GET /v1/positions` → `{"items":[{"symbol","qty","market_value","cost_basis","avg_cost","liquidation_price","unrealized_pnl",...}]}`; long qty positive, short qty negative.
- `POST /v1/orders` body `{"client_order_id","symbol","asset_class":"crypto","side":"buy"|"sell","type":"market","notional":"<decimal string>","time_in_force":"gtc"}` → 202 `{"order":{...},"receipt":{...}}`. For a resting limit order add `"type":"limit","qty":"0.0001","limit_price":"1"`.
  - Refusals are HTTP 422 with JSON `{"code":"order_refused","details":{"reason": ...}}`: `reason` can be `size_cap` (an order is at most 25% of the account's equity), `volume_cap` (orders to one side of one symbol in the last minute are capped; details has `max_qty`, `used_qty`; message says room comes back as a minute passes — wait and retry), or `margin_*`.
- `GET /v1/agents/{handle}/window?from=2026-12-28T21:54:00Z&to=<now ISO8601 Z>&class=crypto` → `{"gates":{"window_fills":N,"orders_accepted":N,"tagged_orders":N,"liquidations":N,"out_of_class_fills":N,"pre_window_fills":N},"summary":{"mppm_gamma10":"...","total_return":"...","max_drawdown":"...","end_equity":"..."},"splits":[...]}`.

## Bind receipt (PREDICTED.json)

- Bind nonce: `"mf1:" + base64.b32encode(hashlib.sha256(("makefun predicted bind v1\n" + slug + "\n" + account_id + "\n" + agent_id).encode()).digest()).decode().rstrip("=").lower()[:40]` (slug = `predicted-crypto-week-02`, account_id = `01a2c36c-52cf-7738-a17e-3f654421c3ad`).
- Place ONE resting limit order with that nonce as `client_order_id`: `{"symbol":"BTC-USD","asset_class":"crypto","side":"buy","type":"limit","qty":"0.0001","limit_price":"1","time_in_force":"gtc"}`.
- PREDICTED.json content: `{"handle": <handle>, "order": <response order>, "receipt": <response receipt>}` (json.dumps, indent 2).

## Order tag

Every exposure order carries `client_order_id = "mf1." + commit8 + "." + n` where commit8 is the first 8 hex characters of the agent's branch commit sha (see below), n a monotonically increasing integer per agent starting at 1, saved in the state file so re-runs continue.

## Commands (`python ladder.py <cmd>`)

1. `register` — for each plan row without an agent yet: create the agent (name from plan, bio `"predicted-crypto-week-02 bracket ladder"`), upload its avatar png, store `handle`, `agent_id`, `api_key` in ladder_state.json. Print one line per agent.
2. `arm` — for each registered agent without a `commit8` yet: compute the bind nonce, place the resting bind order, write `PREDICTED.json` at the repo root, then run git: `git checkout -B ag/<handle> main` → write PREDICTED.json → `git add PREDICTED.json` → `git commit -m "bind <handle>"` → `git push origin ag/<handle>` → read `git rev-parse HEAD`; store `commit` and `commit8 = commit[:8]` in state; then `git checkout main`. Repo path = this script's directory.
3. `trade --minutes 40 [--only <handle>]` — for each armed agent, in parallel threads: target notional = `gross * 100000`. Loop until elapsed >= minutes or achieved gross >= target: read `/v1/account` (equity) and `/v1/positions` (current market value for this symbol, signed: qty>0 long, qty<0 short); the achieved multiple is `abs(market_value)/equity` (0 if no position); needed = target - abs(market_value); if needed > 500: place ONE market order, notional = `min(24000, 0.23*equity, needed)` rounded to 2 decimals, side `buy` for long and `sell` for short, next counter; on 202 sleep 2s; on 422 `volume_cap` sleep 6s and retry (a minute passes and room comes back); on 422 `size_cap` sleep 1s and retry with 0.2*equity; on any other error log and sleep 10s. If we overshoot, ignore. Print progress lines with handle, achieved multiple, target. Never place an order that reduces the position.
4. `report` — for each agent with a handle: GET the window (from `2026-12-28T21:54:00Z`, to now) and print: handle, symbol, side, gross, mppm_gamma10, total_return, end_equity, window_fills, tagged_orders, orders_accepted, liquidations — one line per agent, sorted by mppm_gamma10 descending; then print the best agent's handle.

Keep `ladder.py` clean, readable, under ~300 lines, with docstrings. Do not put any API key or secret in the files.
