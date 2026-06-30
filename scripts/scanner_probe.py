#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from glkvm_gateway.config import load_config
from glkvm_gateway.scanner import ScannerDevice, ScannerReader


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Find and test a USB barcode scanner")
    parser.add_argument("--config", default=str(ROOT / "config.yaml"))
    parser.add_argument("--listen", action="store_true", help="wait for a complete barcode")
    parser.add_argument("--seconds", type=float, default=30.0)
    return parser.parse_args()


async def listen(reader: ScannerReader, seconds: float) -> int:
    result = asyncio.Event()

    async def on_scan(code: str, device: ScannerDevice) -> None:
        print(json.dumps({"code": code, "device": device.to_dict()}, ensure_ascii=False))
        result.set()
        reader.stop()

    task = asyncio.create_task(reader.run(on_scan))
    try:
        await asyncio.wait_for(result.wait(), timeout=seconds)
        return 0
    except asyncio.TimeoutError:
        print(f"No complete barcode received in {seconds:.0f} seconds.", file=sys.stderr)
        return 2
    finally:
        reader.stop()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def main_async() -> int:
    args = parse_args()
    config = load_config(args.config)
    reader = ScannerReader(config.scanner)
    devices = reader.list_candidates()
    print(json.dumps({"devices": devices}, ensure_ascii=False, indent=2))
    if not devices:
        print("No keyboard-style scanner candidates found.", file=sys.stderr)
        return 1
    if not args.listen:
        return 0
    return await listen(reader, args.seconds)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async()))
