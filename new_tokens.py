#!/usr/bin/env python3
"""Ethereum (Base, Arbitrum and BSC are in chains.py): send a token's Etherscan link once, when it is 10 days old and still
has real holders (checked again at 14, 21 and 30 days if not). Each ticker is sent only once: of several
copies, the one with the most holders. Teams usually add social links to Etherscan well after launch.
Does NOT know whether Etherscan shows social links; the user opens the link to check.

  new_tokens.py               catch up to the newest block, send what is due, exit
  new_tokens.py --rescan 4    first re-read past days to refill the wallet lists (free node keeps about 4)
"""
import argparse, concurrent.futures as cf, gzip, http.client, json, os, pathlib, time, unicodedata, urllib.error, urllib.request

import chains

RPC = "https://ethereum-rpc.publicnode.com"
STATE = pathlib.Path(__file__).parent / "state" / "new_tokens_state.json"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO = "0x" + "0" * 40
DAY = 7200                          # blocks
MIN_HOLDERS, MIN_SENDERS = 50, 25   # to get on the watch list; senders filters airdrop spam
KEEP_BLOCKS = 7 * DAY               # a token has this long to get on the watch list
MILESTONES = (10, 14, 21, 30)        # days old
ALERT_HOLDERS = 100                 # still holding at a milestone
MAX_SEEN = 5000                     # wallets remembered per token
SKIP = ("uniswap v2", "uni-v2", "lp token", " lp", "sushiswap")

def rpc(method, params, tries=4):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(RPC, body, {"Content-Type": "application/json",
                                 "User-Agent": "token-tracker", "Accept-Encoding": "gzip"})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            d = json.loads(raw)
            if d.get("result") is not None:
                return d["result"]
            err = d.get("error")
            if err and "revert" in str(err).lower():
                return None
        except Exception as e:
            err = e
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"{method}: {err}")

def call(addr, selector):
    try:
        return rpc("eth_call", [{"to": addr, "data": selector}, "latest"], 2)
    except RuntimeError:
        return None

def text(h):
    b = bytes.fromhex((h or "0x")[2:])
    if len(b) >= 64:
        n = int.from_bytes(b[32:64], "big")
        b = b[64:64 + n]
    return "".join(c for c in b.decode("utf-8", "ignore") if c.isprintable()).strip()[:60]

def transfers(receipts):
    """ERC-20 transfers as (token, from, to, value, tx sender)."""
    for r in receipts:
        for l in r["logs"]:
            t = l["topics"]
            if len(t) == 3 and t[0] == TRANSFER and len(l["data"]) >= 66:
                yield (l["address"].lower(), "0x" + t[1][-40:], "0x" + t[2][-40:],
                       int(l["data"][:66], 16), r["from"].lower())

def is_new(token, minted):
    """A token whose entire supply was minted in this block has just been created."""
    s = call(token, "0x18160ddd")
    try:
        supply = int(s, 16)
    except (TypeError, ValueError):
        return False
    # burns after launch may shrink supply slightly
    return minted >= 10**6 and supply > 0 and minted >= supply and minted <= supply * 2

def count(t):
    return sum(v > 0 for v in t["bal"].values())

def remember(t, who):
    seen = t.setdefault("seen", {})
    if who != ZERO and len(seen) < MAX_SEEN:
        seen[who] = 1

def watch(t):
    """Put a token on the watch list: from now on only its wallets are remembered."""
    t["sent"] = True
    for who, v in t["bal"].items():
        if v > 0:
            remember(t, who)
    t["bal"], t["senders"] = {}, {}

def ticker(tok, t):
    """PEPE, $pepe and Pepe++ count as the same ticker."""
    plain = unicodedata.normalize("NFKC", t["sym"]).casefold()
    return "".join(c for c in plain if c.isalnum()) or plain or tok

def holders_now(token, t, stop=None):
    """Count wallets that still hold the token, stopping early at `stop`."""
    wallets = list(t.get("seen", {}))[::-1]
    held = 0
    for i in range(0, len(wallets), 40):
        body = json.dumps([{"jsonrpc": "2.0", "id": k, "method": "eth_call",
                            "params": [{"to": token, "data": "0x70a08231" + "0" * 24 + w[2:]}, "latest"]}
                           for k, w in enumerate(wallets[i:i + 40])]).encode()
        for attempt in range(5):
            try:
                req = urllib.request.Request(RPC, body, {"Content-Type": "application/json", "User-Agent": "token-tracker"})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    rows = json.load(resp)
                if isinstance(rows, list):
                    break
            except (OSError, http.client.HTTPException, ValueError):
                pass
            time.sleep(2 * (attempt + 1))
        else:
            raise RuntimeError("could not read balances")
        held += sum(int(x.get("result") or "0x0", 16) > 0 for x in rows if x.get("result") != "0x")
        if stop and held >= stop:
            break
    return held

def due(st):
    """Queue links for watched tokens that reached a milestone, are alive, and lead their ticker."""
    items, done = [], st.setdefault("tickers", {})
    groups = {}
    for tok, t in st["tokens"].items():
        if t["sent"] and not chains.CHINESE.search(t["name"] + t["sym"]):
            groups.setdefault(ticker(tok, t), []).append((tok, t))
    for key, group in groups.items():
        ready = []
        for tok, t in group:
            reached = [m for m in MILESTONES if st["last"] - t["born"] >= m * DAY]
            if reached and reached[-1] > t.get("stage", 0):
                ready.append((tok, t, reached[-1]))
        if ready and key not in done:
            if len(group) == 1:
                tok, t = group[0]
                best, held = tok, holders_now(tok, t, ALERT_HOLDERS)
            else:   # copies: only the one with the most holders may be sent, now or when it is old enough
                counts = {tok: holders_now(tok, t) for tok, t in group}
                best = max(counts, key=counts.get)
                held = counts[best]
            for tok, t, age in ready:
                if tok == best and held >= ALERT_HOLDERS:
                    done[key] = st["last"]
                    print(f"SEND {t['name']} ({t['sym']}) {tok}", flush=True)
                    items.append(f"{t['name']} ({t['sym']})\nEthereum, {age} days old, {ALERT_HOLDERS}+ holders\n"
                                 f"https://etherscan.io/token/{tok}")
        for _, t, age in ready:
            t["stage"] = age
    for i in range(0, len(items), 10):
        st.setdefault("queue", []).append("\n\n".join(items[i:i + 10]))
    save(st)

def process(block, receipts, st):
    rows = list(transfers(receipts))
    minted = {}
    for tok, frm, _, val, _ in rows:
        if frm == ZERO:
            minted[tok] = minted.get(tok, 0) + val
    for tok, amount in minted.items():
        if tok in st["tokens"] or tok in st["old"]:
            continue
        if is_new(tok, amount):
            name, sym = text(call(tok, "0x06fdde03")), text(call(tok, "0x95d89b41"))
            if not any(s in f"{name} {sym}".lower() for s in SKIP):
                st["tokens"][tok] = {"name": name, "sym": sym, "born": block, "bal": {}, "senders": {}, "sent": False}
                continue
        st["old"][tok] = block
    for tok, frm, to, val, sender in rows:
        t = st["tokens"].get(tok)
        if not t:
            continue
        if t["sent"]:
            remember(t, to)
            continue
        for who, delta in ((frm, -val), (to, val)):
            if who != ZERO:
                v = t["bal"].get(who, 0) + delta
                if v:
                    t["bal"][who] = v
                else:
                    t["bal"].pop(who, None)
        t["senders"][sender] = 1
        if len(t["senders"]) >= MIN_SENDERS and count(t) >= MIN_HOLDERS:
            watch(t)

def blocks(first, last):
    with cf.ThreadPoolExecutor(4) as ex:
        for s in range(first, last + 1, 20):
            nums = range(s, min(s + 20, last + 1))
            yield list(zip(nums, ex.map(lambda n: rpc("eth_getBlockReceipts", [hex(n)]), nums)))

def scan(first, last, st):
    for group in blocks(first, last):
        for b, rec in group:
            process(b, rec, st)
            st["last"] = b
        save(st)

def rescan(days, st):
    """Refill the wallet lists of watched tokens from past blocks."""
    first = st["last"] - int(days * DAY)
    for group in blocks(first, st["last"]):
        for b, rec in group:
            for tok, _, to, _, _ in transfers(rec):
                t = st["tokens"].get(tok)
                if t and t["sent"]:
                    remember(t, to)
        if (group[0][0] - first) % 4000 < 20:
            print(f"{group[0][0] - first} of {st['last'] - first} blocks", flush=True)
    save(st)

def save(st):
    new, watched = st["last"] - KEEP_BLOCKS, st["last"] - (MILESTONES[-1] + 1) * DAY
    st["tokens"] = {k: v for k, v in st["tokens"].items() if v["born"] > (watched if v["sent"] else new)}
    st["old"] = {k: v for k, v in st["old"].items() if v > new}
    STATE.parent.mkdir(exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    tmp.replace(STATE)

def flush(st):
    """Send queued alerts to Telegram. Unsent ones stay queued for the next run."""
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return
    api = os.environ.get("TELEGRAM_API", "https://api.telegram.org")
    while st.get("queue"):
        body = json.dumps({"chat_id": chat, "text": st["queue"][0],
                           "link_preview_options": {"is_disabled": True}}).encode()
        for attempt in range(6):
            wait = 5 * (attempt + 1)
            req = urllib.request.Request(f"{api}/bot{token}/sendMessage", body, {"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(req, timeout=20).close()
                break
            except urllib.error.HTTPError as e:   # never print the URL: it contains the token
                if e.code == 429:
                    wait = int(e.headers.get("Retry-After") or 30) + 1
                elif e.code < 500:
                    save(st)
                    raise SystemExit(f"Telegram refused the message (HTTP {e.code}). Check the two secrets.")
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(wait)
        else:
            save(st)
            raise SystemExit("Telegram could not be reached. The alert will be retried.")
        st["queue"].pop(0)
        save(st)
        time.sleep(1)

def head():
    return int(rpc("eth_blockNumber", []), 16) - 3   # stay behind the tip to avoid reorgs

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--back", type=int, default=0, help="blocks to read on the very first run")
    p.add_argument("--rescan", type=float, default=0, metavar="DAYS")
    a = p.parse_args()
    if STATE.exists():
        st = json.loads(STATE.read_text())
        for t in st["tokens"].values():
            t["senders"] = dict.fromkeys(t["senders"], 1)
    else:
        st = {"tokens": {}, "old": {}, "last": head() - a.back,
              "queue": ["Tracker is connected. Alerts will arrive here."]}
    if a.rescan:
        rescan(a.rescan, st)
    h = head()
    if h > st["last"]:
        scan(st["last"] + 1, h, st)
    due(st)
    save(st)                      # the other networks can take a while
    chains.run(st, ticker)
    save(st)
    watched = [t for t in st["tokens"].values() if t["sent"]]
    print(f"block {st['last']}, {len(st['tokens'])} tokens followed, {len(watched)} on the watch list, "
          f"{len(st.get('queue', []))} messages to send", flush=True)
    flush(st)

if __name__ == "__main__":
    main()
