#!/usr/bin/env python3
"""Ethereum: alert once when a newly created token gains real holders.
Does NOT know whether Etherscan shows social links; the user opens the link to check.

  new_tokens.py --back 1800   scan the last N blocks, then exit
  new_tokens.py --loop        keep following new blocks
"""
import argparse, concurrent.futures as cf, gzip, json, os, pathlib, time, urllib.error, urllib.request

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
                st["tokens"][tok] = {"name": name, "sym": sym, "born": block, "bal": {}, "senders": [], "sent": False}
                continue
        st["old"][tok] = block
    alerts = []
    for tok, frm, to, val, sender in rows:
        t = st["tokens"].get(tok)
        if not t:
            continue
        for who, delta in ((frm, -val), (to, val)):
            if who != ZERO:
                v = t["bal"].get(who, 0) + delta
                if v:
                    t["bal"][who] = v
                else:
                    t["bal"].pop(who, None)
        if sender not in t["senders"]:
            t["senders"].append(sender)
        holders = sum(v > 0 for v in t["bal"].values())
        if not t["sent"] and holders >= MIN_HOLDERS and len(t["senders"]) >= MIN_SENDERS:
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
                    print(a, flush=True)
                    st.setdefault("queue", []).append(a.replace(" | ", "\n"))
                st["last"] = b
            save(st)

def save(st):
    cut = st["last"] - KEEP_BLOCKS
    st["tokens"] = {k: v for k, v in st["tokens"].items() if v["born"] > cut}
    st["old"] = {k: v for k, v in st["old"].items() if v > cut}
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
        body = json.dumps({"chat_id": chat, "text": st["queue"][0]}).encode()
        req = urllib.request.Request(f"{api}/bot{token}/sendMessage", body, {"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=20).close()
        except urllib.error.HTTPError as e:   # never print the URL: it contains the token
            save(st)
            raise SystemExit(f"Telegram refused the message (HTTP {e.code}). Check the two secrets.")
        except OSError:
            save(st)
            raise SystemExit("Telegram could not be reached. The alert will be retried.")
        st["queue"].pop(0)
        save(st)
        time.sleep(1)

def head():
    return int(rpc("eth_blockNumber", []), 16) - 3   # stay behind the tip to avoid reorgs

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--back", type=int, default=0)
    p.add_argument("--loop", action="store_true")
    a = p.parse_args()
    st = json.loads(STATE.read_text()) if STATE.exists() else {"tokens": {}, "old": {}, "last": head() - a.back}
    if not STATE.exists():
        st["queue"] = ["Tracker is connected. Alerts will arrive here."]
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
