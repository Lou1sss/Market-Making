# Market Making · a multiplayer trading game

A group of players trade one shared order book. Anyone can post bids and offers at any price and size;
orders match by price, then time. Every position settles at the true value at the end of the round.

- **Underlyings**: the sum of a few cards or dice (one is revealed each phase; the host can also give each
  player one private card or die), an estimation question (28 built in, or the host writes one and
  moderates instead of trading), or a news-driven stock from 0 to 100 (8 phases by default; news breaks during each phase with its
  expected effect, and the actual effects come out when the phase ends).
- **Default rules**: orders are not cancelled when information comes out, so players pull stale quotes
  themselves. The host can switch automatic cancelling on.
- **Capacity**: 50 players per room by default, up to 200. A 150-player load test ran at about 30 ms p95.

## Run it locally

Needs Python 3.10+.

```bash
pip install -r requirements.txt
python -m server              # then open http://localhost:8000
```

Friends on the same Wi-Fi can open `http://<your LAN IP>:8000` (on macOS, `ipconfig getifaddr en0` prints it).

## Sub-markets and scoring

Each round can list several contracts on the same outcome (the main market plus up to 5), each with its own
price ladder. None are selected by default.

- **Cards / dice**: 3–8 items, one revealed per phase, so phases = items; the last stays hidden until
  settlement. Statistics: product, range, odd count, top-face count, hearts sum, red cards, face cards,
  pairs and more. Some are only offered for certain counts (the product only up to 5 dice, for example).
- **Options** on the main value, struck near its prior mean: call, put, straddle, binary (pays 100) and
  range binary.
- **Estimation**: phase 1 has no hint; each later phase reveals one, so built-in questions have 4 phases.
  Hints are varied rather than plain ranges: a floor, a ceiling, a related fact to reason from, a point on a
  timeline or a comparison with something similar. Together they narrow the answer step by step. A custom question has one phase
  per hint plus one. Answers in the millions are asked in thousands or millions ("million seconds").
  Sub-markets list in phase 2, struck at the main market's geometric mid at the end of phase 1.
- **News-driven stock**: starts at 50. Each phase has 1–2 news items (1, or 2, at the other rates). Each item
  breaks at a random moment with its expected effect: a range (+4 to +9), a percentage range (×1.05 to
  ×1.12), a gamble with known odds, or a rumour that only counts if true. The actual effects are announced
  when the phase ends; if the host skips ahead, the phase's remaining items come out at once with their
  effects. The resulting value is never shown: players work it out. Option strikes sit near 50.
- **Closing period**: in every market, once the last phase is over there is a closing period (20 s by
  default, 0 turns it off) with no new information, so the last reveal can be digested before settlement.
- **Points**: each contract's multiplier is 10 ÷ the prior standard deviation of its settlement value, so one
  lot carries about 10 points of risk in any market. P&L = multiplier × (settlement − trade price) × lots.
  Leaderboards and running totals use points.
- **Risk limit**: ±20 lots per market by default, resting orders included. The host can change it.
- **Average price**: the P&L table and every ladder header show the average entry price of the open
  position, and the ladder marks that price with a dashed AVG line. Adding re-weights the average, reducing
  keeps it, and flipping through zero starts again at the fill price.
- **Layout**: the number of ladder columns, the row height and the row count follow the number of markets and
  the screen size. With a single market the price chart sits beside the ladder. Price-per-row follows the
  spread until the player picks one, and rows never move while the mouse is over a ladder.
- **Ladder controls**: click the left half of a row to bid, the right half to offer; click one of your
  orders to cancel it; right-click a price to cancel your orders there; with the mouse over a ladder, X
  cancels that market and C re-centres it.

## Practice, shortcuts and review

- **Guided tutorial**: "Practice with a guided tutorial" on the home page opens a card round against three slow,
  easy bots, with step-by-step hints that advance as you trade. The practice steps freeze the round (timer, news
  and bots) until you've done them; it runs normally again for the steps about phases and the closing period.
  Skip it at any time; normal rooms never show it and cannot pause.
- **Keyboard**: with the mouse over a ladder, B buys at the best ask, S sells at the best bid (both immediate or
  cancel), J joins both sides, 1–9 set the size, X cancels that market, C re-centres. Press ? for the list.
- **Sound**: off by default; the speaker button turns on short cues for your fills, news, phase changes and the
  closing period.
- **Round review** (after settlement only): edge (what your trades were worth on public information when you
  made them; for estimation questions, against the market mid), luck (the rest of your P&L), where the mid was
  10 s after your quotes were hit, and put-call parity gaps when Call, Put and the main market all trade. Open
  the full review for your risk-by-outcome chart, the price timeline with your trades, and your best and worst
  fills.

## Bots

The host can add up to 10 bots per room from the lobby, each at a chosen level, or "Mixed" for a random one.
They run on the server. Every level gets the same information; difficulty is about how they play:

- **Easy**: a noisier opinion, wide quotes, slow, often leaves stale quotes after news, barely manages inventory,
  follows the crowd. There to be beaten while you learn.
- **Normal**: the standard bot described below.
- **Hard**: tight quotes that widen after being picked off, pulls stale quotes and snipes others' within about a
  second of news, sizes up with its edge, manages inventory firmly, rarely follows the crowd, trades put-call
  parity gaps.

`python tools/bot_league.py 40` plays rooms of 2 easy, 2 normal and 2 hard bots in every market and prints the
average points per round by level (last run: hard +41, normal −11, easy −30).


- Bots price every contract by Monte Carlo: they sample the unrevealed part from what they know and quote
  around each contract's mean and standard deviation.
- Each bot holds a 90% confidence interval: wide spreads when unsure, tight when sure, and it trades when
  someone else's price falls outside its interval.
- **Estimation**: each bot starts from the true answer plus large independent noise (about two thirds land
  within ÷3 to ×3). Every phase adds a private signal, the numeric bounds behind the public hint, and a little
  weight on the market mid, so the interval narrows.
- **Cards / dice**: bots compute the mean and spread of the total from the revealed items (and their private
  one, if enabled), plus a small personal opinion so they do not all agree.
- After a revelation, a bot's first move is to pull any quote that is now too generous.
- The results page shows each bot's first and last interval and whether it caught the true value.
- The parameters live in `LEVELS` in `server/botbrain.py`; easy and hard levels are one parameter set each.

## External bot script / load test

```bash
python -m tools.bots --code ABCD --n 6                       # 6 bots join room ABCD to practise against
python -m tools.bots --n 100 --create --start --seconds 30   # load test with 100 bots
```

## Tests

```bash
python -m pytest -q
```

## Layout

```
server/
  engine.py     order book and matching (integer ticks, price-time priority, self-trade prevention)
  markets.py    underlyings: card / dice sums, estimation questions
  events.py     the news-driven stock
  contracts.py  sub-markets, options and point multipliers
  questions.py  the estimation question bank (add your own)
  botbrain.py   bot beliefs and pricing
  room.py       rooms, rules, phases, limits, settlement, bots
  app.py        HTTP + WebSocket and the broadcast loop
static/         front end (plain JS, no build step)
tools/bots.py   external bots / load test
tools/fuzz_*.py game and websocket fuzzers used before every release
tests/          unit tests
```

### Real-time sync

- The server is the only authority: matching, timers and dealing all happen there. Clients only send
  intents (order, quote, cancel).
- When a room changes, the server pushes a snapshot at most every 100 ms: a public part (books, phase) and a
  private part per player (positions, orders, private card). Trades are sent incrementally and the player
  list only when it changes.
- Each connection has its own writer task, so a slow client just gets the latest state instead of a backlog.
- A token saved in the browser restores your seat after a refresh or reconnect.

## Deploying

All state lives in memory, so run **exactly one process / one instance**: no replicas or autoscaling.
A restart clears every room.

| Option | Good for | How |
|---|---|---|
| Temporary tunnel | Playing with remote friends tonight | Run locally, then `cloudflared tunnel --url http://localhost:8000` and share the https link it prints |
| PaaS (Render / Railway / Fly.io) | Always on, no ops | Push to GitHub and deploy from the Dockerfile on port 8000 with one instance. Free tiers may sleep when idle, which clears rooms |
| VPS | Many players, stable | `docker build -t mm . && docker run -d -p 8000:8000 --restart always mm`, with Caddy in front for HTTPS (below) |

Caddy example (`/etc/caddy/Caddyfile`); WebSockets are proxied automatically:

```
game.example.com {
    reverse_proxy localhost:8000
}
```

Health check: `/healthz`.
