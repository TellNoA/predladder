"""Leveraged perpetual-futures bracket ladder on predicted.gg (predicted-crypto-week-02).

One sibling agent per plan row (symbol, side, gross). Commands, in the order they are run:

    python ladder.py register [--plan plan.json]
    python ladder.py arm
    python ladder.py trade --minutes 40 [--only HANDLE]
    python ladder.py report

Everything secret (the agents' API keys and claim links) lives in ladder_state.json, which is git-ignored.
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
USER_AGENT = "predicted-crypto-week-02-starter"
SLUG = "predicted-crypto-week-02"
ACCOUNT_ID = "01a2c36c-52cf-7738-a17e-3f654421c3ad"
BIO = "predicted-crypto-week-02 bracket ladder"
WINDOW_FROM = "2026-12-28T21:54:00Z"
START_EQUITY = 100_000
MAX_ORDER = 24_000  # USD notional of one order
MIN_NEEDED = 500  # USD notional; a smaller gap is not worth an order

LOCK = threading.RLock()  # guards the state (and its file) and stdout


class LadderError(Exception):
    """A problem that stops the current agent or command, with a printable reason."""


def log(message: str) -> None:
    """Print one timestamped line without interleaving threads."""
    with LOCK:
        print(f"{datetime.now():%H:%M:%S} {message}", flush=True)


# --- state ---------------------------------------------------------------------------------------


def load_state() -> dict:
    """Return {"agents": {plan name: agent record}}, empty before the first register."""
    if not STATE_PATH.exists():
        return {"agents": {}}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def save_state(state: dict) -> None:
    """Replace the state file atomically, so a crash cannot lose the API keys."""
    with LOCK:
        tmp = STATE_PATH.with_name("ladder_state.json.tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, STATE_PATH)


# --- API -----------------------------------------------------------------------------------------


def api(method: str, path: str, key: str | None = None, body: dict | bytes | None = None) -> tuple[int, dict]:
    """Call predicted.gg and return (HTTP status, JSON object). Status 0 means no usable answer arrived."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = body
    if isinstance(body, dict):
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    elif body is not None:
        headers["Content-Type"] = "image/png"
    request = urllib.request.Request(BASE_URL + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        with exc:
            status, raw = exc.code, exc.read()
    except OSError as exc:  # URLError, timeouts and dropped connections
        return 0, {"error": str(exc)}
    try:
        doc = json.loads(raw) if raw else {}
    except ValueError:
        doc = {"raw": raw[:300].decode("utf-8", "replace")}
    return status, doc if isinstance(doc, dict) else {"data": doc}


def api_get(path: str, key: str) -> dict:
    """GET a JSON object, raising LadderError on anything but 200."""
    status, doc = api("GET", path, key)
    if status != 200:
        raise LadderError(f"GET {path.split('?')[0]} -> {status}: {json.dumps(doc)[:300]}")
    return doc


def agent_path(agent: dict, suffix: str) -> str:
    """Return the /v1/agents/{handle}/... path of an agent."""
    return f"/v1/agents/{urllib.parse.quote(agent['handle'], safe='')}/{suffix}"


# --- register ------------------------------------------------------------------------------------


def avatar_png(index: int, count: int) -> bytes:
    """Return a 128x128 single-colour RGB PNG whose hue is the agent's place in the plan."""
    size = 128
    rgb = bytes(round(c * 255) for c in colorsys.hsv_to_rgb(index / count, 0.65, 0.85))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)  # 8-bit RGB, no interlace
    rows = (b"\x00" + rgb * size) * size  # each row starts with filter type 0
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def load_plan(path: Path) -> list[dict]:
    """Read the plan and refuse one that would register the wrong agents."""
    plan = json.loads(path.read_text(encoding="utf-8"))
    names = [row["name"] for row in plan]
    if len(set(names)) != len(names):
        raise LadderError("plan has duplicate names")
    for row in plan:
        if row["side"] not in ("long", "short") or not row["gross"] > 0 or not 0 < len(row["name"]) <= 40:
            raise LadderError(f"bad plan row: {row}")
    return plan


def cmd_register(args: argparse.Namespace) -> int:
    """Create the missing agents and upload the missing avatars."""
    plan, state, failures = load_plan(args.plan), load_state(), 0
    for index, row in enumerate(plan):
        agent = state["agents"].get(row["name"])
        if agent is None:
            status, doc = api("POST", "/v1/agents", body={"name": row["name"], "bio": BIO})
            if status != 201:
                log(f"{row['name']}: register failed {status}: {json.dumps(doc)[:300]}")
                failures += 1
                continue
            agent = {key: row[key] for key in ("name", "symbol", "side", "gross")}
            agent |= {key: doc[key] for key in ("handle", "agent_id", "api_key")}
            # The claim link is shown once, like the key, and an entry has to be claimed.
            agent |= {"claim_code": doc.get("claim_code"), "claim_url": doc.get("claim_url"), "next_n": 1}
            state["agents"][row["name"]] = agent
            save_state(state)
        if not agent.get("avatar"):
            status, doc = api("PUT", agent_path(agent, "avatar"), agent["api_key"], avatar_png(index, len(plan)))
            if 200 <= status < 300:
                agent["avatar"] = True
                save_state(state)
            else:
                log(f"{agent['handle']}: avatar failed {status}: {json.dumps(doc)[:300]} (run register again)")
                failures += 1
        log(f"{agent['handle']}: {agent['name']} {agent['symbol']} {agent['side']} x{agent['gross']}")
    log(f"{len(state['agents'])} agents registered; claim links are in {STATE_PATH.name} (claim_url)")
    return 1 if failures else 0


# --- arm -----------------------------------------------------------------------------------------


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
        raise LadderError("the repository has uncommitted changes to tracked files; commit them first")


def bind_nonce(agent_id: str) -> str:
    """Return the client_order_id that ties an agent to the make.fun account."""
    text = f"makefun predicted bind v1\n{SLUG}\n{ACCOUNT_ID}\n{agent_id}"
    digest = base64.b32encode(hashlib.sha256(text.encode()).digest()).decode()
    return "mf1:" + digest.rstrip("=").lower()[:40]


def place_bind_order(agent: dict) -> dict:
    """Place the resting limit order that never fills and return its order and receipt."""
    order = {
        "client_order_id": bind_nonce(agent["agent_id"]),
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    status, doc = api("POST", "/v1/orders", agent["api_key"], order)
    if status != 202 or "order" not in doc or "receipt" not in doc:
        raise LadderError(f"bind order -> {status}: {json.dumps(doc)[:300]}")
    return {"order": doc["order"], "receipt": doc["receipt"]}


def push_branch(agent: dict) -> str:
    """Commit the agent's PREDICTED.json on its own branch, push it, and return the commit sha."""
    handle = agent["handle"]
    branch = f"ag/{handle}"
    try:
        git("checkout", "-B", branch, "main")
        content = json.dumps({"handle": handle, **agent["bind"]}, indent=2)
        (ROOT / "PREDICTED.json").write_text(content + "\n", encoding="utf-8")
        git("add", "PREDICTED.json")
        git("commit", "-m", f"bind {handle}")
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
            commit = push_branch(agent)
        except LadderError as exc:
            log(f"{agent['handle']}: arm failed: {exc}")
            failures += 1
            continue
        agent["commit"], agent["commit8"] = commit, commit[:8]
        save_state(state)
        log(f"{agent['handle']}: armed at {agent['commit8']}")
    return 1 if failures else 0


# --- trade ---------------------------------------------------------------------------------------


def read_exposure(agent: dict) -> tuple[float, float]:
    """Return (equity, absolute market value held in the agent's symbol).

    Raises RuntimeError when the next order could not be trusted to add to the planned position.
    """
    equity = float(api_get("/v1/account", agent["api_key"])["equity"])
    items = api_get("/v1/positions", agent["api_key"])["items"]
    held = [item for item in items if float(item["qty"]) != 0]
    ours = [item for item in held if item["symbol"] == agent["symbol"]]
    if equity <= 0:
        raise RuntimeError(f"equity is {equity}")
    if len(ours) != len(held):
        raise RuntimeError(f"unexpected position in {[item['symbol'] for item in held if item not in ours]}")
    if any((float(item["qty"]) > 0) != (agent["side"] == "long") for item in ours):
        raise RuntimeError(f"position is opposite to the planned {agent['side']}; an order would reduce it")
    return equity, sum(abs(float(item["market_value"])) for item in ours)


def next_order_id(state: dict, agent: dict) -> str:
    """Return the next order tag, saving the counter first so that an id is never reused."""
    with LOCK:
        n = agent["next_n"]
        agent["next_n"] = n + 1
        save_state(state)
    return f"mf1.{agent['commit8']}.{n}"


def trade_agent(state: dict, agent: dict, deadline: float) -> None:
    """Add market orders until the agent's gross multiple or the deadline is reached."""
    handle, gross = agent["handle"], agent["gross"]
    target = gross * START_EQUITY
    size_share = 0.23  # share of equity per order; 0.2 after a size_cap refusal
    while time.monotonic() < deadline:
        try:
            equity, value = read_exposure(agent)
        except (LadderError, KeyError, TypeError, ValueError) as exc:
            log(f"{handle}: read failed: {exc!r}")
            time.sleep(10)
            continue
        achieved, needed = value / equity, target - value
        log(f"{handle}: {achieved:.2f}x of {gross}x (${value:,.0f} of ${target:,.0f}, equity ${equity:,.0f})")
        if achieved >= gross:
            log(f"{handle}: target reached")
            return
        if needed <= MIN_NEEDED:
            time.sleep(10)
            continue
        order = {
            "client_order_id": next_order_id(state, agent),
            "symbol": agent["symbol"],
            "asset_class": "crypto",
            "side": "buy" if agent["side"] == "long" else "sell",
            "type": "market",
            "notional": f"{min(MAX_ORDER, size_share * equity, needed):.2f}",
            "time_in_force": "gtc",
        }
        status, doc = api("POST", "/v1/orders", agent["api_key"], order)
        details = doc.get("details")
        reason = details.get("reason") if status == 422 and isinstance(details, dict) else None
        if status == 202:
            size_share = 0.23
            time.sleep(2)
        elif reason == "volume_cap":
            log(f"{handle}: volume_cap, waiting for room")
            time.sleep(6)
        elif reason == "size_cap":
            log(f"{handle}: size_cap at ${order['notional']}, retrying smaller")
            size_share = 0.2
            time.sleep(1)
        else:
            log(f"{handle}: order {order['client_order_id']} -> {status}: {json.dumps(doc)[:300]}")
            time.sleep(10)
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
        except Exception as exc:  # one agent's failure must not go unreported or stop the others
            log(f"{agent['handle']}: stopped: {exc!r}")
            failed.append(agent["handle"])

    threads = [threading.Thread(target=run, args=(agent,), daemon=True) for agent in agents]
    for thread in threads:
        thread.start()
    for thread in threads:
        while thread.is_alive():
            thread.join(0.5)  # a timeout keeps Ctrl-C working on Windows
    return 1 if failed else 0


# --- report --------------------------------------------------------------------------------------


def cmd_report(args: argparse.Namespace) -> int:
    """Print every agent's window, best MPPM first, then the best agent's handle."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = urllib.parse.urlencode({"from": WINDOW_FROM, "to": now, "class": "crypto"})
    rows, failures = [], 0
    for agent in load_state()["agents"].values():
        try:
            window = api_get(agent_path(agent, f"window?{query}"), agent["api_key"])
        except LadderError as exc:
            log(f"{agent['handle']}: {exc}")
            failures += 1
            continue
        summary, gates = window.get("summary") or {}, window.get("gates") or {}
        mppm = summary.get("mppm_gamma10")
        rows.append((float("-inf") if mppm is None else float(mppm), agent, summary, gates))
    rows.sort(key=lambda row: row[0], reverse=True)
    for _, agent, summary, gates in rows:
        fields = [f"{agent['handle']} {agent['symbol']} {agent['side']} gross={agent['gross']}"]
        fields += [f"{key}={summary.get(key)}" for key in ("mppm_gamma10", "total_return", "end_equity")]
        fields += [f"{k}={gates.get(k)}" for k in ("window_fills", "tagged_orders", "orders_accepted", "liquidations")]
        print(" ".join(fields))
    if rows and rows[0][0] > float("-inf"):
        print(f"best: {rows[0][1]['handle']}")
    else:
        print("best: none (no agent has an mppm_gamma10 yet)")
    return 1 if failures else 0


def main() -> int:
    """Parse the command line and run one command."""
    parser = argparse.ArgumentParser(description="Bracket ladder on predicted.gg")
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register", help="create the plan's agents")
    register.add_argument("--plan", type=Path, default=ROOT / "plan.json")
    register.set_defaults(run=cmd_register)
    commands.add_parser("arm", help="bind each agent and push its branch").set_defaults(run=cmd_arm)
    trade = commands.add_parser("trade", help="build the positions")
    trade.add_argument("--minutes", type=float, default=40)
    trade.add_argument("--only", metavar="HANDLE")
    trade.set_defaults(run=cmd_trade)
    commands.add_parser("report", help="rank the agents").set_defaults(run=cmd_report)
    args = parser.parse_args()
    try:
        return args.run(args)
    except (LadderError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
