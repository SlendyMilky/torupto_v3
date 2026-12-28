"""Copie bot_db.json dans la base MariaDB désignée par DATABASE_URL.

    DATABASE_URL=mysql://... python3 migrate_json_to_mariadb.py [database/bot_db.json]

Arrêter le bot avant. Le JSON n'est jamais modifié. Tout se passe dans une transaction, validée
seulement si chaque table contient autant de lignes que le JSON.

On peut relancer le script : rien n'est compté deux fois. Si MariaDB contient des lignes différentes
du JSON (le bot y a déjà écrit, ou le JSON a changé), rien n'est écrit, sauf avec --remplacer, qui
les abandonne au profit du JSON.
"""
import argparse
import json
import os

from dotenv import load_dotenv

import database_mariadb


def read_json(path):
    with open(path, encoding="utf-8") as f:
        db = json.load(f)
    users, user_commands = [], []
    for user_id, user in db.get("users", {}).items():
        users.append((int(user_id), user.get("username"), user.get("first_name"), user.get("last_name")))
        for command, count in user.get("command_count", {}).items():
            user_commands.append((int(user_id), command, count))
    groups = [(int(i), g.get("title"), g.get("member_count")) for i, g in db.get("groups", {}).items()]
    return {
        "users(id, username, first_name, last_name)": users,
        "user_commands(user_id, command, count)": user_commands,
        "chat_groups(id, title, member_count)": groups,
        "commands(name, count)": list(db.get("commands", {}).items()),
    }


def migrate(url, path, replace=False):
    """Renvoie {table: nombre de lignes}."""
    data = read_json(path)
    database_mariadb.create_schema(url)
    counts = {}
    # Sans commit, la fermeture de la connexion annule tout.
    with database_mariadb.connect(url) as conn, conn.cursor() as cur:
        for target, rows in data.items():
            table, columns = target.rstrip(")").split("(")
            cur.execute(f"SELECT {columns} FROM {table} FOR UPDATE")
            foreign = set(cur.fetchall()) - set(rows)
            if foreign and not replace:
                raise SystemExit(
                    f"{table} : {len(foreign)} ligne(s) de MariaDB diffèrent du JSON. Rien n'a été écrit. "
                    "--remplacer pour les abandonner."
                )
            cur.execute(f"DELETE FROM {table}")
            if rows:
                marks = ", ".join(["%s"] * len(rows[0]))
                cur.executemany(f"INSERT INTO {table}({columns}) VALUES ({marks})", rows)
            cur.execute(f"SELECT COUNT(*) FROM {table}")
            counts[table] = cur.fetchone()[0]
            if counts[table] != len(rows):
                raise SystemExit(f"{table} : {len(rows)} lignes dans le JSON, {counts[table]} dans MariaDB. Annulé.")
        conn.commit()
    return counts


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description="bot_db.json vers MariaDB")
    parser.add_argument("source", nargs="?", default="./database/bot_db.json")
    parser.add_argument("--remplacer", action="store_true", help="abandonner les lignes déjà dans MariaDB")
    args = parser.parse_args()
    url = os.getenv("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL n'est pas défini.")
    counts = migrate(url, args.source, args.remplacer)
    for table, count in counts.items():
        print(f"{table} : {count} lignes")
    print("OK : mêmes nombres de lignes dans le JSON et dans MariaDB.")


if __name__ == "__main__":
    main()
