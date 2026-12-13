"""Учебная аутентификация: непрозрачные bearer-токены из локального конфига.

Токен — случайная строка, которая не несёт ролей и не является JWT: сервер
сравнивает его с локальной конфигурацией за постоянное время и получает
principal. В ответах API токен не появляется, в логи не пишется, а файл
конфигурации добавлен в `.gitignore`.
"""

from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

UserRole = Literal["student", "teacher"]


@dataclass(frozen=True, slots=True)
class Principal:
    """Кто выполняет запрос: роль и связанные идентификаторы."""

    user_id: str
    role: UserRole
    student_id: str | None = None
    assignment_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.role == "student" and not self.student_id:
            raise ValueError("Студенту нужен student_id")
        if self.role == "teacher" and not self.assignment_ids:
            raise ValueError("Преподавателю нужен хотя бы один assignment_id")

    def is_owner(self, student_id: str) -> bool:
        return self.role == "student" and self.student_id == student_id

    def teaches(self, assignment_id: str) -> bool:
        return self.role == "teacher" and assignment_id in self.assignment_ids

    @property
    def is_teacher(self) -> bool:
        return self.role == "teacher"


class Unauthenticated(Exception):
    """Токен отсутствует, неизвестен или не разбирается."""

    code = "unauthenticated"

    def __init__(self, message: str = "Требуется bearer-токен") -> None:
        super().__init__(message)
        self.message = message


class Forbidden(Exception):
    """Principal известен, но прав на действие нет."""

    code = "forbidden"

    def __init__(self, message: str = "Действие недоступно") -> None:
        super().__init__(message)
        self.message = message


class TokenAuthenticator:
    """Сравнение предъявленного токена с локальной таблицей токенов."""

    def __init__(self, tokens: Mapping[str, Principal]) -> None:
        if not tokens:
            raise ValueError("Нужен хотя бы один токен")
        for token in tokens:
            if not token.strip():
                raise ValueError("Токен не должен быть пустым")
        self._tokens = dict(tokens)

    @classmethod
    def from_file(cls, path: str | Path) -> TokenAuthenticator:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Конфигурация токенов должна быть объектом")
        tokens: dict[str, Principal] = {}
        for token, payload in raw.items():
            if not isinstance(payload, dict):
                raise ValueError("Описание токена должно быть объектом")
            role = payload.get("role")
            if role not in ("student", "teacher"):
                raise ValueError(f"Неизвестная роль: {role!r}")
            user_id = payload.get("user_id")
            if not isinstance(user_id, str) or not user_id.strip():
                raise ValueError("user_id обязателен")
            assignment_ids = payload.get("assignment_ids", [])
            if not isinstance(assignment_ids, list):
                raise ValueError("assignment_ids должен быть списком")
            student_id = payload.get("student_id")
            if student_id is not None and not isinstance(student_id, str):
                raise ValueError("student_id должен быть строкой")
            tokens[token] = Principal(
                user_id=user_id,
                role=role,
                student_id=student_id,
                assignment_ids=tuple(str(item) for item in assignment_ids),
            )
        return cls(tokens)

    def authenticate(self, header: str | None) -> Principal:
        if not header:
            raise Unauthenticated()
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer" or not value.strip():
            raise Unauthenticated()
        presented = value.strip()
        for token, principal in self._tokens.items():
            if hmac.compare_digest(token, presented):
                return principal
        raise Unauthenticated()

    def __len__(self) -> int:
        return len(self._tokens)


def issue_token() -> str:
    """Случайный непрозрачный токен для `add-user`."""
    return secrets.token_urlsafe(32)


def write_auth_config(path: str | Path, tokens: Iterable[tuple[str, Principal]]) -> None:
    """Сохранить конфигурацию токенов; файл читается только сервером."""
    payload: dict[str, object] = {}
    for token, principal in tokens:
        entry: dict[str, object] = {
            "user_id": principal.user_id,
            "role": principal.role,
        }
        if principal.student_id:
            entry["student_id"] = principal.student_id
        if principal.assignment_ids:
            entry["assignment_ids"] = list(principal.assignment_ids)
        payload[token] = entry
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_tokens(path: str | Path) -> dict[str, Principal]:
    """Прочитать конфигурацию целиком, чтобы дописать новый токен."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    result: dict[str, Principal] = {}
    for token, payload in raw.items():
        result[token] = Principal(
            user_id=payload["user_id"],
            role=payload["role"],
            student_id=payload.get("student_id"),
            assignment_ids=tuple(payload.get("assignment_ids", [])),
        )
    return result


__all__ = [
    "Forbidden",
    "Principal",
    "TokenAuthenticator",
    "Unauthenticated",
    "UserRole",
    "issue_token",
    "load_tokens",
    "write_auth_config",
]
