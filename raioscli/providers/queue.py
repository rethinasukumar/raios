from raioscli.queue.queue import (
    create_queue,
    receive_message,
    send_message,
)
from raioscli.queue.storage import load, save


class QueueProvider:

    def create(self, name: str) -> None:
        create_queue(name)

    def send(self, name: str, body: str) -> None:
        send_message(name, body)

    def receive(self, name: str) -> None:
        receive_message(name)

    def purge(self, name: str) -> None:
        save(name, [])

    def status(self, name: str) -> dict[str, object]:
        messages = load(name)
        return {
            "name": name,
            "messages": len(messages),
        }
