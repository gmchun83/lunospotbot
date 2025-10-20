import os
import datetime
from datetime import datetime
import requests
import logging
import asyncio
import sys
import argparse
from telegram import Update, Bot
from telegram.ext import Application, CommandHandler
import traceback
import time
import mysql.connector
from pathlib import Path

exchanger_id = 1


def _resolve_pair_id(default: int = 3) -> int:
    """Resolve the trading pair ID from CLI arguments or environment variables."""
    resolved = default
    env_value = os.getenv("PAIR_ID")

    if env_value:
        try:
            resolved = int(env_value)
        except ValueError:
            print(
                f"⚠️ Invalid PAIR_ID environment value '{env_value}'. Using default {default}.",
                file=sys.stderr,
            )

    if "--pair-id" in sys.argv:
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--pair-id", dest="pair_id", type=int)
        args, remaining = parser.parse_known_args()
        if args.pair_id is not None:
            resolved = args.pair_id
        sys.argv = [sys.argv[0]] + remaining

    return resolved


pair_id = _resolve_pair_id()
trading_folder = f"pair_{pair_id}"
total_buy_amount = 0.0  # Total MYR spent on buying
total_volume = 0.0  # Total Tokens volume bought
profit = 0.0  # Total profit
quote_balance = 0.0  # MYR balance
base_balance = 0.0  # XRP balance
avg_buy_price = None  # Average buy price
stop_loss_triggered = False  # Flag to track stop-loss state
stop_bot = False
is_paused = False
is_running = False
ma_short = 50
ma_long = 200
ma_auto = False


# ✅ Define log directory
log_dir = f"/home/bot/wallace/luno/{trading_folder}/logs"
os.makedirs(log_dir, exist_ok=True)

# ✅ Custom log handler to rotate by year-month
class MonthlyLogFileHandler(logging.Handler):
    def __init__(self, log_dir, trading_folder):
        super().__init__()
        self.log_dir = log_dir
        self.trading_folder = trading_folder
        os.makedirs(self.log_dir, exist_ok=True)
        self.current_month = time.strftime('%Y-%m')
        self._open_log_file()

    def _open_log_file(self):
        log_path = os.path.join(self.log_dir, f"{self.current_month}.log")
        self.file_handler = logging.FileHandler(log_path, mode="a")
        self.file_handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))

    def emit(self, record):
        now = time.strftime('%Y-%m')
        if now != self.current_month:
            self.current_month = now
            self.file_handler.close()
            self._open_log_file()
        self.file_handler.emit(record)

    def close(self):
        self.file_handler.close()
        super().close()

# ✅ Setup logging
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Console handler
console_handler = logging.StreamHandler(sys.stdout)
console_handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
logger.addHandler(console_handler)

# Monthly rotating file handler
monthly_handler = MonthlyLogFileHandler(log_dir, trading_folder)
logger.addHandler(monthly_handler)


def _update_logging_folder(pair_name: str) -> None:
    """Update the log directory to reflect the current trading pair."""
    global trading_folder, log_dir, monthly_handler

    sanitized = pair_name.lower().replace("/", "") if pair_name else ""
    if not sanitized or sanitized == trading_folder:
        return

    new_log_dir = f"/home/bot/wallace/luno/{sanitized}/logs"
    os.makedirs(new_log_dir, exist_ok=True)

    # Replace existing file handler with a new one pointing to the updated folder
    if monthly_handler:
        logger.removeHandler(monthly_handler)
        monthly_handler.close()

    trading_folder = sanitized
    log_dir = new_log_dir
    monthly_handler = MonthlyLogFileHandler(log_dir, trading_folder)
    logger.addHandler(monthly_handler)
    logging.info(f"🗂️ Log directory updated to {log_dir}")
# Load environment variables from .env if available
def load_env_file(env_path: Path) -> None:
    if not env_path.exists():
        return

    try:
        with env_path.open("r") as env_file:
            for line in env_file:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())
    except Exception as env_error:
        logging.warning(f"⚠️ Failed to load .env file: {env_error}")


# Initialize environment variables
load_env_file(Path(__file__).resolve().parent / ".env")


# Define DB connection first so it can be used in config loader
def get_db_connection():
    return mysql.connector.connect(**DB_CONFIG)


# MySQL DB config
DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "user": os.getenv("DB_USER", "ivrbiz_bot"),
    "password": os.getenv("DB_PASSWORD", "5wNd9mEpRmIX"),
    "database": os.getenv("DB_NAME", "ivrbiz_bot"),
}

# Load config from DB
def load_config_from_db():
    global API_KEY, API_SECRET, BASE_URL, TELEGRAM_BOT_TOKEN, CHAT_ID
    global TRADING_PAIR, BASE_CURRENCY, QUOTE_CURRENCY, DEDUCT_VALUE
    global TOTAL_BUY_LIMIT, drop_percentage, profit_target_percentage
    global stop_loss_percentage, trade_fee_percentage, buy_limit, min_amount_sell
    global enable_atr_stop_loss_db, exchanger_id, pair_id,price_decimal,volume_decimal,volume_int
    global price_int,ma_short,ma_long,ma_auto,TELEGRAM_BOT_TOKEN,CHAT_ID

    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # Get exchanger config
        cursor.execute("SELECT * FROM exchanger WHERE id = %s", (exchanger_id,))
        exchanger_row = cursor.fetchone()
        if exchanger_row:
            API_KEY = exchanger_row["api_key"]
            API_SECRET = exchanger_row["secret_code"]
            BASE_URL = exchanger_row["api_url"]

        # Get pair config
        cursor.execute("SELECT * FROM pairs WHERE id = %s", (pair_id,))
        pair_row = cursor.fetchone()
        if pair_row:
            TRADING_PAIR = pair_row["pair"]
            BASE_CURRENCY = pair_row["base"]
            QUOTE_CURRENCY = pair_row["quote"]
            TOTAL_BUY_LIMIT = float(pair_row["total_buy_limit"])
            drop_percentage = float(pair_row["drop_percentage"])
            profit_target_percentage = float(pair_row["profit_target_percentage"])
            stop_loss_percentage = float(pair_row["stop_loss_percentage"])
            trade_fee_percentage = float(pair_row["trade_fee_percentage"])
            buy_limit = float(pair_row["buy_limit"])
            min_amount_sell = float(pair_row["min_amount_sell"])
            price_decimal = pair_row["price_decimal"]  
            volume_decimal = pair_row["volume_decimal"] 
            volume_int = bool(pair_row.get("volume_int", 0))  # ← add this line
            price_int = bool(pair_row.get("price_int", 0))
            DEDUCT_VALUE = float(pair_row["deduct_value"])
            enable_atr_stop_loss_db = pair_row["enable_atr_stop_loss"]
            ma_short = int(pair_row.get("ma_short", 50))
            ma_long = int(pair_row.get("ma_long", 200))
            ma_auto = bool(pair_row.get("ma_auto", 0))
            TELEGRAM_BOT_TOKEN = pair_row["telegram_bot_token"]
            CHAT_ID = pair_row["chat_id"]

            _update_logging_folder(TRADING_PAIR)
            logging.info(f"🎯 Using trading pair {TRADING_PAIR} (pair_id={pair_id})")

        cursor.close()
        conn.close()
        logging.info("✅ Loaded settings from database.")

    except Exception as e:
        logging.error(f"❌ Failed to load config from DB: {e}")
        raise

def has_executed_trade(pair_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT COUNT(*) as count FROM trades WHERE pair_id = %s AND type = 'BUY'", (pair_id,))
        result = cursor.fetchone()
        return result["count"] > 0
    except Exception as e:
        logging.error(f"❌ Failed to check trade history: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

def load_bot_state():
    global exchanger_id, pair_id, total_volume, avg_buy_price, total_buy_amount, profit, last_trend, TRADING_PAIR, first_trade_executed
    first_trade_executed = False  # initialize default

    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("""
            SELECT * FROM bot_state WHERE pair_id = %s AND exchanger_id = %s
        """, (pair_id, exchanger_id))
        row = cursor.fetchone()
        if row:
            total_volume = float(row["total_volume"])
            avg_buy_price = float(row["avg_buy_price"]) if row["avg_buy_price"] else None
            total_buy_amount = float(row["total_buy_amount"])
            profit = float(row["profit"])
            last_trend = row["last_trend"]
            first_trade_executed = bool(row.get("first_trade_executed", False))

            # ✅ If first_trade_executed is missing or False, infer from trade history
            if not first_trade_executed:
                first_trade_executed = has_executed_trade(pair_id)
                logging.info(f"🧠 Inferred first_trade_executed from DB: {first_trade_executed}")

            logging.info("🔁 Bot state loaded from database.")
        else:
            logging.info("⚠️ No saved bot state found. Starting fresh.")
        cursor.close()
        conn.close()
    except Exception as e:
        logging.error(f"❌ Failed to load bot state: {e}", exc_info=True)

# Load config before using BASE_CURRENCY
load_config_from_db()
load_bot_state()


def save_bot_state():
    global exchanger_id, pair_id, TRADING_PAIR
    global total_volume, avg_buy_price, total_buy_amount, profit, last_trend, first_trade_executed

    trend = detect_trend()

    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        sql = """
            REPLACE INTO bot_state (
                exchanger_id, pair_id, pair,
                total_volume, avg_buy_price,
                total_buy_amount, profit, last_trend,
                first_trade_executed
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """

        cursor.execute(sql, (
            exchanger_id, pair_id, TRADING_PAIR,
            total_volume, avg_buy_price,
            total_buy_amount, profit, trend,
            int(first_trade_executed)  # store as 1 or 0
        ))

        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        logging.error(f"❌ Failed to save bot state: {e}", exc_info=True)



def log_trade_to_db(trade_type, volume, price, quote_spent, profit_amount,order_id):
    global exchanger_id, pair_id
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        sql = """
            INSERT INTO trades (exchanger_id, pair_id, type, volume, price, quote_spent, profit_amount, order_id, created)
            VALUES (%s,%s, %s, %s, %s, %s, %s,%s, NOW())
        """
        values = (exchanger_id,pair_id, trade_type, volume, price, quote_spent,profit_amount,order_id)
        cursor.execute(sql, values)
        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        logging.error(f"❌ Failed to log trade to DB: {e}")

def update_total_profit(profit_amount):
    global exchanger_id,pair_id,QUOTE_CURRENCY,TRADING_PAIR
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        sql = """
            INSERT INTO profits (exchanger_id,pair_id,pair, currency,total, created)
            VALUES (%s, %s, %s,%s,%s, NOW())
        """
        cursor.execute(sql, (exchanger_id,pair_id,TRADING_PAIR, QUOTE_CURRENCY,profit_amount))
        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        logging.error(f"❌ Failed to update total profit in DB: {e}")


def save_price_to_db(price):
    global exchanger_id, pair_id, TRADING_PAIR
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        sql = """
            INSERT INTO prices (exchanger_id, pair_id, pair, price, timestamp)
            VALUES (%s, %s, %s, %s, NOW())
        """
        values = (exchanger_id, pair_id, TRADING_PAIR, price)
        cursor.execute(sql, values)
        conn.commit()
        cursor.close()
        conn.close()
        logging.info(f"💾 Saved current price {price:.2f} for {TRADING_PAIR} to DB.")
    except Exception as e:
        logging.error(f"❌ Failed to save price to DB: {e}", exc_info=True)


# ✅ Store last ATR stop-loss trigger time in DB
def update_last_atr_triggered(pair_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        sql = "UPDATE pairs SET last_atr_triggered_time = NOW() WHERE id = %s"
        cursor.execute(sql, (pair_id,))
        conn.commit()
        cursor.close()
        conn.close()
        logging.info("🕓 Updated last_atr_triggered_time in DB.")
    except Exception as e:
        logging.error(f"❌ Failed to update last_atr_triggered_time: {e}")


def reload_pair_settings():
    global TOTAL_BUY_LIMIT, buy_limit, drop_percentage, profit_target_percentage
    global stop_loss_percentage, trade_fee_percentage, min_amount_sell
    global price_decimal, volume_decimal, DEDUCT_VALUE, enable_atr_stop_loss_db
    global ma_short, ma_long, ma_auto, volume_int, price_int,profit_target_auto

    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM pairs WHERE id = %s", (pair_id,))
        row = cursor.fetchone()
        if row:
            TOTAL_BUY_LIMIT = float(row["total_buy_limit"])
            buy_limit = float(row["buy_limit"])
            drop_percentage = float(row["drop_percentage"])
            profit_target_percentage = float(row["profit_target_percentage"])
            stop_loss_percentage = float(row["stop_loss_percentage"])
            trade_fee_percentage = float(row["trade_fee_percentage"])
            min_amount_sell = float(row["min_amount_sell"])
            price_decimal = int(row["price_decimal"])
            volume_decimal = int(row["volume_decimal"])
            DEDUCT_VALUE = float(row["deduct_value"])
            enable_atr_stop_loss_db = bool(row["enable_atr_stop_loss"])
            ma_short = int(row["ma_short"])
            ma_long = int(row["ma_long"])
            ma_auto = bool(row.get("ma_auto", 0))
            volume_int = bool(row.get("volume_int", 0))
            price_int = bool(row.get("price_int", 0))
            profit_target_auto = bool(row.get("profit_target_auto", 0))
        cursor.close()
        conn.close()
    except Exception as e:
        logging.error(f"❌ Failed to reload pair settings from DB: {e}", exc_info=True)


# Luno API Helper Functions
def luno_request(endpoint, method="GET", params=None, data=None):
    """Send a request to the Luno API."""
    url = f"{BASE_URL}{endpoint}"
    auth = (API_KEY, API_SECRET)
    try:
        if method == "GET":
            response = requests.get(url, auth=auth, params=params)
        elif method == "POST":
            response = requests.post(url, auth=auth, data=data)
        else:
            raise ValueError("Unsupported HTTP method")
        response.raise_for_status()
        return response.json()
    except requests.exceptions.HTTPError as e:
        logging.error(f"Luno API HTTP error for {endpoint}: {e} Data: {data}")
        if e.response.status_code == 400:
            logging.error("Bad Request: Invalid parameters.")
        elif e.response.status_code == 401:
            logging.error("Unauthorized: Check your API key and secret.")
        elif e.response.status_code == 403:
            logging.error("Forbidden: Verify API key permissions.")
        elif e.response.status_code == 500:
            logging.error("Internal Server Error: Try again later.")
    except Exception as e:
        logging.error(f"Unexpected error for {endpoint}: {e}")
    return None

def get_recent_volatility():
    endpoint = "/api/exchange/1/candles"
    required_candles = 21
    since = int((time.time() - required_candles * 3600 * 1.2) * 1000)  # ⬅️ Add 20% buffer

    params = {
        "pair": TRADING_PAIR,
        "duration": 3600,
        "since": since
    }

    response = luno_request(endpoint, "GET", params=params)
    if response and "candles" in response:
        closes = [float(c["close"]) for c in response["candles"] if "close" in c]
        if len(closes) >= required_candles:
            changes = [abs(closes[i] - closes[i - 1]) for i in range(1, required_candles)]
            return sum(changes) / len(changes) / closes[-1]
        else:
            logging.warning(f"⚠️ Not enough candles for volatility calc. Got: {len(closes)}")
    else:
        logging.warning("⚠️ No candle data returned for volatility check.")

    return 0.01  # Fallback volatility




def calculate_avg_buy_price():
    """Calculate the average buy price based on total buy amount and total volume."""
    global total_buy_amount, total_volume
    if total_volume > 0:
        return total_buy_amount / total_volume
    return None

def calculate_atr(candles, period=14):
    """Calculate the Average True Range (ATR) based on recent candle data."""
    tr_values = []
    
    for i in range(1, len(candles)):
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        prev_close = float(candles[i-1]["close"])
        
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        tr_values.append(tr)

    atr = sum(tr_values[-period:]) / period if len(tr_values) >= period else sum(tr_values) / len(tr_values)
    return atr


def log_uncaught_exceptions(exc_type, exc_value, exc_traceback):
    """Log any uncaught exception before the program crashes."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return

    error_message = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    logging.error(f"❌ Uncaught Exception:\n{error_message}")
    send_telegram_message(f"❌ Bot encountered an error:\n{exc_value}")  # ✅ Notify on Telegram

# ✅ Register the global exception handler
sys.excepthook = log_uncaught_exceptions

def fetch_current_price():
    """Fetch the current SOL/MYR price."""
    endpoint = "/api/1/ticker"
    params = {"pair": TRADING_PAIR}
    ticker = luno_request(endpoint, params=params)
    if ticker and "last_trade" in ticker:
         # 🔄 Save to DB
        price=float(ticker["last_trade"])
        return price
    return None

async def close_all_positions():
    """Sell all remaining total_volume before switching trends at the best possible price (Market or Break-Even)."""
    global total_volume, avg_buy_price, total_buy_amount, profit, first_trade_executed


    fetch_balances()
    price = fetch_current_price()
    if total_volume > 0 and price:
        break_even_price = avg_buy_price * (1 + trade_fee_percentage / 100)  # ✅ Adjust for fees

        # ✅ Choose the better sell price (Market Price or Break-Even Price)
        sell_price = max(price, break_even_price)

        logging.info(f"🔄 Closing remaining positions: Selling {total_volume:.4f} {TRADING_PAIR} at {sell_price:.2f} MYR.")
        await send_telegram_message(
            f"🔄 Closing positions: Selling {total_volume:.4f} {TRADING_PAIR} at {sell_price:.2f} MYR.\n"
            f"📌 Selected price: {'Break-Even' if sell_price == break_even_price else 'Market Price'}"
        )

        order_id = place_sell_order(total_volume, sell_price)  # ✅ Sell at the best price
        if order_id:
            
            total_myr = apply_trade_fee(total_volume * sell_price,side="SELL")  # ✅ Apply trade fee
            pnl = total_myr - total_buy_amount
            #profit += total_myr - (total_volume * avg_buy_price)  # ✅ Ensure break-even or profit
            profit += pnl
            log_trade_to_db("SELL", total_volume, sell_price, pnl, profit,order_id)
            logging.info(f"✅ All positions sold. Profit: {profit:.2f} MYR.PNL:{pnl}")
            await send_telegram_message(f"✅ All positions sold. Profit: {profit:.2f} MYR.PNL:{pnl}")
            # cancel_all_orders()
            # reset_balances()
            #total_volume = 0  # ✅ Reset total_volume after full sell
    cancel_all_orders()
    reset_balances()
    save_bot_state()        


def detect_trend():
    global ma_short, ma_long, ma_auto
    # Step 1: Fetch preliminary candles with max possible MA
    max_possible_ma = 240  # assume this is your highest possible MA
    buffer_hours = max(20, int(max_possible_ma * 0.2))
    since_timestamp = int((time.time() - ((max_possible_ma + buffer_hours) * 3600)) * 1000)

    params = {
        "pair": TRADING_PAIR,
        "duration": 3600,
        "since": since_timestamp
    }

    response = luno_request("/api/exchange/1/candles", "GET", params=params)

    if response and "candles" in response:
        candles = response["candles"]
        closes = [float(c["close"]) for c in candles if "close" in c]

        # ✅ Step 2: Auto-adjust MA based on volatility
        if ma_auto and len(closes) >= 20:
            price_changes = [abs(closes[i] - closes[i - 1]) for i in range(1, 21)]
            avg_change = sum(price_changes) / len(price_changes)
            volatility = avg_change / closes[-1]

            if volatility < 0.01:
                ma_short, ma_long = 15, 60
            elif volatility < 0.05:
                ma_short, ma_long = 30, 90
            else:
                ma_short, ma_long = 50, 200

            logging.info(f"⚙️ MA auto-adjusted → Short: {ma_short}, Long: {ma_long} (Volatility: {volatility:.4f})")

        # ✅ Step 3: Now check based on updated ma_long
        if len(closes) < ma_long:
            reason = "auto MA" if ma_auto else "manual MA"
            logging.warning(
                f"⚠️ Insufficient data ({len(closes)} candles). Required: {ma_long}. Skipping trend detection ({reason})."
            )
            return "unknown"

        # ✅ Step 4: Compute MA
        short_ma = sum(closes[-ma_short:]) / ma_short
        long_ma = sum(closes[-ma_long:]) / ma_long

        if short_ma > long_ma:
            logging.info(f"[Bullish] {ma_short} EMA: {short_ma:.2f} > {ma_long} EMA: {long_ma:.2f}")
            return "bullish"
        else:
            logging.info(f"[Bearish] {ma_short} EMA: {short_ma:.2f} < {ma_long} EMA: {long_ma:.2f}")
            return "bearish"

    logging.warning("❌ Market trend unknown (API error or insufficient data).")
    return "unknown"


def fetch_balances():
    """Fetch current account balances and only include available balances."""
    global quote_balance, base_balance
    endpoint = "/api/1/balance"
    balances_data = luno_request(endpoint)
    if balances_data and "balance" in balances_data:
        for item in balances_data["balance"]:
            if item["asset"] == BASE_CURRENCY:
                base_balance = max(0, float(item["balance"]) - float(item["reserved"]))
            elif item["asset"] == QUOTE_CURRENCY:
                quote_balance = max(0, float(item["balance"]) - float(item["reserved"]))
        logging.info(f"Available Balances: {BASE_CURRENCY}={base_balance:.4f}, {QUOTE_CURRENCY}={quote_balance:.2f}")
    else:
        logging.error("Failed to fetch balances.")

def reset_balances():
    """Reset the trading state variables after sell failure or cancellation."""
    global total_buy_amount, total_volume, avg_buy_price
    total_buy_amount = 0.0
    total_volume = 0.0
    avg_buy_price = None
    logging.info("Balances and trading state reset.")

def adjust_profit_target_by_volatility(volatility):
    """
    Automatically adjust profit_target_percentage based on volatility level.
    Returns adjusted profit percentage.
    """
    if volatility < 0.005:
        return 0.5
    elif volatility < 0.01:
        return 1.0
    elif volatility < 0.02:
        return 1.5
    elif volatility < 0.05:
        return 2.0
    else:
        return 2.5



def cancel_all_orders():
    """Cancel all pending orders on Luno."""
    endpoint = "/api/1/listorders"
    response = luno_request(endpoint, method="GET")

    if response and "orders" in response:
        for order in response["orders"]:
            if order["state"] == "PENDING" and order["type"] == "BID":
                cancel_endpoint = "/api/1/stoporder"
                cancel_params = {"order_id": order["order_id"]}
                cancel_response = luno_request(cancel_endpoint, method="POST", data=cancel_params)
                
                if cancel_response:
                    logging.info(f"Successfully canceled order {order['order_id']}.")
                else:
                    logging.error(f"Failed to cancel order {order['order_id']}.")
    else:
        logging.warning("No pending orders to cancel or failed to fetch orders.")


def calculate_pending_sell_value() -> float:
    """Calculate the total quote currency tied up in pending sell orders."""
    total_value = 0.0
    try:
        params = {"pair": TRADING_PAIR}
        response = luno_request("/api/1/listorders", method="GET", params=params)

        if response and "orders" in response:
            for order in response["orders"]:
                if order.get("state") != "PENDING" or order.get("type") != "ASK":
                    continue

                price = float(order.get("limit_price") or order.get("price") or 0.0)
                limit_volume = float(order.get("limit_volume") or order.get("volume") or 0.0)
                filled_volume = float(order.get("base") or 0.0)
                remaining_volume = max(limit_volume - filled_volume, 0.0)

                total_value += remaining_volume * price

    except Exception as error:
        logging.error(f"❌ Failed to calculate pending sell value: {error}")

    return total_value


def get_total_committed_quote():
    """Return the total quote committed (buys + pending sells) and pending sell value."""
    global total_buy_amount

    pending_sell_value = calculate_pending_sell_value()
    committed_quote = total_buy_amount + pending_sell_value
    return committed_quote, pending_sell_value


def fetch_current_fees():
    """
    Fetches the latest maker and taker fees from Luno API using the trading pair.
    Falls back to loaded trade_fee_percentage from DB if API fails.
    """
    global maker_fee_percentage, taker_fee_percentage, trade_fee_percentage

    endpoint = "/api/1/fee_info"
    params = {"pair": TRADING_PAIR}

    response = luno_request(endpoint, method="GET", params=params)

    if response and "maker_fee" in response and "taker_fee" in response:
        try:
            maker_fee_percentage = float(response["maker_fee"]) * 100
            taker_fee_percentage = float(response["taker_fee"]) * 100
            logging.info(f"✅ Fetched fees: Maker {maker_fee_percentage:.2f}%, Taker {taker_fee_percentage:.2f}%")
        except Exception as e:
            logging.error(f"❌ Error parsing fee data: {e}. Using fallback trade_fee_percentage {trade_fee_percentage:.2f}%.")
            maker_fee_percentage = trade_fee_percentage
            taker_fee_percentage = trade_fee_percentage
    else:
        logging.warning("⚠️ Failed to fetch fees from API. Using fallback trade_fee_percentage from database.")
        maker_fee_percentage = trade_fee_percentage
        taker_fee_percentage = trade_fee_percentage



def apply_trade_fee(amount, side="BUY"):
    """
    Applies the appropriate trading fee to the amount.
    - side: "BUY" uses taker_fee_percentage
    - side: "SELL" uses maker_fee_percentage
    """
    global taker_fee_percentage, maker_fee_percentage

    if side.upper() == "BUY":
        fee_percentage = taker_fee_percentage
    elif side.upper() == "SELL":
        fee_percentage = maker_fee_percentage
    else:
        logging.warning(f"⚠️ Unknown trade side '{side}' in apply_trade_fee(). Defaulting to taker fee.")
        fee_percentage = taker_fee_percentage

    net_amount = amount * (1 - fee_percentage / 100)
    return net_amount


def place_buy_order(spend_amount, price):
    global base_balance, quote_balance, total_buy_amount, total_volume, avg_buy_price,price_decimal,volume_decimal,price_int,volume_int

    volume = round(apply_trade_fee(spend_amount, side="BUY") / price, volume_decimal)

    if price_int:
       rounded_price = int(price)
    else:
       rounded_price = round(price, price_decimal)

    # rounded_price = round(price, price_decimal)
    #rounded_volume = round(volume, volume_decimal)
    if volume_int:
        rounded_volume = int(volume)
    else:
        rounded_volume = round(volume, volume_decimal)


    if volume <= 0:
        logging.error(f"Invalid volume calculated for buy order. Volume: {volume}")
        return None

    adjusted_spend_amount = volume * price
    endpoint = "/api/1/postorder"
    data = {
        "pair": TRADING_PAIR,
        "type": "BUY",
        "volume": str(rounded_volume) if volume_int else f"{rounded_volume:.{volume_decimal}f}",
        "price": str(rounded_price) if price_int else f"{rounded_price:.{price_decimal}f}",
    }

    response = luno_request(endpoint, method="POST", data=data)
    if response and "order_id" in response:
        order_id = response["order_id"]
        logging.info(f"Buy order successful: {volume:.4f} {BASE_CURRENCY} at {price:.2f} MYR. Order ID: {order_id}")

        # Update balances and totals
        quote_balance -= adjusted_spend_amount
        base_balance += volume
        total_buy_amount += adjusted_spend_amount
        total_volume += volume
       # def log_trade_to_db(trade_type, volume, price, quote_spent, profit_amount,order_id):
        avg_buy_price = total_buy_amount / total_volume
        

        return order_id

    logging.error(f"Failed to place buy order. Response: {response}")
    return None


async def handle_stop_loss():
    global base_balance, total_buy_amount, total_volume, avg_buy_price,trade_fee_percentage,price_decimal,volume_decimal,profit
    if total_volume <= 0:
        logging.warning("Stop-loss triggered, but no volume to sell.")
        return False

    breakeven_price = (total_buy_amount / total_volume) / (1 - trade_fee_percentage / 100)
    breakeven_price = round(breakeven_price, price_decimal)
    sell_order_id = place_sell_order(volume=total_volume, price=breakeven_price)
   
    total_myr = apply_trade_fee(total_volume * breakeven_price,side="SELL")
    pnl = total_myr - total_buy_amount
    profit += pnl

    if sell_order_id:
        logging.info(f"✅ Stop-loss executed at {breakeven_price:.2f} {BASE_CURRENCY}")
        log_trade_to_db("STOP_LOSS", total_volume, breakeven_price, pnl, profit,sell_order_id)
        await send_telegram_message(
            f"🚨 Stop-Loss Executed:\nVolume: {total_volume:.4f} {BASE_CURRENCY}\nPrice: {breakeven_price:.2f} {QUOTE_CURRENCY} Profit:{pnl} Total:{profit}"
        )
        cancel_all_orders()
        reset_balances()
        save_bot_state()
        return True
    else:
        logging.error("❌ Stop-loss sell failed.")
        return False


import time

def fetch_recent_candles(min_required=50, limit=200, interval="1h"):
    """Fetch recent candle data for ATR calculation with auto-retry if not enough data is returned."""
    endpoint = "/api/exchange/1/candles"
    since_timestamp = int((time.time() - (limit * 3600)) * 1000)  # Fetch last `limit` hours

    params = {
        "pair": TRADING_PAIR,
        "duration": 3600,  # 1-hour candles
        "since": since_timestamp
    }

    response = luno_request(endpoint, "GET", params=params)

    if response and "candles" in response:
        candles = response["candles"]
        candle_count = len(candles)

        # ✅ Retry fetching if data is insufficient
        if candle_count < min_required:
            logging.warning(f"⚠️ Not enough candle data returned ({candle_count}). Retrying...")
            time.sleep(5)  # ✅ Small delay before retrying
            return fetch_recent_candles(min_required, limit=limit + 50)  # ✅ Increase limit & retry

        return candles  # ✅ Return valid candles

    logging.error("❌ Failed to fetch recent candles.")
    return None  # ✅ Return None if data is missing

async def place_initial_buy(price):
    global total_volume, avg_buy_price, total_buy_amount, first_trade_executed, volume_decimal, quote_balance,maker_fee_percentage,taker_fee_percentage

    buy_amount = buy_limit

    # 💸 Check if there is enough quote balance before placing the initial buy
    if quote_balance < buy_amount:
        logging.warning(f"💸 Skipping initial buy: Not enough {QUOTE_CURRENCY}. Required: {buy_amount}, Available: {quote_balance}")
        await send_telegram_message(
            f"💸 Not enough balance to perform initial buy.\nRequired: {buy_amount} {QUOTE_CURRENCY}, Available: {quote_balance} {QUOTE_CURRENCY}"
        )
        return

    # ✅ Place the buy order
    order_id = place_buy_order(buy_amount, price)
    if order_id:
        # Calculate how much volume we got after fee and at current price
        volume = round(apply_trade_fee(buy_amount, side="BUY") / price, volume_decimal)
        adjusted_spend_amount = volume * price

        # Update global tracking variables
        # total_volume += volume
        # total_buy_amount += adjusted_spend_amount
        avg_buy_price = adjusted_spend_amount / total_volume
        first_trade_executed = True

        # Log and notify
        log_trade_to_db("BUY", volume, price, adjusted_spend_amount, 0, order_id)
        logging.info(f"[Initial Buy] Bought {volume:.4f} at {price:.2f} MYR. Total: {adjusted_spend_amount:.2f} MYR.maker_fee: {maker_fee_percentage:.2f}%, taker_fee: {taker_fee_percentage:.2f}%")
        await send_telegram_message(
            f"[Initial Buy] Bought {volume:.4f} at {price:.2f} MYR\nTotal Spent: {adjusted_spend_amount:.2f} MYR\nNew Avg Price: {avg_buy_price:.2f} MYR maker_fee: {maker_fee_percentage:.2f}%, taker_fee: {taker_fee_percentage:.2f}%"
        )

        # Save updated bot state
        save_bot_state()

def get_available_balance(asset):
    """
    Fetch the available balance for a specific asset.
    :param asset: The asset symbol (e.g., 'Tokens').
    :return: The available balance for the asset.
    """
    endpoint = "/api/1/balance"
    response = luno_request(endpoint, method="GET")

    if response and "balance" in response:
        for balance_info in response["balance"]:
            if balance_info["asset"] == asset:
                available = float(balance_info["balance"]) - float(balance_info["reserved"])
                logging.info(f"Available balance for {asset}: {available:.8f}")
                return available

    logging.error(f"Failed to fetch balance for {asset}. Response: {response}")
    return 0.0  # Return 0 if unable to fetch balance


def place_sell_order(volume, price):
    global base_balance, quote_balance, total_buy_amount, total_volume, avg_buy_price,volume_decimal,price_decimal,volume_int,price_int
    logging.info("Place Sell Order Started")
    # Adjust volume to the nearest multiple of 0.0001
    # volume = round(volume, 4)
    #rounded_price = round(price, price_decimal)
    if total_volume == 0:
        logging.warning("❌ No volume to sell. Skipping sell order.")
        return None
    
    adjusted_price = apply_trade_fee(price, side="SELL")
    rounded_price = int(adjusted_price) if price_int else round(adjusted_price, price_decimal)
    # rounded_price = int(price) if price_int else round(price, price_decimal)
    rounded_volume = int(volume) if volume_int else round(volume, volume_decimal)
    if volume < min_amount_sell:
        logging.warning("Sell volume is less than the minimum increment of 0.0001. Skipping sell.")
        cancel_all_orders()
        reset_balances()
        return None

    while volume >= min_amount_sell:
        rounded_volume = int(volume) if volume_int else round(volume, volume_decimal)
        rounded_price = int(price) if price_int else round(price, price_decimal)
        logging.info(f"Attempting to sell {rounded_volume:.4f} {BASE_CURRENCY} at {rounded_price:.8f} {QUOTE_CURRENCY}.")
        endpoint = "/api/1/postorder"
        data = {
            "pair": TRADING_PAIR,
            "type": "SELL",
            "volume": f"{rounded_volume:.{0 if volume_int else volume_decimal}f}",
            "price": f"{rounded_price:.{0 if price_int else price_decimal}f}",
        }

        response = luno_request(endpoint, method="POST", data=data)

        if response and "order_id" in response:
            order_id = response["order_id"]
            base_balance =0.0
            fetch_balances()
            # total_buy_amount = 0.0
            # total_volume = 0.0
            # avg_buy_price = None

            return order_id

        # Handle insufficient funds or other errors
        if response and response.get("error_code") == "ErrInsufficientFunds":
            logging.warning(f"Insufficient funds for volume {rounded_volume:.4f}. Reducing volume by 0.0001 and retrying.")
        else:
            logging.error(f"Sell order failed with response: {response}. Reducing volume by 0.0001 and retrying.")

        # Reduce volume by 0.0001 and retry
        volume = round(volume - DEDUCT_VALUE, volume_decimal)
 

    logging.error(f"Sell order failed after reducing volume to less than {DEDUCT_VALUE}. Skipping sell.")
    cancel_all_orders()
    reset_balances()
    return None

async def run_grid_bot():
    global avg_buy_price, total_volume, total_buy_amount, stop_loss_triggered, first_trade_executed, quote_balance,base_balance ,profit,enable_atr_stop_loss,price_decimal,volume_decimal,enable_atr_stop_loss_db
    global profit_target_auto,profit_target_percentage,maker_fee_percentage,taker_fee_percentage,trade_fee_percentage,stop_loss_percentage,drop_percentage, buy_limit, min_amount_sell

    fetch_balances()
    price = fetch_current_price()
    candles = fetch_recent_candles()

    if profit_target_auto:
        volatility = get_recent_volatility()
        profit_target_percentage = adjust_profit_target_by_volatility(volatility)
        logging.info(f"⚙️ [Grid] Profit target auto-adjusted → {profit_target_percentage:.2f}% (Volatility: {volatility:.4f})")



    if total_volume == 0:
        avg_buy_price = None
        first_trade_executed = False
        logging.info("📥 No active buy position. Resetting avg_buy_price and first_trade_executed.")

    if not price or not candles:
        logging.warning("⛔ Missing price or candle data. Skipping...")
        return
    
    if avg_buy_price:
       logging.info(f"[N] AVG Buy Price:{avg_buy_price:.2f} ")
    
    # 1️⃣ First Buy if avg_buy_price not set
    if avg_buy_price is None:
        avg_buy_price = price
        first_trade_executed = False
        await place_initial_buy(price)  # ⬅️ You must define this if not yet
        logging.info(f"[N] First buy executed at {price:.2f}. Initializing avg_buy_price.Maker Fee:{maker_fee_percentage:.2f}% Taker Fee:{taker_fee_percentage:.2f}% Target Profit Percentage:{profit_target_percentage:.2f}%")
        await send_telegram_message(f"[N] First Buy executed at {price:.2f} MYR.")
        return  # Exit cycle until buy is settled

    # 2️⃣ ATR Calculation after first buy
    atr = calculate_atr(candles)
    if atr:
        if atr / price > 0.015:
            stop_loss_multiplier = 2.5
        else:
            stop_loss_multiplier = 1.5

        if avg_buy_price and first_trade_executed:
            atr_stop_loss = avg_buy_price - (atr * stop_loss_multiplier)
            atr_stop_loss = round(atr_stop_loss, price_decimal)
            logging.info(f"📉 ATR Stop-Loss: {atr_stop_loss:.2f} MYR (Multiplier: {stop_loss_multiplier})")
            
            # ✅ Dynamic override based on market condition
            volatility_ratio = atr / price
            enable_atr_stop_loss_dynamic = volatility_ratio >= 0.01  # e.g., ATR > 1% of price
            # ✅ Final decision: combine both logic
            enable_atr_stop_loss = enable_atr_stop_loss_db and enable_atr_stop_loss_dynamic
            logging.info(f"🔁 ATR Decision: DB Enabled={enable_atr_stop_loss_db}, Volatility={volatility_ratio:.4f} → Final={enable_atr_stop_loss}")

            if enable_atr_stop_loss and price < atr_stop_loss:
                stop_loss_triggered = True
                logging.warning(f"[N] ATR STOP-LOSS TRIGGERED! Price: {price:.2f} < {atr_stop_loss:.2f}")
                await send_telegram_message(f"[N] ATR STOP-LOSS Triggered at {price:.2f}")

                if total_volume > min_amount_sell:
                    await handle_stop_loss()
                    update_last_atr_triggered(pair_id)
                # ✅ Reset state after stop loss so bot can resume fresh
                reset_balances()
                return
        else:
            logging.info("📉 ATR Stop-Loss not enforced yet. Waiting for the first trade.")

    else:
        logging.warning("⚠️ Could not calculate ATR. Skipping stop-loss.")

    # 3️⃣ Normal Grid Buy/Sell Logic Goes Here
        # Stop-loss logic: Trigger when price drops below stop-loss threshold
    if avg_buy_price and price < avg_buy_price * (1 - stop_loss_percentage / 100):
        stop_loss_triggered = True
        
        logging.warning(f"[N]STOP-LOSS TRIGGERED: Price dropped to {price:.2f} MYR.")
        await send_telegram_message(f"[N]STOP-LOSS TRIGGERED: Price dropped to {price:.2f} MYR.")
        if total_volume > min_amount_sell:
            executed = await handle_stop_loss()
            if executed:
                stop_loss_triggered = False
        return  # Do not sell immediately, wait for breakeven

        # Buy logic
    if avg_buy_price is None or (price < avg_buy_price * (1 - drop_percentage / 100)):
        spend_amount = buy_limit
        committed_quote, pending_sell_value = get_total_committed_quote()
        if committed_quote + spend_amount <= TOTAL_BUY_LIMIT:

            if quote_balance < spend_amount:
                logging.warning(f"💸 Skipping buy: Not enough {QUOTE_CURRENCY}. Required: {spend_amount}, Available: {quote_balance}")
                await send_telegram_message(f"💸 Not enough balance to buy. Required: {spend_amount}, Available: {quote_balance}")
            else:
                order_id = place_buy_order(spend_amount, price)
                if order_id:
                    first_trade_executed = True
                    save_bot_state()
                    avg_buy_price = calculate_avg_buy_price()
                    stop_loss_price = avg_buy_price * (1 - stop_loss_percentage / 100)
                    target_price = avg_buy_price * (1 + profit_target_percentage / 100)
                    volume = round(apply_trade_fee(spend_amount, side="BUY") / price, volume_decimal)
                    adjusted_spend_amount = volume * price
                    log_trade_to_db("BUY", volume, price, adjusted_spend_amount, 0, order_id)
                    logging.info(f"[N] BUY: Spent {adjusted_spend_amount:.2f} MYR at {price:.2f} MYR. stop_loss_price: {stop_loss_price:.2f} MYR, target_price: {target_price:.2f} MYR stop_loss_percentage: {stop_loss_percentage:.2f}% profit_target_percentage: {profit_target_percentage:.2f}% taker_fee_percentage: {taker_fee_percentage:.2f}%")
                    await send_telegram_message(f"[N] BUY: Spent {adjusted_spend_amount:.2f} MYR at {price:.2f} MYR.stop_loss_price: {stop_loss_price:.2f} MYR, target_price: {target_price:.2f} MYR stop_loss_percentage: {stop_loss_percentage:.2f}% profit_target_percentage: {profit_target_percentage:.2f}% taker_fee_percentage: {taker_fee_percentage:.2f}%")

        else:
            remaining_quota = max(TOTAL_BUY_LIMIT - committed_quote, 0.0)
            logging.info(
                f"[Skip Buying] Max Buy Quota Reach. Max Quote:{TOTAL_BUY_LIMIT} "
                f"Remaining Quote Balance:{remaining_quota} Total Buy Amount:{total_buy_amount} "
                f"Pending Sell Value:{pending_sell_value}"
            )
            await send_telegram_message(
                f"[Skip Buying] Max Buy Quota Reach. Max Quote:{TOTAL_BUY_LIMIT} "
                f"Remaining Quote Balance:{remaining_quota} Total Buy Amount:{total_buy_amount} "
                f"Pending Sell Value:{pending_sell_value}"
            )
                
    if avg_buy_price and price >= avg_buy_price * (1 + profit_target_percentage / 100):
        if total_volume <= min_amount_sell:
            logging.warning("[N] No volume available to sell.")
            cancel_all_orders()
            reset_balances()
            return
        order_id = place_sell_order(total_volume, price)
        if order_id: 
            total_myr = apply_trade_fee(total_volume * price,side="SELL")
            profit += total_myr - (avg_buy_price * total_volume)
            myprofit=total_myr - (avg_buy_price * total_volume)
            quote_balance += total_myr
            # avg_buy_price = None
            stop_loss_triggered = False  # Reset stop-loss
            log_trade_to_db("SELL", total_volume, price, 0, myprofit,order_id)
            logging.info(f"[N] SELL: Sold {total_volume:.4f} {TRADING_PAIR} at {price:.2f} MYR. Profit: {myprofit:.2f} MYR. Total Profit: {profit:.2f} MYR. Taker Fee:{taker_fee_percentage:.2f}% Target Profit Percentage:{profit_target_percentage:.2f}%")
            await send_telegram_message(f"[N] SELL: Sold {total_volume:.4f} {TRADING_PAIR} at {price:.2f} MYR. Profit: {myprofit:.2f} MYR.Total Profit: {profit:.2f} MYR.Taker Fee:{taker_fee_percentage:.2f}% Target Profit Percentage:{profit_target_percentage:.2f}%")
            update_total_profit(myprofit)
            reset_balances()
            save_bot_state()

async def resume_bot(update: Update, context):
    global is_paused
    if not is_paused:
        await update.message.reply_text("Bot is already running.")
    else:
        is_paused = False
        await update.message.reply_text("Bot resumed.")

async def run_reverse_grid_bot():
    """Execute sell/buy trades based on reverse grid logic with stop-loss handling."""
    global base_balance, quote_balance, avg_buy_price, profit, stop_loss_triggered, total_volume, total_buy_amount,first_trade_executed,price_decimal,volume_decimal,enable_atr_stop_loss
    global profit_target_auto,profit_target_percentage,maker_fee_percentage,taker_fee_percentage,trade_fee_percentage,stop_loss_percentage,drop_percentage, buy_limit, min_amount_sell
    try:
        fetch_balances()
        price = fetch_current_price()
            
        if profit_target_auto:
            volatility = get_recent_volatility()
            profit_target_percentage = adjust_profit_target_by_volatility(volatility)
            logging.info(f"⚙️ [Grid] Profit target auto-adjusted → {profit_target_percentage:.2f}% (Volatility: {volatility:.4f})")


        candles = fetch_recent_candles()  # Fetch recent price data
        atr = calculate_atr(candles)  # Calculate ATR

        if price is None or atr is None:
            logging.error("❌ Failed to fetch price or ATR. Skipping trade cycle.")
            return

        if total_volume == 0 and avg_buy_price is None:
            avg_buy_price = price
            first_trade_executed = False
            logging.info(f"[R] Starting fresh: avg_buy_price initialized to {avg_buy_price:.2f} Maker fee:{maker_fee_percentage:.2f}% Taker fee:{taker_fee_percentage:.2f}% Target Profit Percentage:{profit_target_percentage:.2f}%")
            await send_telegram_message(f"[R] Reverse Grid Bot initialized with price {avg_buy_price:.2f} Maker fee:{maker_fee_percentage:.2f}% Taker fee:{taker_fee_percentage:.2f}% Target Profit Percentage:{profit_target_percentage:.2f}%")
            return  # ❗ prevent stop-loss logic from triggering

        # ✅ Initialize avg_buy_price if None, but DO NOT trigger stop-loss at startup
        if total_volume > 0 and avg_buy_price is None:
            avg_buy_price = price
            first_trade_executed = True
            logging.info(f"[R] Initialized avg_buy_price to {avg_buy_price:.2f} MYR.Maker Fee:{maker_fee_percentage:.2f}% Taker Fee:{taker_fee_percentage:.2f}% Target Profit Percentage:{profit_target_percentage:.2f}%")
            await send_telegram_message(f"[R] Reverse Grid Bot Started. Setting Initial Buy Price: {avg_buy_price:.2f} MYR.Maker Fee:{maker_fee_percentage:.2f}% Taker Fee:{taker_fee_percentage:.2f}% Target Profit Percentage:{profit_target_percentage:.2f}%")
            return  # ✅ Exit to avoid ATR stop-loss triggering before trades start

        # ✅ Automatically Adjust Stop-Loss Multiplier Based on Market Volatility
        # if atr / price > 0.02:  # High volatility (ATR > 2% of price)
        #     stop_loss_multiplier = 3.0
        # elif atr / price > 0.01:  # Moderate volatility (ATR between 1%-2%)
        #     stop_loss_multiplier = 2.0
        # else:  # Low volatility (ATR < 1%)
        #     stop_loss_multiplier = 1.5

        if atr / price > 0.015:
           stop_loss_multiplier = 2.5
        else:
           stop_loss_multiplier = 1.5

        # ✅ ATR Stop-Loss should only be enforced if the bot has executed a trade
        if first_trade_executed:
            atr_stop_loss = avg_buy_price - (atr * stop_loss_multiplier)
            atr_stop_loss = round(atr_stop_loss, price_decimal)
            logging.info(f"📉 ATR Stop-Loss: {atr_stop_loss:.2f} MYR (Multiplier: {stop_loss_multiplier})")
            
            # ✅ Dynamic override based on market condition
            volatility_ratio = atr / price
            enable_atr_stop_loss_dynamic = volatility_ratio >= 0.01  # e.g., ATR > 1% of price
            # ✅ Final decision: combine both logic
            enable_atr_stop_loss = enable_atr_stop_loss_db and enable_atr_stop_loss_dynamic
            logging.info(f"🔁 ATR Decision: DB Enabled={enable_atr_stop_loss_db}, Volatility={volatility_ratio:.4f} → Final={enable_atr_stop_loss}")
            

            if enable_atr_stop_loss and price > atr_stop_loss:
                stop_loss_triggered = True
                logging.warning(f"[R] ATR STOP-LOSS TRIGGERED! Price rose to {price:.2f} MYR.")
                await send_telegram_message(f"[R] ATR STOP-LOSS TRIGGERED! Selling all {TRADING_PAIR}.")
                if total_volume > min_amount_sell:
                    executed = await handle_stop_loss()
                    update_last_atr_triggered(pair_id)
                    if executed:
                     stop_loss_triggered = False
                return
        else:
            logging.info("📌 ATR Stop-Loss not enforced yet. Waiting for the first trade.")


        # ✅ Stop-Loss Logic: If price rises too much, exit trade
        if price > avg_buy_price * (1 + stop_loss_percentage / 100):
            stop_loss_triggered = True
            logging.warning(f"[R] STOP-LOSS TRIGGERED! Price rose to {price:.2f} MYR.")
            await send_telegram_message(f"[R] STOP-LOSS TRIGGERED! Price rose to {price:.2f} MYR. Selling all {TRADING_PAIR}.")
            if total_volume > min_amount_sell:
                executed = await handle_stop_loss()
                if executed:
                   stop_loss_triggered = False
            return


        # ✅ Sell Logic: Sell when price rises to resistance
        if price > avg_buy_price * (1 + drop_percentage / 100):
            logging.info(f"Sell condition is meet")
            logging.info(f"[R][Sell] avg_buy_price: {avg_buy_price:.4f}, price: {price:.4f} Target Sell:{avg_buy_price * (1 + drop_percentage / 100):.4f}")

        if price > avg_buy_price * (1 + drop_percentage / 100):
            sell_amount = total_volume  # ✅ Sell only the tracked volume
            if sell_amount > min_amount_sell:
                order_id = place_sell_order(sell_amount, price)
                if order_id:
                    
                    total_myr_received = apply_trade_fee(sell_amount * price,side="SELL")  # ✅ Deduct trade fee on SELL
                    profit += total_myr_received - (avg_buy_price * sell_amount)  # ✅ Adjust profit calculation
                    myprofit=total_myr_received - (avg_buy_price * sell_amount) 
                    update_total_profit(myprofit)
                    log_trade_to_db("SELL", sell_amount, price, 0, myprofit,order_id)
                    logging.info(f"[R] SELL: {sell_amount:.4f} {TRADING_PAIR} at {price:.2f} MYR. Profit: {myprofit:.2f} MYR. Total Profit: {profit:.2f} MYR.Maker Fee:{maker_fee_percentage:.2f}% Target Profit Percentage:{profit_target_percentage:.2f}%")
                    await send_telegram_message(f"[R] SELL: {sell_amount:.4f} {TRADING_PAIR} at {price:.2f} MYR. Profit: {myprofit:.2f} MYR.Total Profit: {profit:.2f} MYR.Maker Fee:{maker_fee_percentage:.2f}% Target Profit Percentage:{profit_target_percentage:.2f}%")
                    reset_balances()
                    avg_buy_price = price
                    save_bot_state()
                    

    # ✅ Buy-Back Logic: Buy when price drops below resistance
        if avg_buy_price is not None and price <= avg_buy_price * (1 - profit_target_percentage / 100):
            logging.info(f"[R] Buy condition is meet")
            logging.info(f"[R][Buy] avg_buy_price: {avg_buy_price:.4f}, price: {price:.4f} Target Buy:{avg_buy_price * (1 - profit_target_percentage / 100):.4f}")
    
        if avg_buy_price is not None and price <= avg_buy_price * (1 - profit_target_percentage / 100):
            buy_amount = buy_limit
            committed_quote, pending_sell_value = get_total_committed_quote()
            if committed_quote + buy_amount > TOTAL_BUY_LIMIT:
                remaining_quota = max(TOTAL_BUY_LIMIT - committed_quote, 0.0)
                logging.warning(
                    "❌ Reverse Grid Bot: Total buy amount limit reached. "
                    f"Remaining Quote Balance:{remaining_quota} Pending Sell Value:{pending_sell_value}"
                )
                await send_telegram_message(
                    "❌ Reverse Grid Bot: Buy limit reached. "
                    f"Remaining Quote Balance:{remaining_quota} Pending Sell Value:{pending_sell_value}"
                )
                return

            if quote_balance < buy_amount:
                logging.warning(f"💸 Skipping buy: Not enough {QUOTE_CURRENCY}. Required: {buy_amount}, Available: {quote_balance}")
                await send_telegram_message(f"💸 Not enough balance to buy. Required: {buy_amount}, Available: {quote_balance}")
            else:
                order_id = place_buy_order(buy_amount, price)
                if order_id:
                    first_trade_executed = True
                    save_bot_state()
                    volume = round(apply_trade_fee(buy_amount, side="BUY") / price, volume_decimal)
                    adjusted_spend_amount = volume * price
                    avg_buy_price = price
                    stop_loss_price = avg_buy_price * (1 - stop_loss_percentage / 100)
                    target_price = avg_buy_price * (1 + profit_target_percentage / 100)
                    log_trade_to_db("BUY", volume, price, buy_amount, 0, order_id)
                    logging.info(f"[R] BUY: Spent {adjusted_spend_amount:.2f} MYR at {price:.2f} MYR. stop_loss_price: {stop_loss_price:.2f} MYR, target_price: {target_price:.2f} MYR ,taker_fee_percentage:{taker_fee_percentage:.2f}%, Target Profit Percentage:{profit_target_percentage:.2f}%")
                    await send_telegram_message(f"[R] BUY: Spent {adjusted_spend_amount:.2f} at {price:.2f}. Target: {target_price:.2f} stop_loss_price: {stop_loss_price:.2f} MYR ,taker_fee_percentage:{taker_fee_percentage:.2f}%, Target Profit Percentage:{profit_target_percentage:.2f}%")
                    
    
    except Exception as e:
        logging.error(f"❌ Reverse Grid Bot Error: {str(e)}", exc_info=True)
        await send_telegram_message(f"❌ Reverse Grid Bot encountered an error:\n{str(e)}")

    await asyncio.sleep(60)


async def status(update: Update, context):
    """Send a Telegram message with the bot's current status."""
    global total_volume, profit, avg_buy_price

    price = fetch_current_price()
    trend = detect_trend()

    # ✅ Ensure values are available before sending
    price_text = f"{price:.2f} MYR" if price else "N/A"
    trend_text = trend.upper() if trend else "UNKNOWN"
    profit_text = f"{profit:.2f} MYR"
    volume_text = f"{total_volume:.4f} {BASE_CURRENCY}"

    # ✅ Format message
    status_message = (
        f"📊 *Bot Status Update*\n"
        f"💰 *Total Profit:* `{profit_text}`\n"
        f"📉📈 *Market Trend:* `{trend_text}`\n"
        f"💵 *Current Price:* `{price_text}`\n"
        f"📊 *Total Trading Volume:* `{volume_text}`\n"
    )

    await update.message.reply_text(status_message)


async def send_telegram_message(message):
    """Send a message to Telegram."""
    try:
        bot = Bot(token=TELEGRAM_BOT_TOKEN)
        await bot.send_message(chat_id=CHAT_ID, text=message)
    except Exception as e:
        logging.error(f"Error sending Telegram message: {e}")


async def run_bot():
    """
    Detect trend and execute the correct grid strategy 
    while ensuring total_volume is fully sold before resetting.
    Uses combined ATR + Trend confirmation.
    """
    global stop_bot, is_paused, is_running, total_volume, last_trend, avg_buy_price, first_trade_executed

    fetch_balances()
    reload_pair_settings()
    fetch_current_fees()
    last_trend = None  # ✅ Track last detected trend

    try:
        while not stop_bot:
            if is_paused:
                await asyncio.sleep(2)
                continue
            reload_pair_settings()
            trend = detect_trend()
            price = fetch_current_price()
            save_price_to_db(price)

            if price:
                logging.info(f"📢 Current Price: {price:.2f} MYR")

                # ✅ ATR confirmation logic
                volatility = get_recent_volatility()
                if volatility is not None and volatility < 0.003:
                    logging.warning(f"⚠️ Volatility too low ({volatility:.4f}). Skipping trade execution.")
                    await asyncio.sleep(60)
                    continue

                # ✅ Handle trend switch
                if trend != last_trend and trend in ["bullish", "bearish"]:
                    if last_trend is not None:
                        logging.info(f"🔄 Market Trend Changed: {last_trend.upper()} → {trend.upper()}")
                        await send_telegram_message(f"🔄 Market Trend Changed: {last_trend.upper()} → {trend.upper()}")

                        # ✅ Handle remaining position before switching
                        if total_volume > 0:
                            msg = "📈 Selling remaining bearish position before switching to Normal Grid." \
                                if trend == "bullish" else \
                                "🔻 Selling remaining bullish position before switching to Reverse Grid."
                            logging.info(msg)
                            await send_telegram_message(msg)
                            await close_all_positions()
                            total_volume = 0

                    # ✅ Reset state when switching trend
                    last_trend = trend
                    if total_volume == 0:
                        avg_buy_price = None
                        first_trade_executed = False

                # ✅ Strategy execution (only if ATR + trend are confirmed)
                if trend == "bullish":
                    logging.info("📈 Market is Bullish. Running Normal Grid Bot.")
                    await run_grid_bot()
                elif trend == "bearish":
                    logging.info("📉 Market is Bearish. Running Reverse Grid Bot.")
                    await run_reverse_grid_bot()
                else:
                    logging.warning("❌ Market trend uncertain. Skipping trading.")
                    await send_telegram_message("❌ Market trend uncertain. Skipping trading.")

            else:
                logging.error("❌ Failed to fetch price.")
                await send_telegram_message("❌ Failed to fetch price.")

            await asyncio.sleep(60)

    except KeyboardInterrupt:
        logging.info("Bot stopped manually.")
        await send_telegram_message("❌ Bot Stopped Manually.")
    finally:
        is_running = False



if __name__ == "__main__":
    application = Application.builder().token(TELEGRAM_BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", lambda u, c: asyncio.create_task(run_bot())))
    application.add_handler(CommandHandler("status", status))  # ✅ Add status command
    asyncio.create_task(application.run_polling())
    asyncio.run(run_bot())