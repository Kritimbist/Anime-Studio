from __future__ import annotations

import os
from dataclasses import dataclass

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


@dataclass
class StudioPools:
    studio_pool: ConnectionPool
    langgraph_pool: ConnectionPool

    def close(self) -> None:
        self.langgraph_pool.close()
        self.studio_pool.close()


def create_studio_pools(
    *,
    studio_db_uri: str | None = None,
    langgraph_db_uri: str | None = None,
    studio_min: int = 1,
    studio_max: int = 10,
    lg_min: int = 1,
    lg_max: int = 10,
    max_idle_sec: float = 300.0,
    max_lifetime_sec: float = 3600.0,
    timeout_sec: float = 10.0,
) -> StudioPools:
    s_uri = studio_db_uri or os.environ["STUDIO_DATABASE_URL"]
    lg_uri = langgraph_db_uri or os.environ["LANGGRAPH_DATABASE_URL"]

    studio_pool = ConnectionPool(
        conninfo=s_uri,
        min_size=studio_min,
        max_size=studio_max,
        max_idle=max_idle_sec,
        max_lifetime=max_lifetime_sec,
        timeout=timeout_sec,
        kwargs={"autocommit": False},
        open=True,
    )
    # PostgresSaver expects autocommit=True, prepare_threshold=0, and dict_row
    langgraph_pool = ConnectionPool(
        conninfo=lg_uri,
        min_size=lg_min,
        max_size=lg_max,
        max_idle=max_idle_sec,
        max_lifetime=max_lifetime_sec,
        timeout=timeout_sec,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=True,
    )
    return StudioPools(studio_pool=studio_pool, langgraph_pool=langgraph_pool)

