# BTC Trading Bot 📈

Automated mean-reversion trading bot for BTC/USDT perpetual futures on Binance Testnet. Runs 24/7 on Google Cloud, executes trades automatically, and sends real-time alerts via Telegram.

---

## How It Works

The bot runs an infinite loop synchronized with the hourly candle close on Binance. Every hour it:

1. Fetches the last 25 BTC/USDT 1h candles
2. Calculates the **Z-score** — how far the current price is from its 20-period moving average
3. Decides whether to enter, hold, or exit a position
4. Sends a Telegram alert with the analysis

### Entry & Exit Logic

| Condition | Action |
|---|---|
| Z-score > 2.0 | Enter SHORT (price too far above MA, likely to revert) |
| Z-score ≤ 0 | Close — target reached (price returned to mean) |
| Z-score > entry_Z + 1.0 | Close — stop loss triggered |
| 48 hours in trade | Close — timeout |

The strategy is **mean reversion** — it bets that when price deviates significantly from its average, it will return. Backtest reference: 53.5% win rate, +0.41% average P&L per trade.

---

## Features

- ✅ Fully automated entry and exit based on Z-score signal
- ✅ Real-time Telegram alerts — entry, exit, hourly analysis, daily report
- ✅ Slippage tracking — compares signal price vs actual execution price
- ✅ Persistent state saved to JSON — survives restarts without losing position
- ✅ Automatic account setup — configures margin type and leverage on start
- ✅ Deployed and running on Google Cloud

---

## Telegram Alerts

The bot sends 4 types of messages:

- 🔴 **Entry alert** — price, Z-score, slippage, quantity
- ✅/❌ **Exit alert** — P&L real vs backtest, slippage impact, duration
- 📊 **Hourly analysis** — live price, MA20, Z-score, current position
- 📈 **Daily report** — total trades, win rate, average P&L, exit reasons

---

## Stack

- Python 3.11
- Binance Futures API (HMAC SHA256 authentication)
- Telegram Bot API
- Pandas + NumPy (signal calculation)
- Docker
- Google Cloud

---

## Installation

**1. Clone the repository**
```bash
git clone https://github.com/henrycifuentesserrano/btc-trading-bot.git
cd btc-trading-bot
```

**2. Install dependencies**
```bash
pip install -r requirements.txt
```

**3. Configure environment variables**

Create a `.env` file:
```
BINANCE_API_KEY=your_key_here
BINANCE_API_SECRET=your_secret_here
TELEGRAM_TOKEN=your_token_here
TELEGRAM_CHAT_ID=your_chat_id_here
```

**4. Run**
```bash
python main.py
```

---

## Docker

```bash
docker build -t btc-trading-bot .
docker run --env-file .env btc-trading-bot
```

---

## Project Structure

```
btc-trading-bot/
├── main.py           # main bot loop and trading logic
├── requirements.txt
├── Dockerfile
├── .env.example      # environment variables template
├── .gitignore
└── README.md
```

---

## Author

Henry Cifuentes Serrano  
[github.com/henrycifuentesserrano](https://github.com/henrycifuentesserrano)
