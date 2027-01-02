"""Telegram alerts for token projects that just applied to a public list with their social links.

Sources: DefiLlama's free project list, and GitHub lists where teams submit their own website and
social links (as pull requests). No paid service is used.
"""
import http.client, json, os, pathlib, re, subprocess, tempfile, time, unicodedata
import urllib.error, urllib.parse, urllib.request

LLAMA = "https://api.llama.fi/protocols"
LISTS = {                    # GitHub list: (shown as, token files)
    "trustwallet/assets": ("Trust Wallet", "blockchains/*/assets/*/info.json"),
    "ethereum-optimism/ethereum-optimism.github.io": ("Superchain list", "data/*/data.json"),
    "ethereum-lists/tokens": ("Ethereum Lists", "tokens/*/*.json"),
    "MyEtherWallet/ethereum-lists": ("MyEtherWallet", "src/tokens/*/*.json"),
    "TP-Lab/tokens": ("TokenPocket", "*/*/*.json"),
    "consenlabs/token-profile": ("imToken", "erc20/*.json"),
    "ethereum-lists/chains": ("Chainlist", "_data/chains/*.json"),
}
FOLDERS = {"ethereum": "ethereum", "eth": "ethereum", "erc20": "ethereum", "smartchain": "smartchain", "bsc": "smartchain",
           "base": "base", "arbitrum": "arbitrum", "arb": "arbitrum"}
FIRST_DAYS = 30              # how far back a newly added list is read
LLAMA_DAYS = 60              # DefiLlama listings younger than this are considered
EARLY_DAYS = 30              # the same for projects without a token
NOT_LEADS = {"CEX", "Chain", "Canonical Bridge", "Foundation", "Interface", "Risk Curators"}
STATE = pathlib.Path(__file__).parent / "state" / "trustwallet.json"
KEEP = 1500                  # latest applications to watch: teams often correct theirs
CHAINS = {                   # folder: (label, explorer, node)
    "ethereum": ("Ethereum", "etherscan.io", "https://ethereum-rpc.publicnode.com"),
    "smartchain": ("BSC", "bscscan.com", "https://bsc-rpc.publicnode.com"),
    "base": ("Base", "basescan.org", "https://base-rpc.publicnode.com"),
    "arbitrum": ("Arbitrum", "arbiscan.io", "https://arbitrum-one-rpc.publicnode.com"),
}
SOCIALS = {"x.com": "X", "twitter.com": "X", "t.me": "Telegram", "telegram.me": "Telegram", "discord.gg": "Discord",
           "discord.com": "Discord", "medium.com": "Medium", "reddit.com": "Reddit", "facebook.com": "Facebook",
           "instagram.com": "Instagram", "youtube.com": "YouTube", "linkedin.com": "LinkedIn", "tiktok.com": "TikTok"}
# well-known coins: an application under one of these tickers is nearly always a copy
KNOWN = {"USDT", "USDC", "BTC", "ETH", "BNB", "DAI", "BUSD", "SOL", "XRP", "TRX", "WBTC", "WETH", "WBNB", "BTCB", "USD1", "FDUSD"}
COPY = re.compile(r"\b(tether|usd coin|flash|fake|scam|spam|honeypot)\b|^(bitcoin|ethereum|bnb|solana)$", re.I)

# free hosting: serious projects have a site of their own
FREE_SITES = ("sites.google.com", "play.google.com", "apps.apple.com", "linktr.ee", "github.com", "github.io", "netlify.app",
              "vercel.app", "pages.dev", "web.app", "firebaseapp.com", "wixsite.com", "wordpress.com", "blogspot.com",
              "weebly.com", "carrd.co", "medium.com", "notion.site", "gitbook.io", "duckdns.org", "lovable.app", "replit.app", "workers.dev", "onrender.com", "muse.ai", "opensea.io", "coinmarketcap.com",
              "coingecko.com", "dexscreener.com", "geckoterminal.com", "pump.fun")

class Failed(RuntimeError):
    pass

def git(repo, *args):
    for attempt in range(4):
        r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=600)
        if r.returncode == 0:
            return r.stdout
        time.sleep(5 * attempt + 1)
    raise Failed(f"git {args[0]} failed: {r.stderr.strip()[-300:]}")

def host(url):
    h = (urllib.parse.urlsplit(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h

def link(url):
    """A clean web address, or '' when it is not one."""
    url = str(url or "").strip()
    try:
        return url if re.fullmatch(r"https?://[!-~]{3,200}", url) and "." in host(url) else ""
    except ValueError:
        return ""

def on(url, sites):
    return any(host(url) == s or host(url).endswith("." + s) for s in sites)

def socials(info):
    """Lists write links as [{name, url}] or {name: url}; some give only an X handle."""
    urls = []
    for part in (info.get("links"), info.get("social")):
        urls += part.values() if isinstance(part, dict) else [x.get("url") for x in part or [] if isinstance(x, dict)]
    handle = str(info.get("twitter") or "").strip().lstrip("@")
    urls.append(f"https://x.com/{handle}" if re.fullmatch(r"\w{2,15}", handle) else handle)
    found = {}
    for url in map(link, urls):
        label = next((v for k, v in SOCIALS.items() if on(url, [k])), None) if url else None
        path = urllib.parse.urlsplit(url).path.strip("/")
        if label and path and not (label == "X" and "/" in path):      # a post is not an account
            found.setdefault(label, url)
    return found

def own_site(info):
    site = link(info.get("website"))
    return "" if not site or on(site, FREE_SITES) or on(site, SOCIALS) or on(site, [v[1] for v in CHAINS.values()]) else site

def wanted(info):
    if not isinstance(info, dict) or info.get("status", "active") != "active":
        return False
    name, sym = str(info.get("name") or ""), str(info.get("symbol") or "")
    if any(c.isalpha() and not unicodedata.name(c, "").startswith("LATIN") for c in name + sym):
        return False                                   # Chinese names, and lookalike letters used by copies
    if re.sub(r"[^A-Z0-9]", "", sym.upper().replace("₮", "T")) in KNOWN or COPY.search(name):
        return False
    return bool(socials(info)) and (bool(own_site(info)) or "listed" in info)

def has_code(node, address):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "eth_getCode", "params": [address, "latest"]}).encode()
    for attempt in range(5):
        try:
            req = urllib.request.Request(node, body, {"Content-Type": "application/json", "User-Agent": "token-tracker"})
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.load(r)
            if "result" in d:
                return len(d["result"] or "0x") > 2
        except (OSError, http.client.HTTPException, ValueError):
            pass
        time.sleep(3 * (attempt + 1))
    raise Failed(f"{host(node)} does not answer")

def locate(chain, address, info):
    """The network the contract is really on: applications sometimes name the wrong one."""
    said = host(link(info.get("explorer")))
    for c in dict.fromkeys([chain] + [c for c, v in CHAINS.items() if v[1] == said or info.get("anywhere")]):
        if has_code(CHAINS[c][2], address):
            return c

def keys(info):
    """What identifies a project across lists: its website and its X account."""
    x = socials(info).get("X")
    return ([host(own_site(info))] if own_site(info) else []) + \
           (["x:" + urllib.parse.urlsplit(x).path.strip("/").lower()] if x else [])

def tokens(path, info):
    """[(chain, address)] named by a token file"""
    if isinstance(info.get("tokens"), dict):           # Superchain list
        found = [(k, v.get("address")) for k, v in info["tokens"].items() if isinstance(v, dict)]
    else:
        parts = re.sub(r"(/info)?\.json$", "", path).split("/")
        found = [(next((x for x in parts[:-1] if x in FOLDERS), ""), parts[-1])]
    return [(FOLDERS[c], a) for c, a in found if c in FOLDERS and re.fullmatch(r"0x[0-9a-fA-F]{40}", str(a))]

def collect(entries, source, st):
    """[(info, [(chain, address)])] -> alerts, one per project"""
    groups = []
    for info, toks in entries:
        if not toks or not wanted(info):
            continue
        ids = set(keys(info)) | {a.lower() for _, a in toks}
        if ids & st["sent"].keys():
            continue
        real = {(c, a.lower()): a for c, a in ((locate(c, a, info), a) for c, a in toks[:6]) if c}
        if not real:
            print(f"no contract: {info.get('name')} {toks}", flush=True)
            continue
        same = next((g for g in groups if g["ids"] & ids), None)
        if same:
            same["ids"] |= ids
            same["tokens"].update(real)
        else:
            groups.append({"info": info, "ids": ids, "tokens": real})
    out = []
    for g in groups:
        info, toks = g["info"], list(g["tokens"].items())
        short = lambda v, n: " ".join(str(v).split())[:n]
        lines = [f"{short(info['name'], 60)} ({short(info['symbol'], 20)})"]
        lines += [f"{CHAINS[c][0]}: https://{CHAINS[c][1]}/token/{a}" for (c, _), a in toks[:3]]
        if len(toks) > 3:
            lines.append(f"and {len(toks) - 3} more tokens from this project")
        if own_site(info):
            lines.append(f"Website: {own_site(info)}")
        lines += [f"{k}: {u}" for k, u in list(socials(info).items())[:5]]
        lines.append(f"Source: {source}" + (f", {info['listed']}" if info.get("listed") else ""))
        out.append("\n".join(lines))
        st["sent"].update(dict.fromkeys(g["ids"], int(time.time())))
        print("SEND", source, "|", lines[0], "|", lines[1], flush=True)
    return out

def new_chains(entries, st):
    """New blockchains with a coin and a website of their own. [(info, application number or None)] -> alerts"""
    out = []
    for info, number in entries:
        coin = info.get("nativeCurrency") if isinstance(info.get("nativeCurrency"), dict) else {}
        name, sym = " ".join(str(info.get("name") or "").split()), " ".join(str(coin.get("symbol") or "").split())
        site = own_site({"website": info.get("infoURL")})
        ids = {f"chain:{info.get('chainId')}", f"chain {host(site)}"}
        if (not site or not sym or info.get("faucets") or info.get("status") == "deprecated"
                or re.search(r"test|devnet|sepolia|staging|sandbox", f"{name} {info.get('title')} {host(site)}", re.I)
                or any(c.isalpha() and not unicodedata.name(c, "").startswith("LATIN") for c in name + sym)
                or re.sub(r"[^A-Z0-9]", "", sym.upper()) in KNOWN or ids & st["sent"].keys()):
            continue
        st["sent"].update(dict.fromkeys(ids, int(time.time())))
        lines = [f"{name[:60]} ({sym[:20]})", "New blockchain with its own coin", f"Website: {site}"]
        explorer = next((link(x.get("url")) for x in info.get("explorers") or [] if isinstance(x, dict)), "")
        if explorer:
            lines.append(f"Explorer: {explorer}")
        if number:
            lines.append(f"Application: https://github.com/ethereum-lists/chains/pull/{number}")
        out.append("\n".join(lines + ["Source: Chainlist"]))
        print("SEND chain |", lines[0], "|", site, flush=True)
    return out

def scan_list(name, st):
    label, files = LISTS[name]
    blockchains = label == "Chainlist"
    old = st["lists"].get(name)
    with tempfile.TemporaryDirectory() as repo:
        git(repo, "init", "-q", "--bare")
        for k, v in (("url", f"https://github.com/{name}"), ("promisor", "true"), ("partialclonefilter", "blob:none")):
            git(repo, "config", f"remote.origin.{k}", v)
        fetch = lambda *refs: git(repo, "fetch", "-q", "--depth=1", "--filter=blob:none", "origin", *refs)
        fetch("+HEAD:refs/heads/list")
        main = git(repo, "rev-parse", "refs/heads/list").strip()
        heads = {}
        for line in git(repo, "ls-remote", "origin", "refs/pull/*/head").splitlines():
            sha, ref = line.split("\t")
            heads[int(ref.split("/")[2])] = sha
        latest = sorted(heads)[-KEEP:]
        todo = [n for n in latest if old["heads"].get(str(n)) != heads[n]] if old else latest[-300:]
        for i in range(0, len(todo), 50):
            fetch(*[f"+refs/pull/{n}/head:refs/pr/{n}" for n in todo[i:i + 50]])
        if not old and todo:
            dated = git(repo, "for-each-ref", "--format=%(refname:lstrip=2) %(committerdate:unix)", "refs/pr").splitlines()
            fresh = {int(l.split()[0]) for l in dated if int(l.split()[1]) > time.time() - FIRST_DAYS * 86400}
            todo = [n for n in todo if n in fresh]
        entries, seen = [], set()
        def read(a, b, number=None):
            paths = [p for p in git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=A", a, b, "--",
                                    f":(glob){files}").splitlines()
                     if blockchains or p.startswith("data/") or any(x in FOLDERS for x in p.split("/")[:-1])]
            for p in paths if len(paths) <= 40 else []:
                blob = git(repo, "rev-parse", f"{b}:{p}").strip()
                if (p, blob) in seen:
                    continue
                seen.add((p, blob))
                try:
                    info = json.loads(git(repo, "cat-file", "blob", blob))
                except ValueError:                     # the team will correct its file
                    continue
                if isinstance(info, dict) and blockchains:
                    entries.append((info, number))
                elif isinstance(info, dict):
                    info["name"] = info.get("name") or info.get("symbol")      # imToken gives no name...
                    info["anywhere"] = p.startswith("erc20/")                  # ...and no network
                    entries.append((info, tokens(p, info)))
        for n in todo:
            read(main, f"refs/pr/{n}", n)
        if old and old["main"] != main:                # applications accepted since the last run
            fetch(old["main"])
            read(old["main"], main)
        alerts = new_chains(entries, st) if blockchains else collect(entries, label, st)
    st["lists"][name] = {"heads": {str(n): heads[n] for n in latest}, "main": main}
    print(f"{label}: {len(todo)} new or changed applications, {len(entries)} files, {len(alerts)} alerts", flush=True)
    return alerts

def scan_llama(st):
    for attempt in range(4):
        try:
            req = urllib.request.Request(LLAMA, headers={"User-Agent": "token-tracker"})
            with urllib.request.urlopen(req, timeout=60) as r:
                every = json.load(r)
            break
        except (OSError, http.client.HTTPException, ValueError) as e:
            err = e
            time.sleep(5 * (attempt + 1))
    else:
        raise Failed(f"DefiLlama: {err}")
    limit, entries = time.time() - LLAMA_DAYS * 86400, []
    plain = lambda p: str(p.get("address") or "").split(":")[-1].lower()
    # an established project adding another product is not new
    known = {plain(p) for p in every if (p.get("listedAt") or 0) < limit}
    for p in every:
        if (p.get("listedAt") or 0) < limit or plain(p) in known:
            continue
        chain, _, address = str(p.get("address") or "").rpartition(":")
        chain = FOLDERS.get(chain or "ethereum")
        if chain and re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
            tvl = p.get("tvl") or 0
            entries.append(({"name": p.get("name"), "symbol": p.get("symbol"), "website": p.get("url"), "twitter": p.get("twitter"),
                             "listed": f"{p.get('category')}" + (f", ${tvl:,.0f} locked" if tvl >= 1000 else "")}, [(chain, address)]))
    alerts = collect(entries, "DefiLlama", st)
    early = no_token(every, st)
    print(f"DefiLlama: {len(entries)} recent projects with a token, {len(alerts)} alerts, {len(early)} without a token", flush=True)
    return alerts + early

def no_token(every, st):
    """New projects with no token address yet. Remembered apart, so the token still gets its own alert later."""
    limit = time.time() - EARLY_DAYS * 86400
    def ids(p):
        info = {"website": p.get("url"), "twitter": p.get("twitter")}
        return set(keys(info)) | ({"parent:" + str(p["parentProtocol"])} if p.get("parentProtocol") else set())
    def has_token(p):
        return str(p.get("address") or "-") != "-" or p.get("gecko_id") or p.get("cmcId")
    # teams that were listed before, or have a token under another product
    known = set().union(*(ids(p) for p in every if (p.get("listedAt") or 0) < limit or has_token(p)))
    out = []
    for p in sorted(every, key=lambda p: -(p.get("tvl") or 0)):
        info = {"name": p.get("name"), "symbol": "", "website": p.get("url"), "twitter": p.get("twitter"), "listed": "x"}
        mine = ids(p)
        if ((p.get("listedAt") or 0) < limit or has_token(p) or p.get("category") in NOT_LEADS or not wanted(info)
                or (p.get("category") == "RWA" and not p.get("chains"))     # funds and banks
                or mine & known or mine & st["sent"].keys() or {"early " + k for k in mine} & st["sent"].keys()):
            continue
        st["sent"].update({"early " + k: int(time.time()) for k in mine})
        tvl, chains = p.get("tvl") or 0, p.get("chains") or []
        lines = [" ".join(str(p["name"]).split())[:60], "No token listed yet"]
        lines.append(f"{p.get('category')}" + (f" on {', '.join(chains[:3])}" if chains else "") + (f", ${tvl:,.0f} locked" if tvl >= 1000 else ""))
        if own_site(info):
            lines.append(f"Website: {own_site(info)}")
        lines += [f"{k}: {u}" for k, u in socials(info).items()]
        if re.fullmatch(r"[\w.-]+", str(p.get("slug") or "")):
            lines.append(f"Details: https://defillama.com/protocol/{p['slug']}")
        out.append("\n".join(lines))
        print("SEND early |", " | ".join(lines[0:3:2]), flush=True)
    return out

def scan(st):
    if "heads" in st:                                  # state of the first version
        st["lists"] = {"trustwallet/assets": {"heads": st.pop("heads"), "main": st.pop("main")}}
    st.setdefault("lists", {})
    fails, alerts = st.setdefault("fails", {}), []
    for name in ["DefiLlama", *LISTS]:
        try:
            alerts += scan_llama(st) if name == "DefiLlama" else scan_list(name, st)
            fails[name] = 0
        except Exception as e:                         # one broken source must not stop the others
            fails[name] = fails.get(name, 0) + 1
            print(f"PROBLEM {name}: {e!r}", flush=True)
            if fails[name] == 5:
                alerts.append(f"{name} has failed 5 times in a row. Its alerts are paused until it recovers.")
    text = ""
    for a in alerts:
        if text and len(text) + len(a) > 3500:
            st["queue"].append(text)
            text = ""
        text += ("\n\n" if text else "") + a
    if text:
        st["queue"].append(text)

def save(st):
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
    while st["queue"]:
        body = json.dumps({"chat_id": chat, "text": st["queue"][0], "link_preview_options": {"is_disabled": True}}).encode()
        for attempt in range(6):
            wait = 5 * (attempt + 1)
            req = urllib.request.Request(f"{api}/bot{token}/sendMessage", body, {"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(req, timeout=20).close()
                break
            except urllib.error.HTTPError as e:        # never print the URL: it contains the token
                if e.code == 429:
                    wait = int(e.headers.get("Retry-After") or 30) + 1
                elif e.code < 500:
                    raise SystemExit(f"Telegram refused the message (HTTP {e.code}). Check the two secrets.")
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(wait)
        else:
            raise SystemExit("Telegram could not be reached. The alert will be retried.")
        st["queue"].pop(0)
        save(st)
        time.sleep(1)

def main():
    st = json.loads(STATE.read_text()) if STATE.exists() else {"sent": {}, "queue": []}
    scan(st)
    save(st)
    print(f"{len(st['queue'])} messages to send", flush=True)
    flush(st)

if __name__ == "__main__":
    main()
