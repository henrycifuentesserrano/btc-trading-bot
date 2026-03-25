import requests
import hmac
import hashlib
import pandas as pd
import numpy as np
import time
import json
import os
from datetime import datetime, timezone
import warnings
from urllib.parse import urlencode
from dotenv import load_dotenv
warnings.filterwarnings('ignore')

load_dotenv()

# ─────────────────────────────────────────────────────────────────────────────
# CONFIGURACIÓN
# ─────────────────────────────────────────────────────────────────────────────
BINANCE_API_KEY    = os.getenv('BINANCE_API_KEY')
BINANCE_API_SECRET = os.getenv('BINANCE_API_SECRET')
TELEGRAM_TOKEN     = os.getenv('TELEGRAM_TOKEN')
TELEGRAM_CHAT_ID   = os.getenv('TELEGRAM_CHAT_ID')

BASE_URL           = 'https://testnet.binancefuture.com'
SYMBOL             = 'BTCUSDT'
TIMEFRAME          = '1h'
WINDOW             = 20
ENTRY_Z            = 2.0
EXIT_Z             = 0.0
MAX_HOLD           = 48
STOP_Z             = 1.0
LOG_FILE           = 'testnet_log.json'
POSITION_SIZE_USDT = 150.0

# ─────────────────────────────────────────────────────────────────────────────
# TELEGRAM
# ─────────────────────────────────────────────────────────────────────────────

def send_telegram(msg):
    """Envía mensaje a Telegram. Silencioso si falla."""
    try:
        url = f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage'
        requests.post(url, json={
            'chat_id':    TELEGRAM_CHAT_ID,
            'text':       msg,
            'parse_mode': 'HTML'
        }, timeout=10)
    except Exception as e:
        print(f"  ⚠️  Telegram error: {e}")

# ─────────────────────────────────────────────────────────────────────────────
# BINANCE API
# ─────────────────────────────────────────────────────────────────────────────

def signature(params):
    query = urlencode(params)
    return hmac.new(
        BINANCE_API_SECRET.encode(),
        query.encode(),
        hashlib.sha256
    ).hexdigest()

def public_get(endpoint, params=None):
    if params is None:
        params = {}
    r = requests.get(f"{BASE_URL}{endpoint}", params=params)
    r.raise_for_status()
    return r.json()

def private_get(endpoint, params=None):
    if params is None:
        params = {}
    params['timestamp'] = int(time.time() * 1000)
    params['signature'] = signature(params)
    r = requests.get(
        f"{BASE_URL}{endpoint}",
        params=params,
        headers={'X-MBX-APIKEY': BINANCE_API_KEY}
    )
    r.raise_for_status()
    return r.json()

def private_post(endpoint, params=None):
    if params is None:
        params = {}
    params['timestamp'] = int(time.time() * 1000)
    params['signature'] = signature(params)
    r = requests.post(
        f"{BASE_URL}{endpoint}",
        data=params,                          # ✅ FIX 2: data= en lugar de params=
        headers={'X-MBX-APIKEY': BINANCE_API_KEY}
    )
    r.raise_for_status()
    return r.json()

def setup_account():
    """Configura margen y apalancamiento al arrancar. Solo se llama una vez."""
    # Margin type CROSSED
    try:
        private_post('/fapi/v1/marginType', {
            'symbol':     SYMBOL,
            'marginType': 'CROSSED',
        })
        print("  ✅ Margin type: CROSSED")
    except requests.exceptions.HTTPError as e:
        if e.response is not None and '-4046' in e.response.text:
            print("  ✅ Margin type ya era CROSSED")
        else:
            raise

    # Apalancamiento x1
    res = private_post('/fapi/v1/leverage', {
        'symbol':   SYMBOL,
        'leverage': 1,
    })
    print(f"  ✅ Apalancamiento: x{res.get('leverage', 1)}")

def get_balance():
    data = private_get('/fapi/v2/balance')
    for asset in data:
        if asset['asset'] == 'USDT':
            return float(asset['balance'])
    return 0.0

def get_signal():
    candles = public_get('/fapi/v1/klines', {
        'symbol':   SYMBOL,
        'interval': TIMEFRAME,
        'limit':    WINDOW + 5
    })
    df = pd.DataFrame(candles, columns=[
        'timestamp','open','high','low','close','volume',
        'close_time','quote_vol','trades','taker_buy_base',
        'taker_buy_quote','ignore'
    ])
    df['timestamp'] = pd.to_datetime(df['timestamp'], unit='ms')
    df['close']     = df['close'].astype(float)
    df.set_index('timestamp', inplace=True)
    df['ma']     = df['close'].rolling(WINDOW).mean()
    df['std']    = df['close'].rolling(WINDOW).std()
    df['zscore'] = (df['close'] - df['ma']) / df['std']
    df.dropna(inplace=True)

    closed = df.iloc[-2]
    live   = df.iloc[-1]
    return {
        'timestamp':    str(closed.name),
        'signal_price': round(float(closed['close']), 2),
        'live_price':   round(float(live['close']), 2),
        'ma':           round(float(closed['ma']), 2),
        'zscore':       round(float(closed['zscore']), 4),
    }

def calc_qty(price):
    info = public_get('/fapi/v1/exchangeInfo')
    step = 0.001
    for s in info['symbols']:
        if s['symbol'] == SYMBOL:
            for f in s['filters']:
                if f['filterType'] == 'LOT_SIZE':
                    step = float(f['stepSize'])
    qty = POSITION_SIZE_USDT / price
    qty = round(qty - (qty % step), 8)
    return max(qty, 0.001)

def place_order(side, qty):
    order = private_post('/fapi/v1/order', {
        'symbol':   SYMBOL,
        'side':     side,
        'type':     'MARKET',
        'quantity': qty,
    })

    # ✅ FIX 3: esperar hasta que la orden quede FILLED para tener precio real
    order_id = order['orderId']
    for _ in range(6):
        time.sleep(0.5)
        details = private_get('/fapi/v1/order', {
            'symbol':  SYMBOL,
            'orderId': order_id,
        })
        if details['status'] == 'FILLED':
            order = details
            break

    exec_price = float(order.get('avgPrice', 0))
    return {
        'order_id':   order['orderId'],
        'exec_price': exec_price,
        'qty':        float(order['executedQty']),
        'status':     order['status']
    }

# ─────────────────────────────────────────────────────────────────────────────
# ESTADO PERSISTENTE
# ─────────────────────────────────────────────────────────────────────────────

def load_state():
    if os.path.exists(LOG_FILE):
        with open(LOG_FILE, 'r') as f:
            state = json.load(f)
        print(f"  Estado cargado: {len(state['trades'])} trades previos")
        if state['position'] is not None:
            print(f"  ⚡ Posición activa:")
            print(f"     Short desde:    {state['entry_time']}")
            print(f"     Precio entrada: ${state['entry_exec']:,.2f}")
            print(f"     Bars in trade:  {state['bars_in_trade']}")
        return state
    return {
        'position':      None,
        'entry_signal':  None,
        'entry_exec':    None,
        'entry_z':       None,
        'entry_time':    None,
        'bars_in_trade': 0,
        'qty':           0,
        'trades':        [],
        'log':           [],
        'last_daily_report': None
    }

def save_state(state):
    with open(LOG_FILE, 'w') as f:
        json.dump(state, f, indent=2, default=str)

# ─────────────────────────────────────────────────────────────────────────────
# LÓGICA DE TRADING
# ─────────────────────────────────────────────────────────────────────────────

def check_entry(signal, state):
    if state['position'] is not None:
        return False
    return signal['zscore'] > ENTRY_Z

def check_exit(signal, state):
    if state['position'] is None:
        return False, None
    z  = signal['zscore']
    ez = state['entry_z']
    bh = state['bars_in_trade']
    if z <= EXIT_Z:        return True, 'target'
    if bh >= MAX_HOLD:     return True, 'timeout'
    if z > (ez + STOP_Z):  return True, 'stop'
    return False, None

def open_short(signal, state):
    qty   = calc_qty(signal['live_price'])
    order = place_order('SELL', qty)
    if order['exec_price'] == 0:
        order['exec_price'] = signal['live_price']

    slippage = (order['exec_price'] - signal['signal_price']) \
               / signal['signal_price'] * 100

    state['position']      = 'short'
    state['entry_signal']  = signal['signal_price']
    state['entry_exec']    = order['exec_price']
    state['entry_z']       = signal['zscore']
    state['entry_time']    = signal['timestamp']
    state['bars_in_trade'] = 1
    state['qty']           = order['qty']

    msg_console = (f"🔴 ENTRADA SHORT | "
                   f"Señal: ${signal['signal_price']:,.2f} | "
                   f"Exec: ${order['exec_price']:,.2f} | "
                   f"Slippage: {slippage:+.4f}% | "
                   f"Z: {signal['zscore']:+.3f}")
    print(f"\n  {msg_console}")

    send_telegram(
        f"🔴 <b>ENTRADA SHORT</b>\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"💰 Precio señal:  ${signal['signal_price']:,.2f}\n"
        f"⚡ Precio exec:   ${order['exec_price']:,.2f}\n"
        f"📊 Z-score:       {signal['zscore']:+.4f}\n"
        f"📉 Slippage:      {slippage:+.4f}%\n"
        f"🔢 Cantidad:      {order['qty']} BTC\n"
        f"🕐 Hora:          {signal['timestamp']}"
    )

    state['log'].append({'time': signal['timestamp'], 'event': msg_console})
    return state

def close_short(signal, state, reason):
    qty   = state['qty']
    order = place_order('BUY', qty)
    if order['exec_price'] == 0:
        order['exec_price'] = signal['live_price']

    entry_exec = state['entry_exec']
    exit_exec  = order['exec_price']
    entry_sig  = state['entry_signal']
    exit_sig   = signal['signal_price']

    pnl_real     = np.log(entry_exec / exit_exec) * 100
    pnl_backtest = np.log(entry_sig  / exit_sig)  * 100
    slip_impact  = pnl_real - pnl_backtest

    trade = {
        'entry_time':      state['entry_time'],
        'exit_time':       signal['timestamp'],
        'entry_signal':    entry_sig,
        'entry_exec':      entry_exec,
        'exit_signal':     exit_sig,
        'exit_exec':       exit_exec,
        'entry_z':         state['entry_z'],
        'exit_z':          signal['zscore'],
        'pnl_real':        round(pnl_real, 4),
        'pnl_backtest':    round(pnl_backtest, 4),
        'slippage_impact': round(slip_impact, 4),
        'duration_bars':   state['bars_in_trade'],
        'reason':          reason,
        'qty':             qty
    }
    state['trades'].append(trade)

    emoji = "✅" if pnl_real > 0 else "❌"
    reason_emoji = {"target": "🎯", "stop": "🛑", "timeout": "⏰"}

    msg_console = (f"{emoji} CIERRE {reason.upper()} | "
                   f"${entry_exec:,.0f}→${exit_exec:,.0f} | "
                   f"P&L real: {pnl_real:+.3f}% | "
                   f"Slippage: {slip_impact:+.4f}% | "
                   f"Duración: {state['bars_in_trade']}h")
    print(f"\n  {msg_console}")

    send_telegram(
        f"{emoji} <b>CIERRE {reason_emoji.get(reason,'')} {reason.upper()}</b>\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"📈 Entrada:       ${entry_exec:,.2f}\n"
        f"📉 Salida:        ${exit_exec:,.2f}\n"
        f"💵 P&L real:      {pnl_real:+.3f}%\n"
        f"📊 P&L backtest:  {pnl_backtest:+.3f}%\n"
        f"🔀 Slippage:      {slip_impact:+.4f}%\n"
        f"⏱ Duración:      {state['bars_in_trade']}h\n"
        f"🕐 Hora:          {signal['timestamp']}"
    )

    state['log'].append({'time': signal['timestamp'], 'event': msg_console})
    state['position']      = None
    state['entry_signal']  = None
    state['entry_exec']    = None
    state['entry_z']       = None
    state['entry_time']    = None
    state['bars_in_trade'] = 0
    state['qty']           = 0
    return state

# ─────────────────────────────────────────────────────────────────────────────
# NOTIFICACIONES PERIÓDICAS
# ─────────────────────────────────────────────────────────────────────────────

def notify_hourly(signal, state):
    pos_txt = "Sin posición"
    if state['position'] is not None:
        unrealized = np.log(state['entry_exec'] /
                            signal['live_price']) * 100
        pos_txt = (f"SHORT {state['bars_in_trade']}h | "
                   f"P&L: {unrealized:+.3f}%")

    z_emoji = "🔴" if signal['zscore'] > ENTRY_Z else \
              "🟡" if signal['zscore'] > 1.5 else "🟢"

    send_telegram(
        f"📊 <b>ANÁLISIS HORARIO</b>\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"💰 BTC:           ${signal['live_price']:,.2f}\n"
        f"📐 MA20:          ${signal['ma']:,.2f}\n"
        f"{z_emoji} Z-score:       {signal['zscore']:+.4f}\n"
        f"📍 Posición:      {pos_txt}\n"
        f"🕐 {signal['timestamp']}"
    )

def notify_daily(state):
    now   = datetime.now(timezone.utc)
    today = now.strftime('%Y-%m-%d')

    if state.get('last_daily_report') == today:
        return state                          # ✅ FIX 4: siempre retorna state

    trades = state['trades']
    if len(trades) == 0:
        send_telegram(
            f"📈 <b>REPORTE DIARIO</b> — {today}\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"Sin trades cerrados aún."
        )
    else:
        pnls    = [t['pnl_real'] for t in trades]
        winners = [p for p in pnls if p > 0]
        reasons = {}
        for t in trades:
            reasons[t['reason']] = reasons.get(t['reason'], 0) + 1

        today_trades = [t for t in trades
                        if str(t['exit_time'])[:10] == today]
        today_pnl = sum(t['pnl_real'] for t in today_trades)

        send_telegram(
            f"📈 <b>REPORTE DIARIO</b> — {today}\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📅 Trades hoy:    {len(today_trades)}\n"
            f"💵 P&L hoy:       {today_pnl:+.3f}%\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📊 Total trades:  {len(trades)}\n"
            f"🏆 Win rate:      {len(winners)/len(trades)*100:.1f}%\n"
            f"📐 P&L promedio:  {np.mean(pnls):+.3f}%\n"
            f"🎯 Salidas:       {reasons}\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📊 Ref backtest:  WR=53.5% | P&L=+0.41%"
        )

    state['last_daily_report'] = today
    return state                              # ✅ FIX 4: siempre retorna state

# ─────────────────────────────────────────────────────────────────────────────
# SINCRONIZACIÓN CON CIERRE DE VELA
# ─────────────────────────────────────────────────────────────────────────────

def wait_for_next_candle(offset_seconds=30):
    now       = datetime.now(timezone.utc)
    elapsed   = now.minute * 60 + now.second
    remaining = 3600 - elapsed + offset_seconds
    if remaining > 3600:
        remaining -= 3600
    mins = remaining / 60
    print(f"\n  ⏳ Próxima vela en {mins:.1f} min — durmiendo...")
    time.sleep(remaining)
    print(f"  ⏰ Vela cerrada — calculando señal")

# ─────────────────────────────────────────────────────────────────────────────
# LOOP PRINCIPAL
# ─────────────────────────────────────────────────────────────────────────────

def run():
    print(f"\n{'='*60}")
    print(f"  BOT TESTNET — v4★ + Telegram")
    print(f"  Z>{ENTRY_Z} | hold≤{MAX_HOLD}h | stop Z+{STOP_Z}")
    print(f"  Posición: ${POSITION_SIZE_USDT} USDT por trade")
    print(f"{'='*60}\n")

    # Verificar conexión Binance
    try:
        balance = get_balance()
        print(f"  ✅ Binance testnet OK — Balance: {balance:.2f} USDT")
    except Exception as e:
        print(f"  ❌ Error Binance: {e}")
        return

    # ✅ FIX 5: configurar margen y apalancamiento al arrancar
    try:
        setup_account()
    except Exception as e:
        print(f"  ⚠️  Setup account error: {e}")

    # Verificar Telegram
    send_telegram(
        f"🤖 <b>BOT INICIADO</b>\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"✅ Conectado a Binance Testnet\n"
        f"💰 Balance: {balance:.2f} USDT\n"
        f"📊 Estrategia: v4★ Solo-Short\n"
        f"⚙️ Z>{ENTRY_Z} | hold≤{MAX_HOLD}h | stop Z+{STOP_Z}\n"
        f"🕐 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    )
    print(f"  ✅ Telegram OK — mensaje de inicio enviado")

    state = load_state()

    while True:
        try:
            wait_for_next_candle()

            now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
            print(f"\n[{now}]")

            signal = get_signal()
            print(f"  Vela: {signal['timestamp']}")
            print(f"  Precio: ${signal['signal_price']:,.2f}  "
                  f"Live: ${signal['live_price']:,.2f}  "
                  f"MA20: ${signal['ma']:,.2f}  "
                  f"Z={signal['zscore']:+.4f}")

            # Actualizar posición activa
            if state['position'] is not None:
                state['bars_in_trade'] += 1
                unrealized = np.log(state['entry_exec'] /
                                    signal['live_price']) * 100
                print(f"  Posición: SHORT {state['bars_in_trade']}h | "
                      f"P&L no realizado: {unrealized:+.3f}%")

            # Verificar salida
            should_exit, reason = check_exit(signal, state)
            if should_exit:
                state = close_short(signal, state, reason)
                save_state(state)

            # Verificar entrada
            elif check_entry(signal, state):
                state = open_short(signal, state)
                save_state(state)

            else:
                status = "esperando señal" if state['position'] is None \
                         else f"holding {state['bars_in_trade']}h"
                print(f"  Sin acción — {status}")

            # Notificación horaria
            notify_hourly(signal, state)

            # Reporte diario a medianoche UTC
            if datetime.now(timezone.utc).hour == 0:
                state = notify_daily(state)

            save_state(state)

        except KeyboardInterrupt:
            print(f"\n\n  Bot detenido.")
            send_telegram("🛑 <b>BOT DETENIDO</b> manualmente")
            save_state(state)
            break

        except Exception as e:
            error_msg = f"⚠️ Error: {str(e)[:100]}"
            print(f"\n  {error_msg}")
            send_telegram(f"⚠️ <b>ERROR EN EL BOT</b>\n{str(e)[:200]}")
            wait_for_next_candle()

if __name__ == '__main__':
    run()