"""Base, Arbitrum and BSC: find tokens that are about 10 days old and still alive.

Base and Arbitrum nodes keep old events, so holders are counted (100+).
The free BSC node keeps only about an hour of events, so there a token counts as alive when its
PancakeSwap V2 pair traded in the last day and still holds real liquidity.
"""
import concurrent.futures as cf, http.client, json, re, statistics, threading, time, urllib.error, urllib.request

AGE, FIRST_AGE = 10, 13      # days; the first run also covers tokens up to FIRST_AGE days old
MAX_WINDOW = 1.0             # days of launches handled per run on Base and Arbitrum
STEP = 0.1                   # days handled at a time; progress is kept after each step
START_UNTIL, STOP_AFTER = 75 * 60, 95 * 60   # seconds into a run: no new step / abandon the current one
MAX_PAIRS = 10000            # pairs handled per run on BSC (roughly a day)
HOLDERS, MIN_TXS = 100, 25   # MIN_TXS: distinct transactions, filters airdrop spam
DAY = 86400
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO = "0x" + "0" * 40
SPAM = ("uniswap v", "uni-v2", "lp token", " lp", "sushiswap", "aerodrome", "pancake", "vault")
CHINESE = re.compile("[\u3005-\u3007\u3100-\u312f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]")

def unwanted(name, sym):
    both = f"{name} {sym}"
    return bool(CHINESE.search(both)) or any(s in both.lower() for s in SPAM)

BASE = "https://base-rpc.publicnode.com"
ARB_LOGS, ARB = "https://arb1.arbitrum.io/rpc", "https://arbitrum-one-rpc.publicnode.com"
BSC = "https://bsc-rpc.publicnode.com"

# Base exchange factories and the topics where their pool events name the two tokens
BASE_POOLS = {
    "0x498581ff718922c3f8e6a244956af099b2652b2b": ("0xdd466e674ea557f56295e2d0218a125ea4b4f0f6f3307b95f85e6110838d6438", 2),
    "0x33128a8fc17869897dce68ed026d694621f6fdfd": ("0x783cca1c0412dd0d695e784568c96da2e9c22ff989357a2e8b1d9b2b4e6b7118", 1),
    "0x8909dc15e40173ff4699343b6eb8132c65e18ec6": ("0x0d3648bd0f6ba80134a33ba9275ac585d9d315f0ad8355cddefde31afa28d0e9", 1),
    "0x420dd381b31aef6683db6b902084cb0ffece40da": ("0x2128d88d14c80cb081c1252a5acff7a264671bf199ce226b53788fb26065005e", 1),
    "0x5e7bb104d84c7cb9b682aac2f3d509f5f406809a": ("0xab0d57f0df537bb25e80245ef7748fa62353808c54d6e528a9dd20887aed9ac2", 1),
}
# a new token must be paired with one of these; this also leaves out Zora posts
BASE_QUOTES = {ZERO, "0x4200000000000000000000000000000000000006", "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
               "0xfde4c96c8593536e31f229ea8f37b2ada2699bb2", "0x0b3e328455c4059eeb9e3f84b5543f74e24e7e1b",
               "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf"}
PANCAKE_V2 = "0xca143ce32fe78f1f7019d7d551a6402fc5350c73"
BSC_QUOTES = {"0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c": 5, "0x55d398326f99059ff775485246999027b3197955": 3000,
              "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d": 3000, "0xe9e7cea3dedca5984780bafc599bd69add087d56": 3000}

class NodeError(RuntimeError):
    pass

class TimeUp(RuntimeError):
    pass

started = time.time()

def in_time():
    if time.time() - started > STOP_AFTER:
        raise TimeUp("out of time, the next run goes on from here")

PER_SECOND = 6               # requests to one free node; they refuse faster callers
turn, slot = threading.Lock(), {}

def wait_turn(url):
    with turn:
        at = max(time.time(), slot.get(url, 0))
        slot[url] = at + 1 / PER_SECOND
    time.sleep(max(0, at - time.time()))

def back_off(url, seconds):
    """The node asked for fewer requests: everyone using it waits."""
    with turn:
        slot[url] = max(slot.get(url, 0), time.time() + seconds)

def post(url, body, tries=6):
    data = json.dumps(body).encode()
    for i in range(tries):
        wait_turn(url)
        try:
            req = urllib.request.Request(url, data, {"Content-Type": "application/json", "User-Agent": "token-tracker"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            err = e
            if e.code == 429:
                after = e.headers.get("Retry-After") or ""
                back_off(url, min(int(after), 120) if after.isdigit() else 5 * 2 ** i)
                continue
        except (OSError, http.client.HTTPException, ValueError) as e:
            err = e
        time.sleep(1.5 * (i + 1))
    raise NodeError(f"{url.split('/')[2]}: {err}")

def rpc(url, method, params):
    for attempt in range(4):
        d = post(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if d.get("result") is not None:
            return d["result"]
        if (d.get("error") or {}).get("code") != -32000 or any(w in str(d["error"]) for w in ("timed out", "exceeds")):
            break                      # not a passing server problem
        time.sleep(2 * (attempt + 1))
    if d.get("result") is None:
        raise NodeError(f"{method}: {str(d.get('error'))[:200]}")

def calls(url, items):
    """Batched read-only calls: [(address, data)] -> [hex result or None]."""
    out = []
    for i in range(0, len(items), 40):
        part = items[i:i + 40]
        for attempt in range(5):
            d = post(url, [{"jsonrpc": "2.0", "id": k, "method": "eth_call", "params": [{"to": a, "data": x}, "latest"]}
                           for k, (a, x) in enumerate(part)])
            if isinstance(d, list) and len(d) == len(part):
                break
            time.sleep(2 * (attempt + 1))
        else:
            raise NodeError("batch call refused")
        out += [r.get("result") if r.get("result") not in (None, "0x") else None for r in sorted(d, key=lambda r: r["id"])]
    return out

def num(h):
    return int(h[:66], 16) if h else 0

def addr(word):
    return "0x" + word[-40:].lower()

def text(h):
    b = bytes.fromhex((h or "0x")[2:])
    if len(b) >= 64:
        b = b[64:64 + int.from_bytes(b[32:64], "big")]
    return "".join(c for c in b.decode("utf-8", "ignore") if c.isprintable()).strip()[:60]

def logs(url, first, last, topics, address=None):
    in_time()
    q = {"fromBlock": hex(first), "toBlock": hex(last), "topics": topics}
    if address:
        q["address"] = address
    return rpc(url, "eth_getLogs", [q])

def split_logs(url, first, last, topics):
    """Same, halving the range when the node finds it too heavy."""
    try:
        return logs(url, first, last, topics)
    except NodeError:
        if last - first < 500:
            raise
        mid = (first + last) // 2
        return split_logs(url, first, mid, topics) + split_logs(url, mid + 1, last, topics)

def block_time(url, n):
    return int(rpc(url, "eth_getBlockByNumber", [hex(n), False])["timestamp"], 16)

def block_at(url, ts, head):
    lo, hi = 1, head
    guess_span = 40 * DAY * 5   # both chains make at most 5 blocks a second
    lo = max(1, head - guess_span)
    while hi - lo > 50:
        mid = (lo + hi) // 2
        if block_time(url, mid) < ts:
            lo = mid
        else:
            hi = mid
    return hi

def holders(url, token, wallets, txs):
    """Which of these wallets still hold the token (none when it looks like an airdrop)."""
    if len(txs) < MIN_TXS or len(wallets) < HOLDERS:
        return set()
    who = sorted(wallets)[:600]
    held = calls(url, [(token, "0x70a08231" + "0" * 24 + w[2:]) for w in who])
    return {w for w, h in zip(who, held) if num(h) > 0}

def base_candidates(a, b):
    found = {}
    for s in range(a, b, 50000):
        topics = [sorted({t for t, _ in BASE_POOLS.values()})]
        for l in logs(BASE, s, min(s + 49999, b), topics, list(BASE_POOLS)):
            topic, i = BASE_POOLS[l["address"].lower()]
            if l["topics"][0] != topic:
                continue
            pair = {addr(l["topics"][i]), addr(l["topics"][i + 1])}
            if len(pair & BASE_QUOTES) == 1:
                found.setdefault((pair - BASE_QUOTES).pop(), int(l["blockNumber"], 16))
    return found

def base_logs(group, first, last):
    """Transfers of up to 10 tokens at once (the node's limit), split up when they are too busy."""
    try:
        return logs(BASE, first, last, [TRANSFER], group)
    except NodeError:
        if len(group) > 1:
            mid = len(group) // 2
            return base_logs(group[:mid], first, last) + base_logs(group[mid:], first, last)
        if last - first < 50:
            raise
        return base_logs(group, first, first + (last - first) // 8)     # a shorter sample will do

def base_thin(found, head):
    """-> {token: (wallets, transactions)} for new tokens that found enough buyers."""
    seen = {t: (set(), set()) for t in found}
    old = dict.fromkeys(found, 0)
    def read(toks, window):
        """window(birth block of the first token in the group) -> block range"""
        toks = sorted(toks, key=found.get)
        def part(group):
            first, last = window(found[group[0]])
            try:
                return base_logs(group, first, min(last, head))
            except NodeError as e:
                print(f"skipped {group}: {e}", flush=True)
                return []
        with cf.ThreadPoolExecutor(4) as ex:
            for ls in ex.map(part, [toks[i:i + 10] for i in range(0, len(toks), 10)]):
                for l in ls:
                    t = l["address"].lower()
                    if len(l["topics"]) == 3:
                        seen[t][0].add(addr(l["topics"][2]))
                        seen[t][1].add(l["transactionHash"])
                        old[t] += int(l["blockNumber"], 16) < found[t] - 10000
    few = lambda n, toks: [t for t in toks if len(seen[t][0]) < n]
    read(found, lambda born: (born, born + 49999))
    read(few(15, found), lambda born: (head - 49999, head))
    live = [t for t in found if len(seen[t][0]) >= 15]
    read(live, lambda born: (born - 60000, born - 10001))
    live = [t for t in live if old[t] <= 20]       # the others are old tokens that got a new pool
    for i in range(1, 9):
        read(few(300, live), lambda born: (born + (head - born) * i // 9, born + (head - born) * i // 9 + 49999))
    return {t: seen[t] for t in live}

def base_check(token, seen, head):
    return holders(BASE, token, seen[0] - {ZERO}, seen[1])

def arb_candidates(a, b):
    found = {}
    for s in range(a, b, 20000):
        minted, first = {}, {}
        for l in split_logs(ARB_LOGS, s, min(s + 19999, b), [TRANSFER, "0x" + "0" * 64]):
            if len(l["topics"]) == 3 and len(l["data"]) >= 66:
                t = l["address"].lower()
                minted[t] = minted.get(t, 0) + num(l["data"])
                first.setdefault(t, int(l["blockNumber"], 16))
        toks = [t for t, v in minted.items() if v >= 10**6]
        for t, r in zip(toks, calls(ARB, [(t, "0x18160ddd") for t in toks])):
            if 0 < num(r) <= minted[t]:            # the whole supply was minted here: a new token
                found.setdefault(t, first[t])
    return found

def arb_check(token, born, head):
    span = head - born
    while True:
        try:
            ls = logs(ARB_LOGS, born, born + span, [TRANSFER], token)
            return holders(ARB, token, {addr(l["topics"][2]) for l in ls if len(l["topics"]) == 3} - {ZERO},
                           {l["transactionHash"] for l in ls})
        except NodeError:                          # too busy a token for one query
            span //= 8
            if span < 2000:
                raise

def named(url, found):
    toks = list(found)
    names, syms = calls(url, [(t, "0x06fdde03") for t in toks]), calls(url, [(t, "0x95d89b41") for t in toks])
    return {t: (text(n), text(s)) for t, n, s in zip(toks, names, syms)}

def by_events(url, log_url, candidates, check, cursor, now, thin=lambda found, head: found):
    begin = done = cursor or now - FIRST_AGE * DAY
    end = min(now - AGE * DAY, begin + MAX_WINDOW * DAY)
    head = int(rpc(log_url, "eth_blockNumber", []), 16) - 20
    total, good = 0, {}
    def one(item):
        try:
            return item[0], check(*item, head)
        except NodeError as e:
            print(f"skipped {item[0]}: {e}", flush=True)
            return item[0], set()
    while end - done >= 1800 and time.time() - started < START_UNTIL:
        t1 = min(end, done + STEP * DAY)
        try:
            found = candidates(block_at(log_url, done, head), block_at(log_url, t1, head))
            with cf.ThreadPoolExecutor(8) as ex:
                alive = {t: w for t, w in ex.map(one, thin(found, head).items()) if len(w) >= HOLDERS}
        except (NodeError, TimeUp) as e:
            if done == begin:
                raise
            print(f"{url.split('/')[2]} stopped early: {e}", flush=True)
            break                                  # keep the finished steps
        total, done = total + len(found), t1
        good.update(alive)
        print(f"{url.split('/')[2]}: {len(found)} checked, {len(alive)} alive, {time.time() - started:.0f}s", flush=True)
    return done, total, good, (begin + done) / 2

def bsc_pairs(first, last):
    r = calls(BSC, [(PANCAKE_V2, f"0x1e3dd18b{i:064x}") for i in range(first, last)])
    return [addr(x) for x in r if x]

def bsc_reserves(pairs):
    """[(reserve0, reserve1, time of last trade)]"""
    return [(int(r[2:66], 16), int(r[66:130], 16), int(r[130:194], 16)) if r and len(r) >= 194 else (0, 0, 0)
            for r in calls(BSC, [(p, "0x0902f1ac") for p in pairs])]

def bsc_index(ts, total):
    """Index of the pair created around ts: a pair cannot have traded before it existed and
    most die within minutes, so the oldest last trade in a group dates the group."""
    lo, hi = total - 400000, total
    while hi - lo > 300:
        mid = (lo + hi) // 2
        times = [t for _, _, t in bsc_reserves(bsc_pairs(mid, min(mid + 160, total))) if t]
        if times and min(times) < ts:
            lo = mid
        else:
            hi = mid
    return hi

def bsc_run(cursor, now):
    """The cursor is the number of the next pair to look at."""
    total = num(calls(BSC, [(PANCAKE_V2, "0x574f2ba3")])[0])
    a = cursor or bsc_index(now - FIRST_AGE * DAY, total)
    b = min(bsc_index(now - AGE * DAY, total), a + MAX_PAIRS)
    if b - a < 200:
        return a, 0, {}, now
    def part(s):
        in_time()
        pairs = bsc_pairs(s, min(s + 400, b))
        return bsc_reserves(pairs), pairs
    with cf.ThreadPoolExecutor(4) as ex:
        rows = [x for res, pairs in ex.map(part, range(a, b, 400)) for x in zip(pairs, res)]
    alive = [(p, r) for p, r in rows if time.time() - r[2] < DAY]
    t0s, t1s = calls(BSC, [(p, "0x0dfe1681") for p, _ in alive]), calls(BSC, [(p, "0xd21220a7") for p, _ in alive])
    good = {}
    for (_, r), x, y in zip(alive, t0s, t1s):
        x, y = addr(x or ZERO), addr(y or ZERO)
        for token, quote, amount in ((x, y, r[1]), (y, x, r[0])):
            if quote in BSC_QUOTES and token not in BSC_QUOTES and amount >= BSC_QUOTES[quote] * 10**18:
                good[token] = amount / (BSC_QUOTES[quote] * 10**18)     # ranks copies of a ticker
    return b, len(rows), good, statistics.quantiles([r[2] for _, r in rows if r[2]] or [now, now], n=4)[0]

CHAINS = {
    "Base": ("basescan.org", BASE, "100+ holders", lambda c, now: by_events(BASE, BASE, base_candidates, base_check, c, now, base_thin)),
    "Arbitrum": ("arbiscan.io", ARB, "100+ holders", lambda c, now: by_events(ARB, ARB_LOGS, arb_candidates, arb_check, c, now)),
    "BSC": ("bscscan.com", BSC, "traded in the last day", bsc_run),
}

def farmed(good, recent):
    """Tokens held by the same group of wallets as another token: one operator faking holders."""
    marks = {t: sorted(w)[:100] for t, w in good.items() if isinstance(w, set)}
    bad = set()
    for t, m in marks.items():
        for other, o in list(marks.items()) + recent:
            if other != t:
                low = set(sorted(set(m) | {*o})[:100])         # compare like for like: the lowest addresses
                if len(low & set(m) & set(o)) >= len(low) * 0.4:
                    bad.add(t)
                    break
    recent[:] = (recent + [[t, m] for t, m in marks.items()])[-200:]
    return bad

def run_chain(name, cursor, now, recent):
    """-> (new cursor, [(rank, token, name, symbol, line)])"""
    site, url, why, work = CHAINS[name]
    cursor, total, good, launched = work(cursor, now)
    if not total:
        print(f"{name}: nothing new to check", flush=True)
        return cursor, []
    bad = farmed(good, recent)
    names = named(url, good)
    size = lambda v: len(v) if isinstance(v, set) else v
    hits = [(size(v), t, *names[t], f"{name}, about {round((now - launched) / DAY)} days old, {why}\nhttps://{site}/token/{t}")
            for t, v in good.items() if t not in bad and not unwanted(*names[t])]
    print(f"{name}: launches around {time.strftime('%d %b %H:%M', time.gmtime(launched))}, {total} checked, "
          f"{len(good)} alive, {len(bad)} farmed, {len(hits)} left", flush=True)
    return cursor, hits

def run(st, ticker):
    """Queue one message per 10 tokens. A ticker already sent on any chain is not sent again."""
    global started
    started = time.time()
    cur, fails, now = st.setdefault("chains", {}), st.setdefault("chain_fails", {}), time.time()
    seen = st.setdefault("chain_wallets", {})
    done, hits = st.setdefault("tickers", {}), []
    with cf.ThreadPoolExecutor(len(CHAINS)) as ex:
        jobs = {n: ex.submit(run_chain, n, cur.get(n), now, seen.setdefault(n, [])) for n in CHAINS}
    for n, job in jobs.items():
        try:
            cur[n], found = job.result()
            hits += sorted(found, reverse=True)
            fails[n] = 0
        except Exception as e:                       # one broken chain must not stop the others
            fails[n] = fails.get(n, 0) + 1
            print(f"PROBLEM {n}: {e!r}", flush=True)
            if fails[n] == 5:
                st.setdefault("queue", []).append(f"{n} has failed 5 times in a row. Its alerts are paused until it recovers.")
    items = []
    for _, tok, name, sym, line in hits:
        key = ticker(tok, {"sym": sym})
        if key not in done:
            done[key] = int(now)
            items.append(f"{name} ({sym})\n{line}")
            print("SEND", name, sym, line.split("\n")[1], flush=True)
    for i in range(0, len(items), 10):
        st.setdefault("queue", []).append("\n\n".join(items[i:i + 10]))
