"""auth.py — FastAPI auth utilities for Human Detection System."""
import bcrypt
import jwt
import datetime
from fastapi import Depends, HTTPException, Header, Query, status
from config import Config
from database import get_db


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def check_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))


def generate_token(user_doc: dict) -> str:
    payload = {
        "username": user_doc["username"],
        "access_type": user_doc.get("access_type", "user"),
        "exp": datetime.datetime.now(datetime.timezone.utc)
        + datetime.timedelta(hours=Config.JWT_EXPIRY_HOURS),
    }
    return jwt.encode(payload, Config.SECRET_KEY, algorithm="HS256")


def decode_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, Config.SECRET_KEY, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None


def get_current_user(
    authorization: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> dict:
    """FastAPI dependency — resolves the current user from Bearer header or ?token=."""
    tok: str | None = None
    if authorization and authorization.startswith("Bearer "):
        tok = authorization[7:]
    elif token:
        tok = token
    if not tok:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token required")
    payload = decode_token(tok)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")
    return payload


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if user.get("access_type") != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return user


def ensure_default_admin():
    ctx = get_db()
    if ctx is None:
        print("[Auth] Cannot ensure admin — no DB connection")
        return
    try:
        with ctx as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM users")
            if cur.fetchone()[0] == 0:
                cur.execute(
                    "INSERT INTO users (emp_name, emp_id, designation, username, password, access_type) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    ("Admin", "1", "Administrator", "admin", hash_password("admin123"), "admin"),
                )
                conn.commit()
                print("[Auth] Default admin created: admin / admin123")
    except Exception as e:
        print(f"[Auth] ensure_default_admin error: {e}")
