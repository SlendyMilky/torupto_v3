"""Statistiques du bot dans MariaDB, utilisées à la place de bot_db.json si DATABASE_URL est défini."""
from urllib.parse import unquote, unquote_to_bytes, urlsplit

import pymysql

_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_nopad_bin"
SCHEMA = (
    f"""CREATE TABLE IF NOT EXISTS users (
        id BIGINT PRIMARY KEY,
        username VARCHAR(255),
        first_name VARCHAR(255),
        last_name VARCHAR(255)
    ) {_OPTIONS}""",
    f"""CREATE TABLE IF NOT EXISTS user_commands (
        user_id BIGINT NOT NULL,
        command VARCHAR(191) NOT NULL,
        count BIGINT NOT NULL,
        PRIMARY KEY (user_id, command)
    ) {_OPTIONS}""",
    f"""CREATE TABLE IF NOT EXISTS chat_groups (
        id BIGINT PRIMARY KEY,
        title VARCHAR(255),
        member_count BIGINT
    ) {_OPTIONS}""",
    f"""CREATE TABLE IF NOT EXISTS commands (
        name VARCHAR(191) PRIMARY KEY,
        count BIGINT NOT NULL
    ) {_OPTIONS}""",
)


def connect(url):
    """Ouvre une connexion depuis mysql://utilisateur:motdepasse@hote:3306/base."""
    parts = urlsplit(url)
    database = parts.path.lstrip("/")
    if parts.scheme not in ("mysql", "mariadb") or not parts.hostname or not parts.username or not database:
        # Ne jamais afficher l'URL : elle contient le mot de passe.
        raise ValueError("DATABASE_URL doit ressembler à mysql://utilisateur:motdepasse@hote:3306/base")
    return pymysql.connect(
        host=parts.hostname,
        port=parts.port or 3306,
        user=unquote(parts.username),
        password=unquote_to_bytes(parts.password or ""),
        database=database,
        charset="utf8mb4",
        connect_timeout=5,
        read_timeout=10,
        write_timeout=10,
    )


def create_schema(url):
    with connect(url) as conn, conn.cursor() as cur:
        for statement in SCHEMA:
            cur.execute(statement)


def record_command(url, command_name, user, group=None):
    """Compte une commande. Comme avec le JSON, le nom d'un utilisateur déjà connu n'est pas modifié.

    user : (id, username, first_name, last_name) ; group : (id, title, member_count) ou None.
    Une connexion par commande : le trafic est faible et il n'y a pas de reconnexion à gérer.
    """
    with connect(url) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users(id, username, first_name, last_name) VALUES (%s, %s, %s, %s) "
            "ON DUPLICATE KEY UPDATE id=id",
            user,
        )
        cur.execute(
            "INSERT INTO user_commands(user_id, command, count) VALUES (%s, %s, 1) "
            "ON DUPLICATE KEY UPDATE count=count+1",
            (user[0], command_name),
        )
        if group:
            cur.execute(
                "INSERT INTO chat_groups(id, title, member_count) VALUES (%s, %s, %s) "
                "ON DUPLICATE KEY UPDATE id=id",
                group,
            )
        cur.execute(
            "INSERT INTO commands(name, count) VALUES (%s, 1) ON DUPLICATE KEY UPDATE count=count+1",
            (command_name,),
        )
        conn.commit()
