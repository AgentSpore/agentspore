"""Private Wallet incidents. Stop on any delivery failure, retry from disk on restart."""

import http.client
import json
import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlencode

from .relay import Item, write_cursor
from .telegram import read_token


def telegram(method: str, fields: dict[str, str]) -> dict:
    """Direct HTTPS only. Never follow redirects or log transport details."""
    conn = http.client.HTTPSConnection("api.telegram.org", timeout=10)
    try:
        conn.request(
            "POST",
            f"/bot{read_token()}/{method}",
            urlencode(fields),
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        response = conn.getresponse()
        if response.status == 200:
            body = json.loads(response.read(65536))
            if isinstance(body, dict) and body.get("ok") is True:
                result = body.get("result")
                if isinstance(result, dict):
                    return result
        raise ValueError("Telegram rejected request")
    finally:
        conn.close()


class PrivateWallet:
    def __init__(self, chat: str, username: str, request: Callable = telegram) -> None:
        if not re.fullmatch(r"[1-9][0-9]{0,15}", chat) or not re.fullmatch(
            r"[a-zA-Z0-9_]{5,32}", username
        ):
            raise ValueError("Invalid private recipient")
        self.chat = chat
        self.username = username.lower()
        self.request = request

    def verify(self, result: dict) -> None:
        name = result.get("username")
        if not (
            result.get("type") == "private"
            and type(result.get("id")) is int
            and result["id"] == int(self.chat)
            and isinstance(name, str)
            and name.isascii()
            and name.lower() == self.username
        ):
            raise ValueError("Private recipient unavailable")

    def send(self, text: str) -> None:
        self.verify(self.request("getChat", {"chat_id": self.chat}))
        message = self.request(
            "sendMessage", {"chat_id": self.chat, "text": f"Wallet · USDT · {text}"}
        )
        chat = message.get("chat")
        if (
            not isinstance(chat, dict)
            or chat.get("id") != int(self.chat)
            or chat.get("type") != "private"
        ):
            raise ValueError("Delivery unconfirmed")


def deliver(cursor: Path, target: PrivateWallet, item: Item) -> None:
    position, text = item
    if text:
        target.send(text)
    write_cursor(cursor, position)
