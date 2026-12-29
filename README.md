# Token alerts

Sends the Etherscan link of an Ethereum token to Telegram once, when it is 10 days old
and at least 100 wallets still hold it (checked again at 14, 21 and 30 days if not). Each ticker is sent
only once: of several copies, the one with the most holders. A token gets on the watch list by reaching 50 holders and
25 active wallets within 7 days of its creation.

It does not know whether Etherscan shows social links; open the link to check.

Runs on GitHub Actions. Needs two repository secrets: `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID`.
GitHub stops scheduled runs after 60 days without repository changes; re-enable them on the Actions page.
