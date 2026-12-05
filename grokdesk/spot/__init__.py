"""SOL/USDC spot trading through the Jupiter Swap API V2.

Three modes, kept strictly apart:

* offline simulation -- ``python -m grokdesk`` / ``grokdesk.web``. Synthetic
  pump.fun market, no network. Nothing in this package is used by it.
* real-quote paper -- ``python -m grokdesk.spot paper ...``. Requests real
  Jupiter quotes without a wallet, records HYPOTHETICAL fills. Never builds,
  signs or submits a transaction.
* live -- ``python -m grokdesk.spot live ...``. Disabled by default. Needs
  explicit configuration, an external wallet signature for every transaction,
  and a typed confirmation code bound to the exact transaction. The app never
  stores or asks for a private key.

Not financial advice. Not production ready. See README "SOL/USDC spot".
"""
