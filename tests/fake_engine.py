# -*- coding: utf-8 -*-
"""Фейковый движок для тестов супервизора.

Повторяет контракт настоящего движка из ``src/ambilight.py``: принимает те
же флаги (лишние игнорирует), пишет ``--status`` раз в ``--tick`` секунд,
на файл-флаг паузы сперва «возвращает тёплый» и только потом пишет
``state: paused``. Живёт, пока его не завершат.
"""
import argparse
import json
import os
import signal
import sys
import time


def parse():
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--engine", action="store_true")
    ap.add_argument("--config")
    ap.add_argument("--log")
    ap.add_argument("--status")
    ap.add_argument("--pause-file", dest="pause_file")
    ap.add_argument("--tick", type=float, default=0.5)
    ap.add_argument("--first-delay", type=float, default=0.0)
    ap.add_argument("--exit-after", type=float, default=0.0)
    args, _ = ap.parse_known_args()
    return args


def append(path, text):
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    except OSError:
        pass


def write_status(path, state):
    """Атомарно, как движок: обрыв записи не должен выглядеть как падение."""
    if not path:
        return
    payload = {"ts": time.time(), "state": state, "ip": "127.0.0.1",
               "udp": True, "last_frame_ts": 0.0, "error": ""}
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, path)
    except OSError:
        pass


def main():
    args = parse()
    stop = {"flag": False}

    def on_term(signum, frame):
        stop["flag"] = True

    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, on_term)

    append(args.log, "engine started")
    started = time.time()
    if args.first_delay:
        time.sleep(args.first_delay)

    paused = False
    while not stop["flag"]:
        if args.exit_after and time.time() - started >= args.exit_after:
            return 1
        wants_pause = bool(args.pause_file) and os.path.exists(args.pause_file)
        if wants_pause and not paused:
            paused = True
            # как настоящий движок: пауза начинается с тёплого кадра, и
            # state: paused появляется уже после него
            time.sleep(0.4)
            append(args.log, "bg_set_scene WARM 35")
            write_status(args.status, "paused")
        elif not wants_pause:
            paused = False
            write_status(args.status, "connected")
        time.sleep(args.tick)
    return 0


if __name__ == "__main__":
    sys.exit(main())
