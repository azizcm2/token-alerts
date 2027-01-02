# Token alerts

Sends a Telegram message when a token project on Ethereum, BSC, Base or Arbitrum applies to a public list
with its social links. Each message has the explorer link, the website and the social links.

Sources:

- DefiLlama's free project list: https://defillama.com/recent
- Applications teams submit on GitHub:
  [Trust Wallet](https://github.com/trustwallet/assets/pulls),
  [Superchain list](https://github.com/ethereum-optimism/ethereum-optimism.github.io/pulls),
  [Ethereum Lists](https://github.com/ethereum-lists/tokens/pulls),
  [MyEtherWallet](https://github.com/MyEtherWallet/ethereum-lists/pulls),
  [TokenPocket](https://github.com/TP-Lab/tokens/pulls),
  [imToken](https://github.com/consenlabs/token-profile/pulls)
- New blockchains with their own coin: [Chainlist](https://github.com/ethereum-lists/chains/pulls)

Rules:

- One message per project, across all sources.
- GitHub applications need a social link and a website of their own (free page hosts do not count).
- DefiLlama projects from new teams are also sent when they have no token yet (marked "No token listed yet", any network).
- Skipped: names with non-Latin letters, copies of well-known coins, addresses with no contract.
- Being listed does not mean a project is genuine, or that its explorer page shows the same links.

Runs on GitHub Actions (`.github/workflows/alerts.yml`). Needs two repository secrets:
`TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID`.
