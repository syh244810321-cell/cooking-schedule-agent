"""交互生成单账号密码摘要：密码不进入命令行历史或源码。"""
import getpass
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.auth import hash_password
if __name__ == "__main__":
    password = getpass.getpass("Password (at least 12 characters): ")
    if len(password) < 12:
        raise SystemExit("Please use at least 12 characters.")
    if password != getpass.getpass("Confirm password: "):
        raise SystemExit("Passwords do not match.")
    print("AUTH_PASSWORD_HASH=" + hash_password(password))
