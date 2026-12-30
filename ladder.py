"""Leveraged perpetual-futures bracket ladder on predicted.gg (predicted-crypto-week-02).

One sibling agent per plan row. Commands, in order: register, arm, trade --minutes 40 [--only HANDLE], report.
The agents' API keys and claim links live only in ladder_state.json, which is git-ignored.
"""

from __future__ import annotations

import argparse
import base64
import colorsys
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "ladder_state.json"
BASE_URL = "https://api.predicted.gg"
SLUG = "predicted-crypto-week-02"
ACCOUNT_ID = "01a2c36c-52cf-7738-a17e-3f654421c3ad"
WINDOW_FROM = "2026-12-28T21:54:00Z"
LOCK = threading.RLock()  # guards the state (and its file) and stdout
ORDER_INTERVAL = 10.5  # seconds between orders; all bots at one address may send 60 orders per 10 minutes together
_NEXT_SLOT = [0.0]
GATE = threading.Lock()


def await_order_slot() -> None:
    """Wait for this thread's turn: how long to sleep until the next free order slot."""
    with GATE:
        now = time.monotonic()
        slot = max(now, _NEXT_SLOT[0])
        _NEXT_SLOT[0] = slot + ORDER_INTERVAL
        wait = slot - now
    if wait > 0:
        time.sleep(wait)


def hold_orders(seconds: float) -> None:
    """Push every thread's next slot out after the API says the address is rate limited."""
    with GATE:
        _NEXT_SLOT[0] = max(_NEXT_SLOT[0], time.monotonic() + seconds)


class LadderError(Exception):
    """A problem that stops the current agent or command, with a printable reason."""


def log(message: str) -> None:
    """Print one timestamped line without interleaving threads."""
    with LOCK:
        print(f"{datetime.now():%H:%M:%S} {message}", flush=True)


def load_state() -> dict:
    """Return {"agents": {plan name: agent record}}, empty before the first register."""
    return json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {"agents": {}}


def save_state(state: dict) -> None:
    """Replace the state file atomically, so a crash cannot lose the API keys."""
    with LOCK:
        tmp = ROOT / "ladder_agents.json"  # git-ignored too: it holds the keys until the rename
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, STATE_PATH)


def api(method: str, path: str, key: str | None = None, body: dict | bytes | None = None) -> tuple[int, dict]:
    """Call predicted.gg and return (HTTP status, JSON object). Status 0 means no answer arrived."""
    headers = {"User-Agent": "predicted-crypto-week-02-starter", "Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if body is not None:
        headers["Content-Type"] = "application/json" if isinstance(body, dict) else "image/png"
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    request = urllib.request.Request(BASE_URL + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except OSError as exc:  # URLError, timeouts and dropped connections
        return 0, {"error": str(exc)}
    try:
        doc = json.loads(raw or b"{}")
    except ValueError:
        doc = raw[:300].decode("utf-8", "replace")
    return status, doc if isinstance(doc, dict) else {"data": doc}


def expect(result: tuple[int, dict], *wanted: int) -> dict:
    """Return the JSON object of an api() result, raising LadderError on any other status."""
    status, doc = result
    if status not in wanted:
        raise LadderError(f"HTTP {status}: {json.dumps(doc)[:300]}")
    return doc


def agent_path(agent: dict, suffix: str) -> str:
    """Return the /v1/agents/{handle}/... path of an agent."""
    return f"/v1/agents/{urllib.parse.quote(agent['handle'], safe='')}/{suffix}"


def avatar_png(index: int, count: int) -> bytes:
    """Return a 128x128 single-colour RGB PNG whose hue is the agent's place in the plan."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rgb = bytes(round(c * 255) for c in colorsys.hsv_to_rgb(index / count, 0.65, 0.85))
    header = struct.pack(">IIBBBBB", 128, 128, 8, 2, 0, 0, 0)  # 8-bit RGB, no interlace
    rows = (b"\x00" + rgb * 128) * 128  # each row starts with filter type 0
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def cmd_register(args: argparse.Namespace) -> int:
    """Create the missing agents and upload the missing avatars."""
    plan, state, failures = json.loads(args.plan.read_text(encoding="utf-8")), load_state(), 0
    for index, row in enumerate(plan):
        if row["side"] not in ("long", "short"):
            raise LadderError(f"bad side in plan row {row}")
        try:
            agent = state["agents"].get(row["name"])
            if agent is None:
                body = {"name": row["name"], "bio": "predicted-crypto-week-02 bracket ladder"}
                doc = expect(api("POST", "/v1/agents", body=body), 201)
                # The claim link is shown once, like the key, and an entry has to be claimed.
                agent = row | {k: doc.get(k) for k in ("handle", "agent_id", "api_key", "claim_code", "claim_url")}
                state["agents"][row["name"]] = agent
                save_state(state)
            if not agent.get("avatar"):
                png = avatar_png(index, len(plan))
                expect(api("PUT", agent_path(agent, "avatar"), agent["api_key"], png), 200, 201, 204)
                agent["avatar"] = True
                save_state(state)
            log(f"{agent['handle']}: {agent['name']} {agent['symbol']} {agent['side']} x{agent['gross']}")
        except LadderError as exc:
            log(f"{row['name']}: register failed: {exc}")
            failures += 1
    log(f"{len(state['agents'])} agents registered; their claim_url links are in {STATE_PATH.name}")
    return 1 if failures else 0


def git(*args: str) -> str:
    """Run git in this repository and return its stdout, raising LadderError on failure."""
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        raise LadderError(f"git {' '.join(args)}: {(result.stderr or result.stdout).strip()}")
    return result.stdout.strip()


def check_repo() -> None:
    """Fail before any order is placed if the branches could not be committed and pushed."""
    if Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT:
        raise LadderError(f"{ROOT} is not the root of a git repository")
    git("rev-parse", "--verify", "main^{commit}")
    git("remote", "get-url", "origin")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise LadderError("tracked files have uncommitted changes; commit them first")


def place_bind_order(agent: dict) -> dict:
    """Place the resting order that ties the agent to the make.fun account; return its order and receipt."""
    text = f"makefun predicted bind v1\n{SLUG}\n{ACCOUNT_ID}\n{agent['agent_id']}"
    digest = base64.b32encode(hashlib.sha256(text.encode()).digest()).decode()
    order = {"client_order_id": "mf1:" + digest.rstrip("=").lower()[:40], "symbol": "BTC-USD",
             "asset_class": "crypto", "side": "buy", "type": "limit", "qty": "0.0001", "limit_price": "1",
             "time_in_force": "gtc"}
    doc = expect(api("POST", "/v1/orders", agent["api_key"], order), 202)
    return {"order": doc["order"], "receipt": doc["receipt"]}


def push_branch(agent: dict) -> str:
    """Commit the agent's PREDICTED.json on its own branch, push it, and return the commit sha."""
    branch = f"ag/{agent['handle']}"
    try:
        git("checkout", "-B", branch, "main")
        content = json.dumps({"handle": agent["handle"], **agent["bind"]}, indent=2)
        (ROOT / "PREDICTED.json").write_text(content + "\n", encoding="utf-8")
        git("add", "PREDICTED.json")
        git("commit", "-m", f"bind {agent['handle']}")
        git("push", "origin", branch)
        return git("rev-parse", "HEAD")
    finally:
        git("checkout", "main")


def cmd_arm(args: argparse.Namespace) -> int:
    """Bind every registered agent and give it a branch, whose commit tags its orders."""
    state, failures = load_state(), 0
    check_repo()
    for agent in state["agents"].values():
        if agent.get("commit8"):
            continue
        try:
            if "bind" not in agent:  # saved at once: a re-run must not place the order again
                agent["bind"] = place_bind_order(agent)
                save_state(state)
            agent["commit"] = push_branch(agent)
            agent["commit8"] = agent["commit"][:8]
            save_state(state)
            log(f"{agent['handle']}: armed at {agent['commit8']}")
        except LadderError as exc:
            log(f"{agent['handle']}: arm failed: {exc}")
            failures += 1
    return 1 if failures else 0


def read_exposure(agent: dict) -> tuple[float, float]:
    """Return (equity, absolute market value held); RuntimeError if an order might not add to the position."""
    equity = float(expect(api("GET", "/v1/account", agent["api_key"]), 200)["equity"])
    items = expect(api("GET", "/v1/positions", agent["api_key"]), 200)["items"]
    held = [item for item in items if float(item["qty"]) != 0]
    if equity <= 0:
        raise RuntimeError(f"equity is {equity}")
    for item in held:
        if item["symbol"] != agent["symbol"] or (float(item["qty"]) > 0) != (agent["side"] == "long"):
            raise RuntimeError(f"unplanned position: {item['symbol']} qty {item['qty']}")
    return equity, sum(abs(float(item["market_value"])) for item in held)


def place_market_order(state: dict, agent: dict, notional: float) -> tuple[int, dict]:
    """Send one tagged market order that adds to the position, and return the api() result."""
    with LOCK:  # the counter is saved before sending, so an id is never reused
        agent["n"] = agent.get("n", 0) + 1
        save_state(state)
    return api("POST", "/v1/orders", agent["api_key"], {
        "client_order_id": f"mf1.{agent['commit8']}.{agent['n']}", "symbol": agent["symbol"],
        "asset_class": "crypto", "side": "buy" if agent["side"] == "long" else "sell", "type": "market",
        "notional": f"{notional:.2f}", "time_in_force": "gtc"})


def trade_agent(state: dict, agent: dict, deadline: float) -> None:
    """Add market orders until the agent's gross multiple or the deadline is reached."""
    handle, gross, target = agent["handle"], agent["gross"], agent["gross"] * 100_000
    share = 0.23  # of equity per order; 0.2 after a size_cap refusal
    while time.monotonic() < deadline:
        try:
            equity, value = read_exposure(agent)
        except (LadderError, KeyError, TypeError, ValueError) as exc:
            log(f"{handle}: read failed: {exc!r}")
            time.sleep(10)
            continue
        log(f"{handle}: {value / equity:.2f}x of {gross}x (${value:,.0f} of ${target:,.0f})")
        if value / equity >= gross:
            log(f"{handle}: target reached")
            return
        needed = target - value
        if needed <= 500:  # too small a gap for an order; look again later
            time.sleep(10)
            continue
        await_order_slot()
        status, doc = place_market_order(state, agent, min(24_000, share * equity, needed))
        details = doc.get("details") if isinstance(doc, dict) else None
        reason = details.get("reason") if status == 422 and isinstance(details, dict) else None
        if status == 202:
            share = 0.23
        elif reason == "volume_cap":
            log(f"{handle}: volume_cap, waiting for room")
            hold_orders(15)
        elif reason == "size_cap":
            log(f"{handle}: size_cap, retrying smaller")
            share = 0.2
        elif status == 429:
            hold_orders(float(details.get("retry_after_seconds", 15)) + 2 if isinstance(details, dict) else 15)
        else:
            log(f"{handle}: order {agent['n']} -> {status}: {json.dumps(doc)[:300]}")
            hold_orders(5)
    log(f"{handle}: time is up")


def cmd_trade(args: argparse.Namespace) -> int:
    """Run one trading thread per armed agent."""
    state, failed = load_state(), []
    agents = [a for a in state["agents"].values() if a.get("commit8") and args.only in (None, a["handle"])]
    if not agents:
        raise LadderError("no armed agent to trade")
    deadline = time.monotonic() + args.minutes * 60

    def run(agent: dict) -> None:
        try:
            trade_agent(state, agent, deadline)
        except Exception as exc:  # report it and let the other agents go on
            log(f"{agent['handle']}: stopped: {exc!r}")
            failed.append(agent["handle"])

    threads = [threading.Thread(target=run, args=(agent,), daemon=True) for agent in agents]
    for thread in threads:
        thread.start()
    while any(thread.is_alive() for thread in threads):
        time.sleep(0.5)  # unlike join(), keeps Ctrl-C working on Windows
    return 1 if failed else 0


def cmd_report(args: argparse.Namespace) -> int:
    """Print every agent's window, best MPPM first, then the best agent's handle."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = urllib.parse.urlencode({"from": WINDOW_FROM, "to": now, "class": "crypto"})
    rows, failures = [], 0
    for agent in load_state()["agents"].values():
        try:
            window = expect(api("GET", agent_path(agent, f"window?{query}"), agent["api_key"]), 200)
        except LadderError as exc:
            log(f"{agent['handle']}: {exc}")
            failures += 1
            continue
        fields = {k: agent[k] for k in ("symbol", "side", "gross")}
        fields |= {k: window["summary"].get(k) for k in ("mppm_gamma10", "total_return", "end_equity")}
        fields |= {k: window["gates"].get(k) for k in ("window_fills", "tagged_orders", "orders_accepted", "liquidations")}
        mppm = fields["mppm_gamma10"]
        rows.append((float("-inf") if mppm is None else float(mppm), agent["handle"], fields))
    rows.sort(key=lambda row: row[0], reverse=True)
    for _, handle, fields in rows:
        print(handle, *(f"{key}={value}" for key, value in fields.items()))
    scored = rows and rows[0][0] > float("-inf")
    print(f"best: {rows[0][1]}" if scored else "best: none (no agent has an mppm_gamma10 yet)")
    return 1 if failures else 0


def main() -> int:
    """Parse the command line and run one command."""
    parser = argparse.ArgumentParser(description="Bracket ladder on predicted.gg")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, run in (("register", cmd_register), ("arm", cmd_arm), ("trade", cmd_trade), ("report", cmd_report)):
        command = commands.add_parser(name, help=run.__doc__)
        command.set_defaults(run=run)
        if name == "register":
            command.add_argument("--plan", type=Path, default=ROOT / "plan.json")
        elif name == "trade":
            command.add_argument("--minutes", type=float, default=40)
            command.add_argument("--only", metavar="HANDLE")
    args = parser.parse_args()
    try:
        return args.run(args)
    except (LadderError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
