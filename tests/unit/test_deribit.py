"""The Deribit recorder (boards, trades, health, catalogue), without network."""

import asyncio
import json
import threading
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

import pyarrow.parquet as pq
import pytest

from data_ingest.deribit import boards, trades
from data_ingest.deribit.boards import NOT_RUNNING, SLOT_MS, BoardRecorder, BoardStore, board_table
from data_ingest.deribit.files import day_file, day_start_ms, parse_instrument, read_json
from data_ingest.deribit.service import boards_health, health_server, trades_health
from data_ingest.deribit.trades import DAY_MS, Archive, TooLarge, TradeKeeper, TradeStore, find_holes

DAY = date(2026, 12, 22)
MIDNIGHT = day_start_ms(DAY)


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


def ticker(name, ts, bid=0.01, ask=0.02):
    return {"instrument_name": name, "timestamp": ts, "best_bid_price": bid or 0.0,
            "best_bid_amount": 5.0 if bid else 0.0, "best_ask_price": ask or 0.0,
            "best_ask_amount": 7.5 if ask else 0.0, "mark_price": 0.0151, "mark_iv": 55.5,
            "underlying_price": 45201.15, "index_price": 45170.5, "open_interest": 1.6}


NAMES = ["BTC-8JAN27-55000-P", "BTC-8JAN27-55000-C", "BTC-26MAR27-20000-C"]


def full_board(slot):
    return board_table(slot, [ticker(n, slot + 100) for n in NAMES], len(NAMES))


def test_names_are_parsed_and_unknown_ones_refused():
    assert parse_instrument("BTC-8JAN27-55000-P") == (date(2027, 1, 8), 55000, False)
    assert parse_instrument("BTC-25DEC26-50000-C") == (date(2026, 12, 25), 50000, True)
    for name in ("BTC-PERPETUAL", "BTC-CS-25DEC26-50000_60000", "BTC-31XXX26-1-C"):
        with pytest.raises(ValueError):
            parse_instrument(name)


def test_a_side_without_an_order_is_null():
    row = board_table(MIDNIGHT, [ticker(NAMES[0], MIDNIGHT, bid=None)], 1).to_pylist()[0]
    assert row["bid"] is None and row["bid_size"] is None
    assert (row["ask"], row["ask_size"]) == (0.02, 7.5)


class Clock:
    def __init__(self, ms):
        self.now = ms / 1000

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


def recorder(store, clock, answers):
    """A recorder whose requests give `answers` in turn (the last for ever)."""
    async def fetch(currency):
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return len(NAMES), [ticker(n, int(clock.now * 1000)) for n in answer]

    return BoardRecorder(store, fetch=fetch, clock=clock, sleep=clock.sleep)


def sidecar(root, kind="boards", day=DAY):
    return read_json(day_file(root, kind, "BTC", day, ".json"))


def test_a_failed_board_is_retried_within_its_slot(tmp_path):
    store, slot = BoardStore(tmp_path), MIDNIGHT
    asyncio.run(recorder(store, Clock(slot), [OSError("down"), OSError("down"), NAMES]).step(slot))
    assert sidecar(tmp_path)["taken"] == 1 and sidecar(tmp_path)["missing"] == []


def test_a_board_given_up_on_is_listed_with_its_error(tmp_path):
    store, clock = BoardStore(tmp_path), Clock(MIDNIGHT)
    asyncio.run(recorder(store, clock, [NAMES]).step(MIDNIGHT))
    clock.now = MIDNIGHT / 1000 + 300
    asyncio.run(recorder(store, clock, [OSError("down")]).step(MIDNIGHT + SLOT_MS))
    assert clock.now < MIDNIGHT / 1000 + 600, "gave up before the next slot"
    assert sidecar(tmp_path)["missing"] == [["0005", "OSError: down"]]
    # The error outlives the next boards.
    clock.now = MIDNIGHT / 1000 + 600
    asyncio.run(recorder(store, clock, [NAMES]).step(MIDNIGHT + 2 * SLOT_MS))
    assert sidecar(tmp_path)["missing"] == [["0005", "OSError: down"]]
    assert (sidecar(tmp_path)["taken"], sidecar(tmp_path)["expected"]) == (2, 3)


def test_an_incomplete_board_is_asked_again_then_kept_as_partial(tmp_path):
    store = BoardStore(tmp_path)
    asyncio.run(recorder(store, Clock(MIDNIGHT), [NAMES[:1], NAMES[:2]]).step(MIDNIGHT))
    assert sidecar(tmp_path)["partial"] == [["0000", 2, 3]]


def test_slots_nobody_took_are_missing_whole_days_included(tmp_path):
    store = BoardStore(tmp_path)
    first = MIDNIGHT + 19 * 12 * SLOT_MS  # the recording starts at 19:00
    for slot in (first, first + 3 * SLOT_MS):
        store.add(slot, full_board(slot))
        store.describe(DAY, slot)
    assert sidecar(tmp_path)["missing"] == [["1905", NOT_RUNNING], ["1910", NOT_RUNNING]]

    assert store.close_days(DAY + timedelta(days=2)) == [DAY, DAY + timedelta(days=1)]
    done = sidecar(tmp_path)
    assert (done["expected"], done["taken"], len(done["missing"]), done["closed"]) == (60, 2, 58, True)
    off = sidecar(tmp_path, day=DAY + timedelta(days=1))
    assert (off["expected"], off["taken"], len(off["missing"])) == (288, 0, 288)
    assert not day_file(tmp_path, "boards", "BTC", DAY + timedelta(days=1)).exists()


def test_a_closed_day_holds_every_board_in_one_file(tmp_path):
    store = BoardStore(tmp_path)
    for slot in (MIDNIGHT, MIDNIGHT + SLOT_MS):
        store.add(slot, full_board(slot))
    store.describe(DAY, MIDNIGHT + SLOT_MS)
    store.close_days(DAY + timedelta(days=1))
    table = pq.read_table(day_file(tmp_path, "boards", "BTC", DAY))
    assert table.schema.equals(boards.SCHEMA) and table.num_rows == 6
    assert not store.open_dir(DAY).exists()
    assert store.close_days(DAY + timedelta(days=1)) == []


def test_closing_resumes_after_a_crash(tmp_path):
    store = BoardStore(tmp_path)
    store.add(MIDNIGHT, full_board(MIDNIGHT))
    store.describe(DAY, MIDNIGHT)
    part = store.part(MIDNIGHT).read_bytes()
    store.close_days(DAY + timedelta(days=1))
    # As if stopped after the packed file was written, before the rest.
    store.open_dir(DAY).mkdir(parents=True)
    store.part(MIDNIGHT).write_bytes(part)
    path = day_file(tmp_path, "boards", "BTC", DAY, ".json")
    path.write_text(json.dumps({**read_json(path), "closed": False}))
    store.close_days(DAY + timedelta(days=1))
    assert sidecar(tmp_path)["closed"] and sidecar(tmp_path)["taken"] == 1
    assert not store.open_dir(DAY).exists()


def test_the_oldest_boards_go_first_and_their_sidecars_stay(tmp_path):
    store = BoardStore(tmp_path)
    for k in range(3):
        slot = MIDNIGHT + k * DAY_MS
        store.add(slot, full_board(slot))
    store.close_days(DAY + timedelta(days=3))
    size = day_file(tmp_path, "boards", "BTC", DAY).stat().st_size
    assert store.make_room(0) == []
    assert store.make_room(2 * size + size // 2) == [DAY]
    assert sidecar(tmp_path)["taken"] == 1
    assert store.close_days(DAY + timedelta(days=3)) == [], "a removed day is not recorded as lost"


def test_the_loop_takes_the_slot_it_restarts_in(tmp_path):
    store, clock = BoardStore(tmp_path), Clock(MIDNIGHT + 120_000)

    class Enough(Exception):
        pass

    async def sleep(seconds):
        if clock.now > MIDNIGHT / 1000 + 700:
            raise Enough
        clock.now += seconds

    rec = recorder(store, clock, [NAMES])
    rec.sleep = sleep
    with pytest.raises(Enough):
        asyncio.run(rec.run())
        # 00:00 (late), 00:05, 00:10, then the wait for 00:15 ends the test
    assert {p.stem for p in store.open_dir(DAY).glob("*.parquet")} >= {"0000", "0005", "0010"}


# --- Trades -----------------------------------------------------------------

A, B = "BTC-25DEC26-50000-C", "BTC-26MAR27-20000-P"


def trade(contract, seq, ts, trade_id):
    return {"trade_seq": seq, "trade_id": str(trade_id), "timestamp": ts, "price": 0.0165, "mark_price": 0.01696105,
            "iv": 54.74, "instrument_name": contract, "index_price": 94374.0, "direction": "buy",
            "contracts": 0.1, "amount": 0.1}


class Server:
    """The two requests, over a list of trades. `hidden` ids are left out of
    the listing by time."""

    def __init__(self, stored, hidden=(), page=1000, fail=0):
        self.stored, self.hidden, self.page, self.fail, self.calls = stored, set(hidden), page, fail, 0

    def get(self, url, params, timeout):
        self.calls += 1
        if self.calls <= self.fail:
            raise trades.requests.ConnectionError("reset")
        if "instrument_name" in params:
            found = [t for t in self.stored if t["instrument_name"] == params["instrument_name"]
                     and params["start_seq"] <= t["trade_seq"] <= params["end_seq"]]
        else:
            found = [t for t in self.stored if t["trade_id"] not in self.hidden
                     and params["start_timestamp"] <= t["timestamp"] <= params["end_timestamp"]]
        found.sort(key=lambda t: (t["timestamp"], int(t["trade_id"])))
        count = min(params["count"], self.page)

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"result": {"trades": found[:count], "has_more": len(found) > count}}
        return Response()


def keeper(tmp_path, server, now=utc(2026, 12, 24, 3), **kwargs):
    archive = Archive(pause=0, session=server)
    return TradeKeeper(TradeStore(tmp_path), archive, now=lambda: now, **kwargs)


def rows(tmp_path, day):
    return pq.read_table(day_file(tmp_path, "trades", "BTC", day)).to_pylist()


def test_find_holes_across_days():
    day = [trade(A, 5, 0, 1), trade(A, 8, 0, 2), trade(B, 3, 0, 3)]
    assert find_holes(day, {A: 3}) == [(A, 4, 4), (A, 6, 7), (B, 1, 2)]
    assert find_holes(day[:1], {A: 4}) == []


def test_days_are_read_in_order_across_pages_then_nothing_is_asked(tmp_path):
    # Three trades in one millisecond, straddling the page's end.
    stored = [trade(A, n, MIDNIGHT + 1000 * min(n, 3), n) for n in range(1, 6)] + [trade(A, 6, MIDNIGHT + DAY_MS, 6)]
    server = Server(stored, page=4)
    k = keeper(tmp_path, server)
    assert k.catch_up() == 2
    assert [r["trade_seq"] for r in rows(tmp_path, DAY)] == [1, 2, 3, 4, 5]
    assert sidecar(tmp_path, "trades")["missing"] == []
    calls = server.calls
    assert k.catch_up() == 0 and server.calls == calls


def test_it_resumes_where_it_stopped(tmp_path):
    stored = [trade(A, 1, MIDNIGHT, 1), trade(A, 2, MIDNIGHT + DAY_MS, 2)]
    assert keeper(tmp_path, Server(stored), now=utc(2026, 12, 23, 3)).catch_up() == 1
    assert keeper(tmp_path, Server(stored), now=utc(2026, 12, 24, 1)).catch_up() == 0, "still settling"
    assert keeper(tmp_path, Server(stored)).catch_up() == 1


def test_missing_numbers_are_recovered_into_their_day_or_listed(tmp_path):
    stored = [trade(A, 1, MIDNIGHT, 1), trade(A, 2, MIDNIGHT + 1, 2), trade(A, 3, MIDNIGHT + 2, 3),
              trade(A, 4, MIDNIGHT + DAY_MS, 4), trade(A, 5, MIDNIGHT + DAY_MS + 1, 5),
              trade(A, 8, MIDNIGHT + DAY_MS + 2, 8)]
    # 2 is a hole inside its day, 3 the late end of the first day, 5 one of the second; 6 and 7 do not exist.
    keeper(tmp_path, Server(stored, hidden={"2", "3", "5"})).catch_up()
    assert [r["trade_seq"] for r in rows(tmp_path, DAY)] == [1, 2, 3]
    assert sidecar(tmp_path, "trades")["repaired"] == 2
    second = sidecar(tmp_path, "trades", DAY + timedelta(days=1))
    assert second["missing"] == [[A, 6, 7]] and second["repaired"] == 1


def test_numbers_before_the_archive_are_not_holes(tmp_path):
    second = DAY + timedelta(days=1)
    stored = [trade(A, 90, MIDNIGHT, 1), trade(A, 92, MIDNIGHT + 1, 2),
              trade(A, 93, MIDNIGHT + DAY_MS, 3), trade(B, 41, MIDNIGHT + DAY_MS, 4)]
    keeper(tmp_path, Server(stored)).catch_up()
    assert sidecar(tmp_path, "trades")["missing"] == [[A, 91, 91]], "a hole of the first day is still one"
    assert sidecar(tmp_path, "trades", second)["missing"] == [] and sidecar(tmp_path, "trades", second)["older"] == 40


def test_days_that_left_the_archive_are_marked_lost(tmp_path):
    keeper(tmp_path, Server([trade(A, 1, MIDNIGHT, 1)]), now=utc(2026, 12, 23, 3)).catch_up()
    later = [trade(A, 9, MIDNIGHT + 2 * DAY_MS, 9)]
    keeper(tmp_path, Server(later), now=utc(2026, 12, 25, 3)).catch_up()
    assert sidecar(tmp_path, "trades", DAY + timedelta(days=1))["lost"]
    assert sidecar(tmp_path, "trades", DAY + timedelta(days=2))["missing"] == [[A, 2, 8]]


def test_an_empty_day_inside_the_archive_is_an_error(tmp_path):
    stored = [trade(A, 1, MIDNIGHT, 1), trade(A, 2, MIDNIGHT + 2 * DAY_MS, 2)]
    with pytest.raises(RuntimeError, match="has none"):
        keeper(tmp_path, Server(stored)).catch_up()
    assert TradeStore(tmp_path).state()["next_day"] == "2026-12-23"


def test_the_download_stops_at_its_size(tmp_path):
    stored = [trade(A, 1, MIDNIGHT, 1), trade(A, 2, MIDNIGHT + DAY_MS, 2)]
    with pytest.raises(TooLarge):
        keeper(tmp_path, Server(stored), max_bytes=100).catch_up()
    assert TradeStore(tmp_path).state()["next_day"] == "2026-12-23"


def test_a_request_is_tried_again(tmp_path):
    assert keeper(tmp_path, Server([trade(A, 1, MIDNIGHT, 1)], fail=2), now=utc(2026, 12, 23, 3)).catch_up() == 1


# --- Health and catalogue ---------------------------------------------------

def recorded(tmp_path):
    store = BoardStore(tmp_path)
    slot = MIDNIGHT + 12 * SLOT_MS
    store.add(slot, full_board(slot))
    store.describe(DAY, slot)
    keeper(tmp_path, Server([trade(A, 1, MIDNIGHT - DAY_MS, 1)]), now=utc(2026, 12, 22, 3)).catch_up()


def test_health_turns_when_a_recorder_is_late(tmp_path):
    assert not boards_health(tmp_path, utc(2026, 12, 22, 1))[0]
    assert not trades_health(tmp_path, utc(2026, 12, 22, 1))[0]
    recorded(tmp_path)  # a board at 01:00, trades up to the 21st
    assert boards_health(tmp_path, utc(2026, 12, 22, 1, 15))[0]
    assert not boards_health(tmp_path, utc(2026, 12, 22, 1, 16))[0]
    assert trades_health(tmp_path, utc(2026, 12, 23, 14))[0]
    written = datetime.now(timezone.utc)
    assert trades_health(tmp_path, max(written, utc(2026, 12, 23, 15)) + timedelta(hours=2))[0] is False


def test_the_health_page_answers_503_when_late(tmp_path):
    server = health_server(tmp_path, 0, "127.0.0.1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as late:
            urllib.request.urlopen(f"{base}/health/boards", timeout=5)
        assert late.value.code == 503
        now = datetime.now(timezone.utc)
        slot = boards.slot_of(now.timestamp() * 1000)
        store = BoardStore(tmp_path)
        store.add(slot, full_board(slot))
        store.describe(now.date(), slot)
        assert urllib.request.urlopen(f"{base}/health/boards", timeout=5).status == 200
        with pytest.raises(urllib.error.HTTPError) as unknown:
            urllib.request.urlopen(f"{base}/other", timeout=5)
        assert unknown.value.code == 404
    finally:
        server.shutdown()


def test_the_catalogue_describes_the_files_then_fails_when_late(tmp_path, monkeypatch):
    from data_ingest.sources import deribit_files as source

    monkeypatch.setattr(source, "DERIBIT_DIR", tmp_path)
    assert [f.empty for f in source.DeribitFiles().frames(None, None)] == [True]
    recorded(tmp_path)
    frames = source.DeribitFiles().frames(None, None)
    frame = next(frames).set_index("dataset")
    assert frame.loc["boards", ["expected", "taken", "missing", "closed"]].tolist() == [1, 1, 0, False]
    assert frame.loc["boards", "path"] is None
    assert frame.loc["trades", "path"] == "trades/btc/btc-2026-12-21.parquet"
    monkeypatch.setattr(source, "health", lambda root, now: {"boards": (False, "last board long ago")})
    with pytest.raises(source.RecorderLate, match="long ago"):
        next(frames)


@pytest.mark.network
def test_live_board_and_archive():
    listed, tickers = asyncio.run(boards.fetch_board("BTC"))
    table = board_table(0, tickers, listed)
    assert table.num_rows > 100 and table.num_rows >= 0.95 * listed
    assert Archive().start() > 0
