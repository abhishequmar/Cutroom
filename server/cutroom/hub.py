"""Fan-out of live updates to every connected dashboard and tool.

Each WebSocket gets its own queue, drained by its own task, so a slow or stalled
client never holds up an edit. A client that falls too far behind has its queue
cleared and gets a fresh copy of the whole state instead of the backlog.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

Message = dict

QUEUE_SIZE = 64


class Client:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[Message] = asyncio.Queue(maxsize=QUEUE_SIZE)

    def send(self, message: Message, resync: Callable[[], Message]) -> None:
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(resync())


class Hub:
    def __init__(self) -> None:
        self._clients: set[Client] = set()

    def connect(self) -> Client:
        client = Client()
        self._clients.add(client)
        return client

    def disconnect(self, client: Client) -> None:
        self._clients.discard(client)

    def broadcast(self, message: Message, resync: Callable[[], Message]) -> None:
        for client in list(self._clients):
            client.send(message, resync)

    def __len__(self) -> int:
        return len(self._clients)
