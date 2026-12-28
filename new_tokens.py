#!/usr/bin/env python3
"""Ethereum: alert once when a newly created token gains real holders.
Does NOT know whether Etherscan shows social links; the user opens the link to check.

  new_tokens.py --back 1800   scan the last N blocks, then exit
  new_tokens.py --loop        keep following new blocks
  new_tokens.py --history 4   also send a list for the past 4 days (the free node keeps about 4)
"""
import argparse, concurrent.futures as cf, gzip, http.client, json, os, pathlib, time, urllib.error, urllib.request

RPC = "https://ethereum-rpc.publicnode.com"
STATE = pathlib.Path(__file__).parent / "state" / "new_tokens_state.json"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO = "0x" + "0" * 40
MIN_HOLDERS, MIN_SENDERS = 50, 25   # senders = distinct wallets that transacted; filters airdrop spam
KEEP_BLOCKS = 7 * 7200              # follow each token for about a week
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
    alerts = []
    for tok, frm, to, val, sender in rows:
        t = st["tokens"].get(tok)
        if not t or (t["sent"] and not st.get("history")):
            continue
        for who, delta in ((frm, -val), (to, val)):
            if who != ZERO:
                v = t["bal"].get(who, 0) + delta
                if v:
                    t["bal"][who] = v
                else:
                    t["bal"].pop(who, None)
        t["senders"][sender] = 1
        if t["sent"] or len(t["senders"]) < MIN_SENDERS:
            continue
        holders = count(t)
        if holders >= MIN_HOLDERS:
            t["sent"] = True
            alerts.append(f"NEW {t['name']} ({t['sym']}) | {holders} holders | age {(block - t['born']) * 12 // 60} min | "
                          f"https://etherscan.io/token/{tok}")
    return alerts

def scan(first, last, st):
    with cf.ThreadPoolExecutor(4) as ex:
        for s in range(first, last + 1, 20):
            blocks = range(s, min(s + 20, last + 1))
            for b, rec in zip(blocks, ex.map(lambda n: rpc("eth_getBlockReceipts", [hex(n)]), blocks)):
                for a in process(b, rec, st):
                    if not st.get("history"):
                        print(a, flush=True)
                        st.setdefault("queue", []).append(a.replace(" | ", "\n"))
                st["last"] = b
            if not st.get("history"):
                save(st)
            elif (s - first) % 2000 < 20:
                print(f"{s - first} of {last - first} blocks", flush=True)

def save(st):
    cut = st["last"] - KEEP_BLOCKS
    st["tokens"] = {k: v for k, v in st["tokens"].items() if v["born"] > cut}
    st["old"] = {k: v for k, v in st["old"].items() if v > cut}
    for t in st["tokens"].values():
        if t["sent"]:                 # already alerted: nothing more to follow
            t["bal"], t["senders"] = {}, {}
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

def history(days, live):
    """Rescan past days and queue one list of every token that met the conditions, most holders first."""
    end = live["last"]
    start = end - int(days * 7200)
    st = {"tokens": {}, "old": {}, "last": start - 1, "history": True}
    scan(start, end, st)
    hits = sorted((t for t in st["tokens"].items() if t[1]["sent"]), key=lambda x: -count(x[1]))
    print(f"{len(st['tokens'])} new tokens, {len(hits)} met the conditions", flush=True)
    msgs = [f"Last {days:g} days: {len(hits)} tokens met the conditions "
            f"({MIN_HOLDERS}+ holders, {MIN_SENDERS}+ active wallets), out of {len(st['tokens'])} new tokens. "
            "Sorted by holders now."]
    for i in range(0, len(hits), 10):
        msgs.append("\n\n".join(
            f"{i + j + 1}. {t['name']} ({t['sym']})\n{count(t)} holders, {(end - t['born']) / 7200:.1f} days old\n"
            f"https://etherscan.io/token/{tok}" for j, (tok, t) in enumerate(hits[i:i + 10])))
        for tok, t in hits[i:i + 10]:
            print(count(t), t["name"], t["sym"], tok, flush=True)
    # keep following the ones that have not qualified yet
    for tok, t in st["tokens"].items():
        if tok not in live["tokens"] or not live["tokens"][tok]["sent"]:
            live["tokens"][tok] = t
    live["queue"] = live.get("queue", []) + msgs
    save(live)

def head():
    return int(rpc("eth_blockNumber", []), 16) - 3   # stay behind the tip to avoid reorgs

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--back", type=int, default=0)
    p.add_argument("--loop", action="store_true")
    p.add_argument("--history", type=float, default=0, metavar="DAYS")
    a = p.parse_args()
    st = json.loads(STATE.read_text()) if STATE.exists() else {"tokens": {}, "old": {}, "last": head() - a.back}
    if not STATE.exists():
        st["queue"] = ["Tracker is connected. Alerts will arrive here."]
    for t in st["tokens"].values():
        t["senders"] = dict.fromkeys(t["senders"], 1)
    if a.history:
        flush(st)
        history(a.history, st)
        flush(st)
    fails = 0
    while True:
        try:
            h = head()
            if h > st["last"]:
                scan(st["last"] + 1, h, st)
            flush(st)
            fails = 0
        except Exception as e:
            fails += 1
            if not a.loop:
                raise
            if fails in (3, 30):
                print(f"PROBLEM: data source not responding: {e}", flush=True)
        if not a.loop:
            return
        time.sleep(15)

if __name__ == "__main__":
    main()
