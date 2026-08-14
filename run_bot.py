"""
run_bot.py — учебный торговый бот для биржи ByBit.

Идея стратегии простая: по каждой монете смотрим дисбаланс стакана.
Если покупателей сильно больше продавцов — открываем LONG,
если наоборот — SHORT. На каждую сделку сразу ставим TP и SL 0.5%.

⚠️  ЭТО ОБРАЗЕЦ ДЛЯ СТАТЬИ. Не запускайте на реальные деньги без тестов.
     Хранить API-ключи прямо в коде, как здесь, в реальном проекте НЕЛЬЗЯ.
"""

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

import openpyxl
from openpyxl import Workbook

import market_bb

# ─────────────────────── НАСТРОЙКИ (меняем здесь) ───────────────────────
API_KEY = "ВСТАВЬТЕ_КЛЮЧ"
API_SECRET = "ВСТАВЬТЕ_СЕКРЕТ"

POSITION_SIZE = 20          # размер одной позиции в USDT
ORDERBOOK_IMBALANCE = 3.5   # во сколько раз одна сторона стакана больше другой
TP_PERCENT = 0.5            # тейк-профит: движение ЦЕНЫ в %
SL_PERCENT = 0.5            # стоп-лосс:   движение ЦЕНЫ в %
EXCEL_FILE = "trades.xlsx"
# ────────────────────────────────────────────────────────────────────────


def snap(value, step):
    """
    Округлить число к шагу и вернуть аккуратную строку без «хвостов»
    вида 0.30000000000004. Используем для размера ордера и цен TP/SL.
    """
    step = Decimal(str(step))
    n = (Decimal(str(value)) / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return format(n * step, "f")


def open_excel():
    """Открыть trades.xlsx, а если его нет — создать с заголовками."""
    try:
        wb = openpyxl.load_workbook(EXCEL_FILE)
    except FileNotFoundError:
        wb = Workbook()
        ws = wb.active
        ws.append(["timestamp", "symbol", "side", "entry_price",
                   "quantity", "tp", "sl", "status", "pnl"])
        wb.save(EXCEL_FILE)
    return wb


def write_trade(symbol, side, entry_price, qty, tp, sl):
    """Записать новую сделку в Excel со статусом OPEN."""
    wb = open_excel()
    ws = wb.active
    ws.append([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), symbol, side,
               entry_price, qty, tp, sl, "OPEN", 0])
    wb.save(EXCEL_FILE)


def reconcile_closed(closed, open_symbols):
    """
    Отметить в Excel сделки, которые уже закрылись по TP/SL на бирже,
    и записать их фактический реализованный PnL.
    """
    try:
        wb = openpyxl.load_workbook(EXCEL_FILE)
    except FileNotFoundError:
        return
    ws = wb.active

    # symbol -> реализованный PnL (берём самую свежую запись по монете)
    pnl_map = {}
    for c in closed:
        pnl_map.setdefault(c["symbol"], c["pnl"])

    changed = False
    for row in ws.iter_rows(min_row=2):
        symbol, status = row[1].value, row[7].value
        if status == "OPEN" and symbol not in open_symbols:
            row[7].value = "CLOSED"
            row[8].value = pnl_map.get(symbol, 0)
            changed = True
    if changed:
        wb.save(EXCEL_FILE)
        print("[INFO] Excel: обновлены закрытые сделки")


def trade_one(coin, open_symbols):
    """Обработать одну монету: посмотреть стакан и, если есть дисбаланс, войти."""
    symbol = coin["symbol"]

    # Стакан
    ob = market_bb.get_orderbook(symbol)
    if not ob["bids"] or not ob["asks"]:
        print(f"[ERROR] {symbol}: пустой стакан")
        return

    # Объём каждой стороны = сумма количества по всем уровням
    bid_volume = sum(q for _, q in ob["bids"])
    ask_volume = sum(q for _, q in ob["asks"])
    if bid_volume == 0 or ask_volume == 0:
        return

    # Дисбаланс: во сколько раз одна сторона больше другой
    if bid_volume / ask_volume >= ORDERBOOK_IMBALANCE:
        side, imbalance = "Buy", bid_volume / ask_volume     # покупатели -> LONG
    elif ask_volume / bid_volume >= ORDERBOOK_IMBALANCE:
        side, imbalance = "Sell", ask_volume / bid_volume    # продавцы  -> SHORT
    else:
        return  # дисбаланса нет — следующая монета

    direction = "LONG" if side == "Buy" else "SHORT"
    print(f"[INFO] {symbol} imbalance: {imbalance:.2f} -> {direction}")

    # Не открываем вторую позицию по той же монете
    if symbol in open_symbols or market_bb.get_position(symbol):
        print(f"[INFO] {symbol}: позиция уже открыта, пропускаем")
        return

    # Цена входа ≈ лучшая цена нужной стороны стакана
    entry_price = ob["asks"][0][0] if side == "Buy" else ob["bids"][0][0]

    # Количество из размера позиции в USDT
    qty = snap(POSITION_SIZE / entry_price, coin["qty_step"])
    if float(qty) < coin["min_qty"]:
        print(f"[INFO] {symbol}: размер {qty} < минимума {coin['min_qty']}, пропускаем")
        return

    # TP/SL: 0.5% движения цены (не от депозита!)
    if side == "Buy":
        tp = snap(entry_price * (1 + TP_PERCENT / 100), coin["tick"])
        sl = snap(entry_price * (1 - SL_PERCENT / 100), coin["tick"])
    else:
        tp = snap(entry_price * (1 - TP_PERCENT / 100), coin["tick"])
        sl = snap(entry_price * (1 + SL_PERCENT / 100), coin["tick"])

    # Открываем позицию
    res = market_bb.post_order(symbol, side, qty, tp, sl)
    if res.get("retCode") != 0:
        print(f"[ERROR] {symbol} order rejected: {res.get('retMsg')}")
        return

    print(f"[INFO] Opened {direction} {symbol} @ {entry_price}")
    print(f"[INFO] TP: {tp} | SL: {sl}")
    open_symbols.add(symbol)

    # Записываем сделку в Excel
    try:
        write_trade(symbol, direction, entry_price, qty, tp, sl)
    except Exception as e:
        print(f"[ERROR] {symbol}: не удалось записать в Excel: {e}")


def main():
    print("[INFO] Запуск учебного бота ByBit")
    market_bb.init(API_KEY, API_SECRET)

    # ШАГ 1. Баланс
    try:
        balance = market_bb.get_wallet()
    except Exception as e:
        print(f"[ERROR] Не удалось получить баланс: {e}")
        return
    print(f"[INFO] Balance: {balance:.2f} USDT")

    # ШАГ 2. Реальный PnL при старте (реализованный + по открытым позициям)
    try:
        closed = market_bb.get_closed_pnl()
    except Exception as e:
        print(f"[ERROR] Не удалось получить историю PnL: {e}")
        closed = []
    realized = sum(c["pnl"] for c in closed)
    print(f"[INFO] Реализованный PnL (последние сделки): {realized:.2f} USDT")

    positions = market_bb.get_position()
    open_symbols = {p["symbol"] for p in positions}
    if positions:
        print(f"[INFO] Открытых позиций: {len(positions)}")
        for p in positions:
            print(f"[INFO]   {p['symbol']} {p['side']} PnL={p['pnl']:.2f} USDT")
    else:
        print("[INFO] Открытых позиций нет")

    # ШАГ 3. Обновляем Excel по сделкам, закрытым между запусками
    reconcile_closed(closed, open_symbols)

    # ШАГ 4. Достаточность баланса
    if balance < POSITION_SIZE:
        print(f"[ERROR] Недостаточно баланса: есть {balance:.2f}, нужно {POSITION_SIZE}")
        return

    # ШАГ 5. Справочник монет
    try:
        coins = market_bb.get_coins_spr()
    except Exception as e:
        print(f"[ERROR] Не удалось получить справочник монет: {e}")
        return
    print(f"[INFO] Coins loaded: {len(coins)}")

    # ШАГ 6. Торговый цикл по всем монетам
    for coin in coins:
        try:
            trade_one(coin, open_symbols)
        except Exception as e:
            # Ошибка одной монеты не должна ронять весь бот
            print(f"[ERROR] {coin['symbol']}: {e}")
            continue

    print("[INFO] Готово")


if __name__ == "__main__":
    main()
