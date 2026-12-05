"""Download FOREX.com MT5 gold quotes in their original order."""

from __future__ import annotations

import argparse
import csv
from datetime import timedelta
import gzip
from math import floor, isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

from scripts.sync_forexcom_xauusd import UTC, SyncError, as_utc, read_source, server_datetime, server_epoch


def fetch(mt5, terminal: Path, start, end, output: Path):
    if not mt5.initialize(str(terminal)):
        raise SyncError(f"MT5 connection failed: {mt5.last_error()}")
    temporary = None
    try:
        server, symbol = read_source(mt5, "XAUUSD")
        if mt5.symbol_info(symbol).chart_mode != 0:
            raise SyncError("Expected an XAU/USD symbol using Bid candles.")
        output.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=output.parent, delete=False) as file:
            temporary = Path(file.name)

        count = 0
        first = last = None
        with gzip.open(temporary, "wt", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(("time_utc_ms", "bid", "ask", "flags", "server", "symbol"))
            page_start = start
            while page_start < end:
                page_end = min(page_start + timedelta(hours=2), end)
                ticks = mt5.copy_ticks_range(symbol, floor(server_epoch(page_start)),
                                            floor(server_epoch(page_end)), mt5.COPY_TICKS_ALL)
                if ticks is None and mt5.last_error()[0] != mt5.RES_E_NOT_FOUND:
                    raise SyncError(f"Cannot fetch ticks for {page_start.isoformat()}: {mt5.last_error()}")
                if read_source(mt5, symbol) != (server, symbol):
                    raise SyncError("The MT5 connection changed during download.")
                lower_ms, upper_ms = round(page_start.timestamp() * 1000), round(page_end.timestamp() * 1000)
                for tick in ticks if ticks is not None else ():
                    raw = int(tick["time_msc"])
                    utc_ms = int(server_datetime(raw // 1000).astimezone(UTC).timestamp()) * 1000 + raw % 1000
                    if not lower_ms <= utc_ms < upper_ms:
                        continue
                    bid, ask = float(tick["bid"]), float(tick["ask"])
                    if not (isfinite(bid) and isfinite(ask) and 0 < bid <= ask) or (last is not None and utc_ms < last):
                        raise SyncError(f"Invalid or out-of-order quote at UTC millisecond {utc_ms}.")
                    writer.writerow((utc_ms, bid, ask, int(tick["flags"]), server, symbol))
                    if first is None:
                        first = utc_ms
                    last = utc_ms
                    count += 1
                page_start = page_end
        if not count:
            raise SyncError("No FOREX.com ticks were available in the requested window.")
        temporary.replace(output)
        print(f"{server} {symbol}: {count} quotes, UTC milliseconds {first} to {last}.")
        print(output.resolve())
    finally:
        mt5.shutdown()
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--terminal", required=True, type=Path)
    parser.add_argument("--start", required=True, type=as_utc)
    parser.add_argument("--end", required=True, type=as_utc)
    parser.add_argument("--output", required=True, type=Path, help="Destination .csv.gz file")
    args = parser.parse_args()
    if args.end <= args.start:
        parser.error("--end must be after --start")
    import MetaTrader5 as mt5

    try:
        fetch(mt5, args.terminal, args.start, args.end, args.output)
    except (OSError, SyncError) as error:
        parser.exit(1, f"Tick download failed: {error}\n")


if __name__ == "__main__":
    main()
