"""画面で変えた設定(config.py との差分)を DB に保存するストア(内部テーブル ``_settings``)。

DB に置くので、SQLite の定期バックアップにそのまま含まれ、
PostgreSQL / MySQL でも同じように残る。表は最初に保存したときに作る(画面で何も
変えていない DB には作らない)。

DB を残さない ``serve`` では、代わりに 1 つの JSON ファイルに保存する(:class:`SettingsFile`)。
"""

from __future__ import annotations

import json
import os
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Column, MetaData, String, Table, Text, delete, insert, select
from sqlalchemy import inspect as sa_inspect

from ..exceptions import SettingsNotSavedError
from .engine import Database

#: 内部テーブルの名前(CSV のテーブル名にできない — settings/infer.py)。
SETTINGS_TABLE = "_settings"


@dataclass(frozen=True)
class StoredSettings:
    """保存した 1 件(値と、いつ・誰が保存したか)。"""

    value: dict[str, Any]
    #: 保存した時刻(UTC の ISO 8601)。
    updated_at: str
    #: 保存した人(監査ログと同じ ``ui@127.0.0.1`` の形)。
    updated_by: str


def _stamped(value: dict[str, Any], actor: str) -> StoredSettings:
    return StoredSettings(value, datetime.now(UTC).isoformat(timespec="seconds"), actor)


class SettingsStore:
    """名前 → JSON の値を ``_settings`` 表に保存する。"""

    #: 変えたグラフを、変えた項目だけでなく丸ごと残すか。
    keeps_whole_charts = False

    def __init__(self, db: Database) -> None:
        self._db = db
        self._metadata = MetaData()
        # MySQL は VARCHAR に長さが必須(長さなしでは CREATE TABLE できない — CRIT-01)。
        self._table = Table(
            SETTINGS_TABLE,
            self._metadata,
            Column("name", String(255), primary_key=True),
            Column("value", Text, nullable=False),
            Column("updated_at", String(64), nullable=False),
            Column("updated_by", String(255), nullable=False),
        )

    def load(self, name: str) -> StoredSettings | None:
        """保存した値を返す(表か行が無ければ None)。値が JSON の辞書でなければ ValueError。"""
        if not sa_inspect(self._db.engine).has_table(SETTINGS_TABLE):
            return None
        stmt = select(
            self._table.c.value, self._table.c.updated_at, self._table.c.updated_by
        ).where(self._table.c.name == name)
        with self._db.readonly() as conn:
            row = conn.execute(stmt).fetchone()
        if row is None:
            return None
        value = json.loads(row[0])
        if not isinstance(value, dict):
            raise ValueError(f"{SETTINGS_TABLE} の '{name}' が辞書ではありません")
        return StoredSettings(value, row[1], row[2])

    def save(self, name: str, value: dict[str, Any], actor: str) -> StoredSettings:
        """値を保存する(置き換え)。表が無ければ作る。"""
        self._metadata.create_all(self._db.engine)
        stored = _stamped(value, actor)
        with self._db.connect() as conn:
            conn.execute(delete(self._table).where(self._table.c.name == name))
            conn.execute(
                insert(self._table).values(
                    name=name,
                    value=json.dumps(value, ensure_ascii=False),
                    updated_at=stored.updated_at,
                    updated_by=actor,
                )
            )
        return stored

    def delete(self, name: str) -> None:
        """保存した値を消す(無ければ何もしない)。"""
        if not sa_inspect(self._db.engine).has_table(SETTINGS_TABLE):
            return
        with self._db.connect() as conn:
            conn.execute(delete(self._table).where(self._table.c.name == name))


class SettingsFile:
    """:class:`SettingsStore` と同じ操作で、1 つの JSON ファイルに保存する。

    ファイルは最初に保存したときに作り、保存した値が無くなれば消す。置き場所は利用者の
    フォルダなので、本人だけが読めるようにする。
    """

    #: 差分の基準は CSV から推論したグラフで、CSV が変わると種類や横軸も変わる。変えた項目
    #: だけを残すと、次の起動で棒が折れ線になり、選んだ列と合わなくなる。
    keeps_whole_charts = True

    def __init__(self, path: Path) -> None:
        self.path = path

    def _read(self) -> dict[str, Any]:
        try:
            entries = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(entries, dict):
            raise ValueError(f"{self.path} の中身が辞書ではありません")
        return entries

    def _write(self, entries: dict[str, Any]) -> None:
        # 書きかけで止まっても前の内容が残るように、別の名前で書いてから置き換える
        draft = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            draft.touch(mode=0o600)
            draft.write_text(
                json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(draft, self.path)
        except OSError as exc:
            raise self._not_saved(exc) from exc
        finally:
            with suppress(OSError):
                draft.unlink(missing_ok=True)

    def _not_saved(self, exc: OSError) -> SettingsNotSavedError:
        return SettingsNotSavedError(
            f"設定のファイルに書けません: {self.path}({exc.strerror or exc})"
        )

    def load(self, name: str) -> StoredSettings | None:
        """保存した値を返す(無ければ None)。読める形でなければ ValueError。"""
        entry = self._read().get(name)
        if entry is None:
            return None
        try:
            stored = StoredSettings(**entry)
        except TypeError as exc:
            raise ValueError(f"{self.path} の '{name}' を読めません") from exc
        if not isinstance(stored.value, dict):
            raise ValueError(f"{self.path} の '{name}' が辞書ではありません")
        return stored

    def save(self, name: str, value: dict[str, Any], actor: str) -> StoredSettings:
        """値を保存する(置き換え)。読めなくなったファイルは、新しい内容で置き換える。"""
        try:
            entries = self._read()
        except (OSError, ValueError):
            entries = {}
        stored = _stamped(value, actor)
        self._write({**entries, name: asdict(stored)})
        return stored

    def delete(self, name: str) -> None:
        """保存した値を消す(無ければ何もしない)。"""
        try:
            entries = self._read()
        except (OSError, ValueError):
            entries = {}
        entries.pop(name, None)
        if entries:
            self._write(entries)
        else:
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                raise self._not_saved(exc) from exc
