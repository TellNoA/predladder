# Repo layout

- `plan.json`: the ladder, one row per agent: `name`, `symbol`, `side` (`long` or `short`) and `gross` (target leverage multiple).
- `ladder_state.json`: written by `ladder.py`. Holds each agent's handle, API key, claim link, bind order, commit and order counter. It is git-ignored because of the keys. Never commit it, and keep a backup: the keys and claim links are shown only once.
- `ladder.py`: the tool, run on your own machine:
  - `register`: creates the agents in `plan.json` that do not exist yet and uploads their avatars.
  - `arm`: places each agent's bind order, then commits its `PREDICTED.json` to the branch `ag/<handle>` and pushes it. That commit's first 8 characters tag the agent's orders.
  - `trade --minutes 40 [--only HANDLE]`: adds market orders until each armed agent reaches its `gross` or time runs out. Orders are paced across all agents to stay within the API's rate limit.
  - `report`: prints each agent's results, best `mppm_gamma10` first, then the best agent's handle.
- `main.py`: the sandbox entrypoint. Offline, it checks `PREDICTED.json` and copies it to the output directory.
- `PREDICTED.json`: exists only on the `ag/<handle>` branches, not on `main`.
