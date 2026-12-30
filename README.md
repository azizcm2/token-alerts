# Token alerts

Sends a Telegram message when a team applies to Trust Wallet's public token list
(https://github.com/trustwallet/assets) with a token on Ethereum, BSC, Base or Arbitrum.
Each message has the explorer link plus the website and social links the team submitted.

- Only applications with at least one social link. One message per project.
- Skipped: names with non-Latin letters, copies of well-known coins, entries marked as spam,
  and addresses with no contract on the network.
- Being listed here does not mean a project is genuine, or that its explorer page shows the same links.

Runs on GitHub Actions (`.github/workflows/alerts.yml`). Needs two repository secrets:
`TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID`.
