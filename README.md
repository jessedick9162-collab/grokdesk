<p align="center">
  <img src="assets/banner.png" alt="GROK DESK" width="100%">
</p>

<h1 align="center">GROK DESK</h1>

<p align="center">
  An autonomous <b>pump.fun</b> trading desk built out of small agents.<br>
  Six desks, one head of desk, and a firing loop that rewrites whoever underperforms.<br>
  <i>Offline simulation of a pump.fun desk, plus a separate SOL/USDC module with<br>
  real-quote paper trading and disabled-by-default, wallet-approved live swaps.</i>
</p>

---

Most "grok trading desk" projects are a screenshot of a prompt. This one is an
actual desk: nineteen agents split across six desks, one head of desk called
**GROK CORE** that reads every desk once an hour and decides who gets more
budget and who gets fired, and an audit loop that keeps rewriting the scoring
matrix from realised P&L. Run it and it prints a funnel, a P&L, and a firing log.

## The org chart

```
                              ┌─────────────┐
                              │  GROK CORE  │  head of desk (agent 19)
                              │  never trades · hires & fires hourly
                              └──────┬──────┘
        ┌───────────┬───────────┬───┴───────┬───────────┬───────────┐
     RADAR      RESEARCH    EXECUTION      RISK        AUDIT      TREASURY
   scout        memory       exec        risk        hedge        vault
   feed         memory-2     sniper                  audit-2
   signal                    router
                             agent 01..07
```

| Desk | Agents | Job |
| --- | --- | --- |
| **RADAR** | scout, feed, signal | watch trends, fresh mints and whale wallets. read everything, buy nothing, ship a signal |
| **RESEARCH** | memory, memory-2 | score every signal on narrative, deployer history, wallet clusters and liquidity. pass all four or die here |
| **EXECUTION** | exec, sniper, router + agents 01..07 | greenlight, take the early curve, ladder out in tranches. only sees what cleared the filter |
| **RISK** | risk | caps position size, blocks the fourth open trade, freezes on drawdown. outranks the head |
| **AUDIT** | hedge, audit-2 | grade every closed trade, rewrite the research scoring matrix, rewrite fired agents |
| **TREASURY** | vault | bank profit, pay gas, sweep to cold storage, freeze if the wallet drops too far |

## How firing works

Once an hour **GROK CORE** reads the whole roster and fires the weakest seat.
Fired is literal: the **AUDIT** desk rewrites that agent from its own last window
of numbers, and the replacement config gets a clean slate to prove itself on.
The scoring matrix that **RESEARCH** runs on is not static either. Every loser
that fits a pattern nudges it stricter, so by the end of a run research is not
scoring the way it did on hour one. Nobody edited a prompt by hand.

## Quickstart

No dependencies. Python 3.10+.

```bash
python -m grokdesk                 # 72h paper run, live hourly HUD
python -m grokdesk --quiet         # just the final scoreboard
python -m grokdesk --hours 72 --tph 40 --start 5 --seed 42
python -m grokdesk --delay 0.05    # slow it down for a live feel
```

Flags: `--hours` sim length, `--tph` ticks per hour, `--start` wallet in SOL,
`--seed` rng seed (0 = random), `--delay` seconds between ticks, `--quiet`.

## Web dashboard

```bash
python -m grokdesk.web             # http://127.0.0.1:8000
python -m grokdesk.web --host 0.0.0.0 --port 9000
```

Standard library only. Open the page, set the run parameters and hit **RUN**:
the scoreboard, net-SOL chart, roster, firing log and hourly feed update live.
It binds to localhost by default and has no auth, so only expose it with
`--host` on a network you trust.

## What a run looks like

```
72 HOUR SCOREBOARD  (straight off the vault)
============================================================
  signals scanned :    28781
  cleared research:     5772
  entries taken   :      432
  wins / losses   : 177 / 159   (loss cost 17.44 SOL)
  graduations     :      177
  net             : 5.0 SOL -> 115.28 SOL
  matrix revisions: 8

  firings (4):
    - AGENT 01: redundant entries the early curve already had
    - AGENT 02: redundant entries the early curve already had
    - MEMORY:   underperforming on realised pnl
    - MEMORY-2: scoring deployer history too loosely, same funder cluster
```

Numbers move with the seed. Losing runs happen, that is the point of the risk
and treasury desks.

## Three modes, kept apart

| Mode | Command | Market | Signs / sends? |
| --- | --- | --- | --- |
| **Offline simulation** | `python -m grokdesk`, `python -m grokdesk.web` | synthetic pump.fun coins, seeded RNG | never |
| **Real-quote paper** | `python -m grokdesk.spot paper ...` | real Jupiter SOL/USDC quotes | never: fills are **hypothetical** |
| **Live** | `python -m grokdesk.spot live ...` | real Jupiter swaps | only after you sign each transaction in your own wallet; **disabled by default** |

The simulation's P&L is not evidence of anything in a real market. The spot
module has **no strategy**: it executes the trades you ask for, inside limits.

RESEARCH scores narratives with an offline heuristic by default. Set
`XAI_API_KEY` (or `OPENAI_API_KEY`) and wire `grokdesk/llm.py:_remote_score`
to use a real model; that does not connect the desk to any market.

## SOL/USDC spot (grokdesk.spot)

Built on the [Jupiter Swap API V2](https://developers.jup.ag/docs/swap/order-and-execute)
(`https://api.jup.ag/swap/v2`): `GET /order` for quotes and unsigned
transactions, `POST /execute` for managed landing. Standard library only.
Quotes work on Jupiter's keyless tier; set `JUPITER_API_KEY` for higher limits.

```bash
python -m grokdesk.spot quote buy 5          # real quote: spend 5 USDC on SOL
python -m grokdesk.spot paper status         # balances, mark value, P&L (hypothetical)
python -m grokdesk.spot paper buy 5          # hypothetical fill at the real quote
python -m grokdesk.spot paper sell 0.03      # sell SOL from the paper position
python -m grokdesk.spot kill on --reason "manual stop"   # block all new orders
python -m grokdesk.spot kill off
python -m grokdesk.spot readiness            # what works, what is blocked, what is unverified
```

State, the audit log and unsigned transactions go in `GROKDESK_DATA_DIR`
(default `.grokdesk/`, gitignored, files created owner-only). State writes are
atomic and fsync'd; an unreadable or inconsistent state file stops trading
instead of starting fresh. Delete `paper_state.json` to reset paper.

### Default limits

| Limit | Default | Env override (integer micro-USDC / bps) |
| --- | --- | --- |
| Paper starting balance | 100 USDC | `GROKDESK_PAPER_START_MICRO_USDC` |
| Max trade notional | 5 USDC | `GROKDESK_MAX_TRADE_MICRO_USDC` |
| Max open exposure | 10 USDC | `GROKDESK_MAX_OPEN_MICRO_USDC` |
| Daily loss stop (UTC day) | 2 USDC | `GROKDESK_DAILY_LOSS_MICRO_USDC` |
| Max slippage | 50 bps | `GROKDESK_MAX_SLIPPAGE_BPS` |
| Max quote age | 15 s | (code) |

Definitions, used identically in paper and live (`grokdesk/spot/risk.py`):

- **Mark value**: `outAmount` of a fresh SOL→USDC quote for the whole tracked
  position, so price impact and Jupiter fees are included. No fresh mark, no trade.
- **Open exposure**: mark value. A buy is rejected if mark value + notional > max.
- **Trade notional**: buy = USDC spent; sell = expected USDC received.
- **Equity**: USDC + mark value. **Daily loss** = max(0, equity at the first
  check of the UTC day − equity now), so it includes realised and unrealised
  P&L and every fee. A buy is rejected if daily loss + its worst case
  (notional × (fee bps + slippage bps) + estimated network fee) would exceed
  the stop. Reduce-only sells remain allowed after the stop.
- Slippage is always sent explicitly; a quote that comes back with more
  slippage than the limit is rejected, never accepted or widened. Rejected
  routes (`errorCode`), mismatched mints/amounts, missing fields, stale and
  re-used quotes are all rejected.
- **Kill switch** blocks every new order in every mode. It does **not**
  liquidate, cancel or move anything; positions stay as they are. An
  unreadable kill-switch file counts as engaged.

Paper fills assume the quoted `outAmount`; each fill also records the
worst-case `otherAmountThreshold`, Jupiter fee bps and an estimated network fee
(10,000 lamports, a fixed estimate). Real swaps can fill worse or fail.

### Live execution (real funds, disabled by default)

Live needs **all** of: `GROKDESK_LIVE_TRADING=enabled` (exact value),
`GROKDESK_WALLET_PUBKEY` (public key of a **dedicated** wallet holding only gas
SOL and trading USDC), `SOLANA_RPC_URL`, a clean reconciliation in the last
5 minutes, no unresolved submission, the kill switch off, and the
`--i-understand-real-funds` flag on every command. Paper results never promote
anything to live. grokdesk never asks for, reads or stores a private key, and
there are no HTTP endpoints for live control; it is a local CLI only.

```bash
python -m grokdesk.spot live reconcile                       # first run sets the baseline
python -m grokdesk.spot live buy 5 --i-understand-real-funds # prepare: quote + unsigned tx + approval
#   -> prints approval id, confirmation code, amounts, and the unsigned tx file.
#   Sign that base64 v0 transaction in YOUR wallet (partial signing is fine:
#   JupiterZ RFQ adds the market maker's signature at /execute). Save the
#   signed base64 transaction to a file, then within 45 seconds:
python -m grokdesk.spot live submit <approval-id> --signed-tx-file signed.b64 \
    --confirm <code> --i-understand-real-funds
python -m grokdesk.spot live reconcile                       # required after every submission
python -m grokdesk.spot live status
```

Safety properties (each covered by mocked tests in `tests/test_spot_live.py`):

- The approval binds the sha256 of the exact message bytes plus side, pair,
  amounts, minimum out, fee, slippage, requestId and expiry; the confirmation
  code is derived from that binding.
- Submit rejects a signed transaction whose message differs by a single byte, a
  missing or invalid ed25519 signature from the configured wallet, a wrong
  code, an expired approval, a re-used approval, requestId or message.
- One approval at a time. The approval is written as `submitting` **before**
  calling `/execute`, so a crash or timeout leaves a record that blocks trading
  rather than allowing a blind retry.
- Timeouts, 5xx, malformed responses and `/execute` codes -1000/-1001/-2000/-2001
  are **ambiguous**: trading stays blocked until `live reconcile` finds the
  signature on chain or the block height passes `lastValidBlockHeight`.
- Reconciliation compares on-chain USDC (exact) and SOL (±0.01 SOL for fees)
  with the expected ledger. Any mismatch or a landed-but-unverified swap blocks
  trading until a human investigates and runs `live reconcile --accept-onchain`.
- The audit log (`audit.jsonl`) is append-only, fsync'd, and redacts anything
  that looks like a key, secret, RPC URL or signed transaction.

### Not done / not verified

- **No real swap has been executed through this code.** Live is tested only
  against mocked Jupiter and RPC responses.
- **Signing handoff**: grokdesk provides no wallet integration. You need a
  wallet or hardware signer that can sign a raw serialized v0 transaction
  without exposing your key to this app. Until such a flow has been verified
  with a tiny amount, treat live as blocked.
- Network/priority fee is a fixed estimate, not read from the transaction.
  Jupiter `/order` may route gasless; that is accepted only if your wallet is
  still a required signer.
- Daily-loss baseline does not distinguish deposits/withdrawals from P&L;
  `--accept-onchain` after a transfer will be counted as gain or loss.
- Not yet: persistent multi-process locking, alerting, a strategy, a web UI for
  spot, or an independent security review. Not production ready; no claim of
  profitability or of avoiding losses.

## The live dashboard

[`assets/terminal.html`](assets/terminal.html) is the desk as a single-file
terminal: the agent mesh, the mint stream, the P&L, the vault and the alert
feed. Open it in a browser.

## Tests

```bash
python -m unittest discover -s tests -t .
```

No network or secrets needed; Jupiter and Solana RPC are mocked. CI runs the
suite on Python 3.10–3.13 (`.github/workflows/tests.yml`).

## Layout

```
grokdesk/
  bus.py            async pub/sub the desks talk over
  llm.py            grok / openai-compatible wrapper (offline fallback)
  scoring.py        the mutable scoring matrix AUDIT rewrites
  ledger.py         wallet + cold vault + P&L
  head.py           GROK CORE, the head of desk
  runtime.py        wires the desks and runs the sim
  market/           bonding curve, synthetic pump.fun feed, simulated broker
  desks/            radar, research, execution, risk, audit, treasury
  spot/             SOL/USDC via Jupiter: quotes, risk, paper, gated live, audit
config/desk.yaml    the org chart as data
assets/             logo, banner, terminal.html
```

## Disclaimer

The desk is a simulation. `grokdesk.spot` can submit real swaps only when you
enable it, configure it and sign each transaction yourself; it never signs
anything on its own. Not financial advice, not production ready, and you own
every outcome, including losses.

## License

MIT
