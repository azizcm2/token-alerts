# Token alerts

Sends a Telegram message when a newly created Ethereum token reaches 50 holders and 25 active wallets.
It does not know whether Etherscan shows social links; open the link to check.

Runs on GitHub Actions. Needs two repository secrets: `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID`.
