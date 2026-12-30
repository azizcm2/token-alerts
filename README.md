# Token alerts

Sends the explorer link of an Ethereum, Base, Arbitrum or BSC token to Telegram once, when it is 10 days old
and at least 100 wallets still hold it (checked again at 14, 21 and 30 days if not). Each ticker is sent
only once: of several copies, the one with the most holders. A token gets on the watch list by reaching 50 holders and
25 active wallets within 7 days of its creation.

That is the Ethereum rule (`new_tokens.py`). The other networks (`chains.py`) are looked at once, at about 10 days:
Tokens with Chinese characters in the name or ticker are skipped.
Base and Arbitrum need 100+ holders, BSC needs a PancakeSwap V2 pair that traded in the last day and still
holds about 5 BNB or $3,000. Tokens whose holders are the same wallets as another token's are left out.

It does not know whether the explorer shows social links; open the link to check.

Runs on GitHub Actions. Needs two repository secrets: `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID`.
GitHub stops scheduled runs after 60 days without repository changes; re-enable them on the Actions page.
