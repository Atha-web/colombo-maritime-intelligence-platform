"""Remove synthetic seed records before switching a deployment to production."""
from sqlalchemy import text
from app.db import engine


def main() -> None:
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM port_calls WHERE is_demo=TRUE"))
        conn.execute(text("DELETE FROM predictions WHERE is_demo=TRUE"))
        conn.execute(text("DELETE FROM ais_positions WHERE source='Demo seed'"))
        deleted = conn.execute(text("DELETE FROM vessels WHERE is_demo=TRUE")).rowcount
    print(f"Removed synthetic demo records; deleted {deleted} demo vessel rows.")


if __name__ == "__main__":
    main()
