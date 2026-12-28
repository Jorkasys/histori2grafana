"""Первый вход и восстановление доступа из локальной консоли."""
import asyncio
import getpass
import sys

from fastapi import HTTPException

from .access import local_admin
from .config import Settings
from .db import Database


async def run(reset):
    login = input("Логин администратора: ")
    password = getpass.getpass("Новый пароль (от 12 символов): ")
    if password != getpass.getpass("Повторите пароль: "):
        raise RuntimeError("Пароли не совпадают.")
    db = Database(Settings.from_env())
    await db.connect(wait_s=10)
    try:
        await local_admin(db, login, password, reset)
    finally:
        await db.close()


def main(reset=False):
    try:
        asyncio.run(run(reset))
    except HTTPException as error:
        print(error.detail)
        return 1
    except (RuntimeError, EOFError, KeyboardInterrupt) as error:
        print("Операция отменена.", error)
        return 1
    print("Доступ настроен. Войдите в приложение.")
    return 0


if __name__ == "__main__":
    sys.exit(main("--reset" in sys.argv))
