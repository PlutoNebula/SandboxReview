import json
import sqlite3


class Memory:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        connection.execute("CREATE TABLE IF NOT EXISTS context (key TEXT PRIMARY KEY, value TEXT NOT NULL)")

    def get(self, key: str):
        row = self.connection.execute("SELECT value FROM context WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def remember(self, **facts: object) -> None:
        with self.connection:
            self.connection.executemany(
                "INSERT INTO context (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                [(key, json.dumps(value, ensure_ascii=False)) for key, value in facts.items()],
            )

    def snapshot(self) -> dict:
        return {
            key: json.loads(value)
            for key, value in self.connection.execute("SELECT key, value FROM context ORDER BY key")
            if value != "null"
        }
