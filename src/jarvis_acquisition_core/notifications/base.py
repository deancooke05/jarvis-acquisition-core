from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..enums import CredentialStatus


class NotificationError(RuntimeError):
    pass


@dataclass(slots=True)
class NotificationMessage:
    subject: str
    body: str


class NotificationProvider(Protocol):
    name: str

    @property
    def credential_status(self) -> CredentialStatus: ...

    async def send(self, message: NotificationMessage) -> None: ...

    async def close(self) -> None: ...
