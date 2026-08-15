"""
local_test.py — локальная обвязка для теста edu_bot без риска для денег.

Не входит в апстрим-репозиторий: исходники (run_bot.py, market_bb.py)
остаются нетронутыми, чтобы git pull проходил чисто.

Что делает:
  * ключи берёт из .env / окружения, а не из кода;
  * умеет выбирать сеть (в market_bb.init() жёстко прописан mainnet):
        BYBIT_DEMO=1     — api-demo.bybit.com: боевые данные, виртуальные деньги
        BYBIT_TESTNET=1  — api-testnet.bybit.com: свои данные, ликвидности почти нет
  * DRY_RUN=1 (по умолчанию) — ордера НЕ отправляются, только печатаются;
  * --max-orders N — жёсткий потолок ордеров за прогон (по умолчанию 1);
  * отказывается отправлять ордера на боевом mainnet;
  * без ключей работает целиком на публичных данных: реальный стакан,
    реальный справочник пар, реальная логика trade_one() из run_bot.py.

Запуск:
    .venv/bin/python local_test.py                         # dry-run, публичные данные
    BYBIT_TESTNET=0 .venv/bin/python local_test.py --limit 100
    BYBIT_DEMO=1 DRY_RUN=0 .venv/bin/python local_test.py \
        --symbols DOGEUSDT --max-orders 1                   # живой ордер на демо-счёт
"""

import argparse
import os
import sys
import time

from pybit.unified_trading import HTTP

import market_bb
import run_bot


def load_env():
    """
    Прочитать .env рядом со скриптом (KEY=VALUE). Своего парсера хватает,
    python-dotenv как зависимость тут не нужен.
    Уже выставленные переменные окружения приоритетнее файла.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


load_env()

API_KEY = os.getenv("BYBIT_API_KEY") or ""
API_SECRET = os.getenv("BYBIT_API_SECRET") or ""
TESTNET = os.getenv("BYBIT_TESTNET", "1") not in ("0", "false", "False", "")
DEMO = os.getenv("BYBIT_DEMO", "0") not in ("0", "false", "False", "")
DRY_RUN = os.getenv("DRY_RUN", "1") not in ("0", "false", "False", "")
# Региональная площадка: com (глобальная), eu (Bybit EU), kz, nl, com.hk.
# Ключи одной площадки не работают на другой — аккаунт на bybit.eu требует tld=eu.
TLD = os.getenv("BYBIT_TLD", "com")

HAVE_KEYS = bool(API_KEY and API_SECRET)


def net_name():
    if DEMO:
        base = f"DEMO (api-demo.bybit.{TLD}, реальные данные, виртуальные деньги)"
    elif TESTNET:
        base = f"TESTNET (api-testnet.bybit.{TLD})"
    else:
        base = f"MAINNET (api.bybit.{TLD})"
    return base


def init_session():
    """
    То же, что market_bb.init(), но с выбором сети — в оригинале жёстко mainnet.
    demo=True — Demo Trading: боевые рыночные данные, виртуальные средства.
    """
    kwargs = {"api_key": API_KEY or None, "api_secret": API_SECRET or None, "timeout": 10}
    if TLD != "com":
        kwargs["tld"] = TLD
    if DEMO:
        kwargs["demo"] = True
    else:
        kwargs["testnet"] = TESTNET
    market_bb.session = HTTP(**kwargs)
    print(f"[TEST] эндпоинт: {market_bb.session.endpoint}")


def patch_order_cap(placed, max_orders, dry_run):
    """
    Единая точка контроля отправки ордеров: жёсткий потолок на количество
    и печать ответа биржи. В dry-run ордер не уходит вообще.
    Потолок нужен потому, что run_bot.main() идёт по всем ~713 парам без
    ограничения и на живых ключах наберёт позиций на десятки входов.
    """
    real = market_bb.post_order

    def wrapped(symbol, side, qty, tp, sl):
        if len(placed) >= max_orders:
            print(f"[TEST] потолок в {max_orders} ордер(ов) исчерпан — {symbol} пропущен")
            return {"retCode": -1, "retMsg": "local order cap"}

        placed.append({"symbol": symbol, "side": side, "qty": qty, "tp": tp, "sl": sl})

        if dry_run:
            print(f"[DRY-RUN] ордер НЕ отправлен: {side} {symbol} "
                  f"qty={qty} tp={tp} sl={sl}")
            return {"retCode": 0, "retMsg": "OK (dry-run)"}

        print(f"[LIVE] отправляю: {side} {symbol} qty={qty} tp={tp} sl={sl}")
        res = real(symbol, side, qty, tp, sl)
        print(f"[LIVE] ответ биржи: retCode={res.get('retCode')} retMsg={res.get('retMsg')}")
        return res

    market_bb.post_order = wrapped


def patch_for_no_keys():
    """Заглушки на приватные эндпоинты, чтобы прогнать логику без ключей."""
    market_bb.get_position = lambda symbol=None: []
    market_bb.get_wallet = lambda: 0.0
    market_bb.get_closed_pnl = lambda: []


def patch_orderbook_cache():
    """
    Кэш на один символ: и наш скан, и trade_one() внутри run_bot просят
    стакан по той же монете. Без кэша это два запроса вместо одного.
    """
    real = market_bb.get_orderbook
    cache = {}

    def cached(symbol):
        if symbol not in cache:
            cache.clear()
            cache[symbol] = real(symbol)
        return cache[symbol]

    market_bb.get_orderbook = cached


def affordable_coins(coins, position_size):
    """
    Отфильтровать пары, где минимальный ордер дороже POSITION_SIZE.
    trade_one() такие всё равно пропустит ('размер < минимума'), а запрос
    стакана по ним уже потрачен. Цены берём одним запросом на все тикеры.
    """
    res = market_bb.session.get_tickers(category="linear")
    prices = {t["symbol"]: float(t["lastPrice"])
              for t in res["result"]["list"] if t.get("lastPrice")}
    out = []
    for c in coins:
        price = prices.get(c["symbol"])
        if price and c["min_qty"] * price <= position_size:
            out.append(c)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=40,
                    help="сколько пар просканировать (по умолчанию 40 из ~713)")
    ap.add_argument("--imbalance", type=float, default=None,
                    help="переопределить ORDERBOOK_IMBALANCE")
    ap.add_argument("--pause", type=float, default=0.12,
                    help="пауза между запросами стакана, сек (rate limit)")
    ap.add_argument("--symbols", default=None,
                    help="проверять только эти пары через запятую, напр. BTCUSDT,ETHUSDT")
    ap.add_argument("--max-orders", type=int, default=1,
                    help="потолок отправленных ордеров за прогон (по умолчанию 1)")
    ap.add_argument("--affordable", action="store_true",
                    help="оставить только пары, где минимальный ордер влезает в POSITION_SIZE")
    args = ap.parse_args()

    mode = "DRY-RUN (ордера не отправляются)" if DRY_RUN else "LIVE (ордера ОТПРАВЛЯЮТСЯ)"
    print(f"[TEST] сеть: {net_name()} | режим: {mode} | "
          f"ключи: {'есть' if HAVE_KEYS else 'нет'}")

    if not DRY_RUN and not (TESTNET or DEMO):
        print("[TEST] ОТКАЗ: DRY_RUN=0 на боевом mainnet. Так тестировать нельзя — "
              "поставь BYBIT_DEMO=1 или BYBIT_TESTNET=1.")
        return 1
    if not DRY_RUN and not HAVE_KEYS:
        print("[TEST] ОТКАЗ: DRY_RUN=0 без ключей — отправлять ордер нечем.")
        return 1

    init_session()
    placed = []
    patch_order_cap(placed, args.max_orders, DRY_RUN)
    if not HAVE_KEYS:
        patch_for_no_keys()
    patch_orderbook_cache()

    # Excel — в scratch, чтобы не мусорить в репозитории
    run_bot.EXCEL_FILE = os.path.join(os.path.dirname(__file__), "trades_test.xlsx")
    if args.imbalance is not None:
        run_bot.ORDERBOOK_IMBALANCE = args.imbalance
    print(f"[TEST] порог дисбаланса: {run_bot.ORDERBOOK_IMBALANCE} | "
          f"POSITION_SIZE={run_bot.POSITION_SIZE} USDT | "
          f"TP/SL={run_bot.TP_PERCENT}/{run_bot.SL_PERCENT}%")

    if HAVE_KEYS:
        try:
            print(f"[TEST] баланс: {market_bb.get_wallet():.2f} USDT")
        except Exception as e:
            print(f"[TEST] баланс недоступен: {e}")

    coins = market_bb.get_coins_spr()
    total = len(coins)

    if args.symbols:
        wanted = {s.strip().upper() for s in args.symbols.split(",") if s.strip()}
        coins = [c for c in coins if c["symbol"] in wanted]
        missing = wanted - {c["symbol"] for c in coins}
        if missing:
            print(f"[TEST] не найдены среди активных пар: {', '.join(sorted(missing))}")

    if args.affordable:
        before = len(coins)
        coins = affordable_coins(coins, run_bot.POSITION_SIZE)
        print(f"[TEST] по минимальному размеру ордера отсеяно: {before - len(coins)}")

    subset = coins if args.symbols else coins[:args.limit]
    print(f"[TEST] пар всего: {total}, сканируем: {len(subset)} | "
          f"потолок ордеров: {args.max_orders}\n")
    if not subset:
        print("[TEST] нечего сканировать")
        return 1

    open_symbols = set()
    ratios = []
    errors = 0
    for i, coin in enumerate(subset, 1):
        try:
            ob = market_bb.get_orderbook(coin["symbol"])
            bv = sum(q for _, q in ob["bids"])
            av = sum(q for _, q in ob["asks"])
            if bv and av:
                ratios.append((max(bv, av) / min(bv, av), coin["symbol"]))
            run_bot.trade_one(coin, open_symbols)
        except Exception as e:
            errors += 1
            print(f"[ERROR] {coin['symbol']}: {e}")
        if i % 10 == 0:
            print(f"[TEST] ...просканировано {i}/{len(subset)}")
        time.sleep(args.pause)

    ratios.sort(reverse=True)
    print(f"\n[TEST] итог: сигналов {len(placed)}, ошибок {errors}")
    print("[TEST] топ-5 по дисбалансу стакана:")
    for r, s in ratios[:5]:
        mark = " <-- сигнал" if r >= run_bot.ORDERBOOK_IMBALANCE else ""
        print(f"          {s:<14} {r:.2f}{mark}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
