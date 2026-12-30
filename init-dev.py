"""Create local configuration for a fresh Compose development database."""
import json
import secrets
from pathlib import Path

root = Path(__file__).resolve().parent / "label-platform"
data = root / "data"
data.mkdir(mode=0o700, exist_ok=True)
db = data / "db.json"
env = data / "postgres.env"
if db.exists() or env.exists():
    raise SystemExit("已有数据库配置，跳过初始化。")
config = json.loads((root / "data.example/db.json").read_text())
config.update(host="db", password=secrets.token_urlsafe(24),
              admin_password=secrets.token_urlsafe(24))
for path, content in [
    (db, json.dumps(config, indent=2)),
    (env, f"POSTGRES_PASSWORD={config['admin_password']}"),
    (data / "access.json", json.dumps({"password": secrets.token_urlsafe(18)})),
]:
    with path.open("x") as file:
        path.chmod(0o600)
        print(content, file=file)
