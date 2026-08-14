"""
market_bb.py — простая обёртка над биржей ByBit (USDT-перпетуалы).

Здесь намеренно нет классов и «умного» SDK: только несколько функций,
каждая делает один запрос к бирже и возвращает результат в обычном
Python-виде (dict / list).

Работаем через официальную библиотеку pybit — она сама подписывает
запросы, поэтому нам НЕ нужно вручную считать signature и собирать headers.
"""

from pybit.unified_trading import HTTP

# Единственное «состояние» модуля — HTTP-сессия к бирже.
# Её создаёт функция init() ключами из run_bot.py.
session = None


def init(api_key, api_secret):
    """Создать сессию с биржей. Вызывается один раз при старте бота."""
    global session
    session = HTTP(api_key=api_key, api_secret=api_secret, timeout=10)


def get_wallet():
    """Доступный баланс единого счёта в USDT (float)."""
    res = session.get_wallet_balance(accountType="UNIFIED")
    info = res["result"]["list"][0]
    return float(info["totalAvailableBalance"])


def get_coins_spr():
    """
    Справочник торговых пар (только активные USDT-перпетуалы).

    Возвращает список словарей:
        symbol   — тикер, например 'BTCUSDT'
        qty_step — шаг количества (минимальный шаг размера ордера)
        min_qty  — минимальный размер ордера в монетах
        tick     — шаг цены (нужен для округления TP/SL)
    """
    res = session.get_instruments_info(category="linear", limit=1000)
    coins = []
    for it in res["result"]["list"]:
        if it["status"] != "Trading":
            continue
        if it["quoteCoin"] != "USDT":
            continue
        if it["contractType"] != "LinearPerpetual":
            continue
        coins.append({
            "symbol":   it["symbol"],
            "qty_step": float(it["lotSizeFilter"]["qtyStep"]),
            "min_qty":  float(it["lotSizeFilter"]["minOrderQty"]),
            "tick":     float(it["priceFilter"]["tickSize"]),
        })
    return coins


def get_orderbook(symbol):
    """
    Стакан по паре. Возвращает dict:
        {'bids': [[price, qty], ...], 'asks': [[price, qty], ...]}
    bids — заявки на покупку, asks — заявки на продажу.
    """
    res = session.get_orderbook(category="linear", symbol=symbol, limit=50)
    bids = [[float(p), float(q)] for p, q in res["result"]["b"]]
    asks = [[float(p), float(q)] for p, q in res["result"]["a"]]
    return {"bids": bids, "asks": asks}


def get_position(symbol=None):
    """
    Открытые позиции. Список словарей:
        symbol, side ('Buy'/'Sell'), size, avg_price, pnl (нереализованный).
    Если передан symbol — вернём только позиции по нему.
    """
    res = session.get_positions(category="linear", settleCoin="USDT")
    out = []
    for p in res["result"]["list"]:
        if float(p["size"]) == 0:
            continue
        if symbol and p["symbol"] != symbol:
            continue
        out.append({
            "symbol":    p["symbol"],
            "side":      p["side"],
            "size":      float(p["size"]),
            "avg_price": float(p["avgPrice"]),
            "pnl":       float(p["unrealisedPnl"]),
        })
    return out


def get_openorder():
    """Открытые (ещё не исполненные) ордера — список dict."""
    res = session.get_open_orders(category="linear", settleCoin="USDT")
    out = []
    for o in res["result"]["list"]:
        out.append({
            "symbol": o["symbol"],
            "side":   o["side"],
            "price":  float(o["price"] or 0),
            "qty":    float(o["qty"] or 0),
        })
    return out


def get_closed_pnl():
    """
    Недавно закрытые позиции: список {'symbol', 'pnl'} в USDT.
    Нужен, чтобы показать РЕАЛЬНУЮ статистику, а не только локальный Excel.
    ByBit отдаёт свежие записи первыми.
    """
    res = session.get_closed_pnl(category="linear", limit=100)
    return [
        {"symbol": r["symbol"], "pnl": float(r["closedPnl"])}
        for r in res["result"]["list"]
    ]


def post_order(symbol, side, qty, tp, sl):
    """
    Рыночный ордер с сразу выставленными TP и SL.

    ByBit умеет принимать takeProfit / stopLoss прямо в ордере,
    поэтому отдельные ордера на TP/SL создавать не нужно.

    side — 'Buy' (лонг) или 'Sell' (шорт).
    Возвращает ответ биржи (dict) с полями retCode / retMsg.
    """
    return session.place_order(
        category="linear",
        symbol=symbol,
        side=side,
        orderType="Market",
        qty=str(qty),
        takeProfit=str(tp),
        stopLoss=str(sl),
    )
