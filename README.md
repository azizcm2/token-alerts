# Token alerts

Sends the Etherscan link of an Ethereum token to Telegram when it turns 7, 14, 21 and 30 days old,
if at least 100 wallets still hold it. A token gets on the watch list by reaching 50 holders and
25 active wallets within 7 days of its creation.

It does not know whether Etherscan shows social links; open the link to check.

Runs on GitHub Actions. Needs two repository secrets: `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID`.
GitHub stops scheduled runs after 60 days without repository changes; re-enable them on the Actions page.
