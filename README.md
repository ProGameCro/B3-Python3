# B3 (BigBrotherBot) – Python 3

BigBrotherBot ported to run on modern Python 3 (runs on **Python 3.12.3**, Ubuntu 24.04; compiles cleanly on Python 3.13).
Used with CoD4x 1.8 servers.

---

## 1. Requirements

- Python **3.10 or newer** (tested on 3.12)
- pip
- MySQL / MariaDB (or SQLite for small setups)
- A game server with RCON enabled

Python modules:

| Module | Package |
|---|---|
| `pymysql` | `pymysql` |
| `feedparser` | `feedparser` |
| `requests` | `requests` |
| `dateutil` | `python-dateutil` |

Optional, only if you use them:

| Module | Package | Needed for |
|---|---|---|
| `paramiko` | `paramiko` | `sftpytail` plugin (remote log over SFTP) |
| `langdetect` | `langdetect` | language-detection features |
| `psycopg` | `psycopg` | PostgreSQL storage |

MySQL driver: B3 tries `pymysql` first, then `mysql.connector`, then `MySQLdb` – `pymysql` is enough.

---

## 2. Install

### Get B3
```bash
# needs git: apt install -y git  /  dnf install -y git
git clone https://github.com/ProGameCro/B3-Python3.git
cd B3-Python3
```

Install the dependencies:
### Ubuntu / Debian
```bash
apt update
apt install -y python3 python3-pip git
pip3 install --break-system-packages -r requirements.txt
```

### AlmaLinux / Rocky
```bash
dnf install -y python3 python3-pip git
pip3 install -r requirements.txt
```

### Windows
Install Python 3.12 from python.org (tick **Add to PATH**), then:
```bat
pip install -r requirements.txt
```


Check that everything imports:
```bash
for m in pymysql feedparser requests dateutil sqlite3; do python3 -c "import $m" && echo "OK $m" || echo "MISSING $m"; done
```

---

## 3. Database (MySQL / MariaDB)

```bash
mysql -u root -p
```
```sql
CREATE DATABASE b3 CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'b3'@'localhost' IDENTIFIED BY 'CHANGE_ME';
GRANT ALL PRIVILEGES ON b3.* TO 'b3'@'localhost';
FLUSH PRIVILEGES;
EXIT;
```

Import the B3 schema:
```bash
mysql -u b3 -p b3 < b3/sql/mysql/b3.sql
```

---

## 4. Configuration

The main config is `b3/conf/b3.xml`. It is included **without passwords** – open it and replace the placeholders:

| Setting | Placeholder | Put here |
|---|---|---|
| `database` | `mysql://b3:YOUR_DB_PASSWORD@localhost/b3` | your DB user, password and DB name |
| `rcon_password` | `YOUR_RCON_PASSWORD` | the server's RCON password |
| `port` | `28960` | the game server port |
| `public_ip` / `rcon_ip` | `YOUR_SERVER_IP` | the game server IP (`127.0.0.1` for `rcon_ip` if B3 runs on the same machine) |
| `game_log` | `/path/to/server/main/games_mp.log` | full path to the server log |

Parser is already set to `cod4x`.

SQLite instead of MySQL:
```xml
<set name="database">sqlite://b3/conf/b3.db</set>
```

You can also generate a fresh config with the setup wizard:
```bash
python3 b3_run.py --setup
```

> Never push your edited `b3.xml` with real passwords back to GitHub.

The game server must write a log B3 can read. In `server.cfg`:
```
set g_logsync "2"
set logfile "1"
set g_log "games_mp.log"
```

Plugin settings are in `b3/conf/plugin_*.ini`.

---

## 5. Run

```bash
python3 b3_run.py -c b3/conf/b3.xml
```

Other options:
```bash
python3 b3_run.py -c b3/conf/b3.xml -r   # auto-restart on crash
python3 b3_run.py -c b3/conf/b3.xml -u   # update the database to the latest version
python3 b3_run.py -v                     # show version
```

Keep it running after you close SSH:
```bash
screen -dmS b3 python3 b3_run.py -c b3/conf/b3.xml
screen -r b3        # attach, Ctrl+A then D to detach
```


---

## 6. Troubleshooting

| Problem | Fix |
|---|---|
| `ModuleNotFoundError: No module named 'X'` | `pip3 install --break-system-packages X` |
| `externally-managed-environment` (pip) | add `--break-system-packages` or use a venv |
| Can't connect to database | check user/password/db in `b3.xml`, MySQL running |
| B3 starts but sees no players | wrong `game_log` path or `g_logsync` not set |
| RCON errors | wrong `rcon_ip`, `port` or `rcon_password` |

Logs: `b3.log` in the B3 folder.

---

## Updates

On startup B3 checks `version.json` in this repo and tells you if a newer version is available.
To disable the check set `<set name="channel">skip</set>` in the `update` section of `b3.xml`.

---

## Notes

- `b3/conf/b3.xml` in this repo only has placeholders – don't commit it back with real passwords.
- Original project: BigBrotherBot (bigbrotherbot.net), GPL v2.
