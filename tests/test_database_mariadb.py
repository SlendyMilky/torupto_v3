"""Stockage MariaDB. Les tests qui demandent un serveur sont ignorés sans TEST_DATABASE_URL
(base jetable : ses tables sont supprimées)."""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import database_mariadb
import migrate_json_to_mariadb

URL = os.getenv("TEST_DATABASE_URL")
LEA = (8000000000, None, "Léa 🍺", None)


def rows(sql):
    with database_mariadb.connect(URL) as conn, conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall()


class UrlTests(unittest.TestCase):
    def test_error_hides_password(self):
        with self.assertRaises(ValueError) as error:
            database_mariadb.connect("postgres://bot:secret@hote/base")
        self.assertNotIn("secret", str(error.exception))


class TrackCommandTests(unittest.TestCase):
    def test_command_runs_even_if_database_is_down(self):
        # Pyrogram appelle asyncio.get_event_loop() à l'import
        asyncio.set_event_loop(asyncio.new_event_loop())
        # D'autres tests remplacent ces modules par des coquilles vides
        with patch.dict(sys.modules):
            for name in [m for m in sys.modules if m.split(".")[0] in ("pyrogram", "apscheduler")]:
                del sys.modules[name]
            import torupto_v3

        async def command(client, message):
            return "réponse"

        message = SimpleNamespace(
            from_user=SimpleNamespace(id=1, username="u", first_name="U", last_name=None),
            chat=SimpleNamespace(id=1, title=None, members_count=None, type="private"),
        )
        with patch.dict(os.environ, {"DATABASE_URL": "mysql://bot:x@127.0.0.1:1/base"}):
            with self.assertLogs("bot", "ERROR"):
                result = asyncio.run(torupto_v3.track_command("ping")(command)(None, message))
        self.assertEqual(result, "réponse")


@unittest.skipUnless(URL, "TEST_DATABASE_URL non défini")
class MariaDBTests(unittest.TestCase):
    def setUp(self):
        with database_mariadb.connect(URL) as conn, conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS users, user_commands, chat_groups, commands")
        database_mariadb.create_schema(URL)
        database_mariadb.create_schema(URL)

    def test_concurrent_commands_are_all_counted(self):
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda _: database_mariadb.record_command(URL, "v", LEA, (-1001234567890, "G", 3)), range(40)))
        database_mariadb.record_command(URL, "ping", LEA)
        self.assertEqual(rows("SELECT * FROM users"), (LEA,))
        self.assertEqual(rows("SELECT * FROM commands ORDER BY name"), (("ping", 1), ("v", 40)))
        self.assertEqual(rows("SELECT * FROM user_commands ORDER BY command"), ((LEA[0], "ping", 1), (LEA[0], "v", 40)))
        self.assertEqual(rows("SELECT * FROM chat_groups"), ((-1001234567890, "G", 3),))

    def test_migration(self):
        db = {
            "users": {
                str(LEA[0]): {"username": None, "first_name": LEA[2], "last_name": None, "command_count": {"v": 12, "ping": 1}},
                "5": {"username": "zoe", "first_name": "Zoé", "last_name": "Z", "command_count": {}},
            },
            "groups": {"-1001234567890": {"title": "G", "member_count": None}},
            "commands": {"v": 12, "ping": 1},
        }
        expected = {"users": 2, "user_commands": 2, "chat_groups": 1, "commands": 2}
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "bot_db.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(db, f)
            self.assertEqual(migrate_json_to_mariadb.migrate(URL, path), expected)
            self.assertEqual(migrate_json_to_mariadb.migrate(URL, path), expected)
            self.assertEqual(rows("SELECT count FROM commands WHERE name='v'"), ((12,),))

            # Le bot a écrit depuis : refus, et rien n'est perdu
            database_mariadb.record_command(URL, "v", LEA)
            with self.assertRaises(SystemExit):
                migrate_json_to_mariadb.migrate(URL, path)
            self.assertEqual(rows("SELECT count FROM commands WHERE name='v'"), ((13,),))
            self.assertEqual(migrate_json_to_mariadb.migrate(URL, path, replace=True), expected)
            self.assertEqual(rows("SELECT count FROM commands WHERE name='v'"), ((12,),))


if __name__ == "__main__":
    unittest.main()
