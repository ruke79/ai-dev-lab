#!/usr/bin/env python3
"""Ollama の /api/chat の代わり — 決めた遅さで答える、または答えない。実験 05 用。標準ライブラリだけ。

    python3 slow_llm.py PORT MODE
        MODE: 数値(秒) = その秒数だけ待って答える · hang = 接続は受けるが答えない
LLM が「落ちている」条件はこのスタブを起動しない(接続が拒否される)。
"""
import asyncio
import json
import sys

BODY = json.dumps({"model": "stub", "message": {"role": "assistant", "content": "スタブの回答です [1]。"}}).encode()


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
        length = next((int(line.split(b":")[1]) for line in head.split(b"\r\n") if line.lower().startswith(b"content-length:")), 0)
        await reader.readexactly(length)
        if MODE == "hang":
            await asyncio.sleep(3600)
        await asyncio.sleep(float(MODE))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: "
                     + str(len(BODY)).encode() + b"\r\n\r\n" + BODY)
        await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        writer.close()


async def main(port: int) -> None:
    async with await asyncio.start_server(handle, "127.0.0.1", port, backlog=512) as server:
        await server.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    MODE = sys.argv[2]
    asyncio.run(main(int(sys.argv[1])))
