import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from time import perf_counter
from typing import Annotated

import psycopg
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram
from prometheus_client import generate_latest
from psycopg.rows import dict_row
from pydantic import BaseModel, StringConstraints
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError


class JsonLogFormatter(logging.Formatter):
    def format(self, record):
        message = record.getMessage()
        if record.exc_info:
            message += "\n" + self.formatException(record.exc_info)
        return json.dumps({
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "service": "api",
            "level": record.levelname,
            "message": message,
        })


logger = logging.getLogger("catalog")
registry = CollectorRegistry()
connections = Gauge("api_db_connections", "Open PostgreSQL sessions for the API role", registry=registry)
connection_limit = Gauge("api_db_connection_limit", "PostgreSQL connection limit for the API role", registry=registry)
connections_available = Gauge(
    "api_db_connections_available", "Whether the PostgreSQL connection count was collected", registry=registry
)
requests = Counter("api_requests_total", "HTTP requests", ["method", "route", "status"], registry=registry)
errors = Counter("api_errors_total", "HTTP responses with status 400 or higher", registry=registry)
latency = Histogram("api_request_duration_seconds", "HTTP request duration", registry=registry)

ITEMS_KEY = "catalog:items"
ITEMS_TTL = 15


@asynccontextmanager
async def lifespan(app):
    # A single Uvicorn worker allows three item connections and one health connection.
    app.state.item_slots = asyncio.BoundedSemaphore(3)
    app.state.health_slot = asyncio.BoundedSemaphore(1)
    app.state.metrics_slot = asyncio.BoundedSemaphore(1)
    app.state.cache_lock = asyncio.Lock()
    app.state.cache = Redis.from_url(
        os.environ["REDIS_URL"], socket_connect_timeout=1, socket_timeout=1, retry=Retry(NoBackoff(), 0)
    )
    try:
        yield
    finally:
        await app.state.cache.aclose()


app = FastAPI(lifespan=lifespan)


class NewItem(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


@app.middleware("http")
async def observe_request(request: Request, call_next):
    start = perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        duration = perf_counter() - start
        route = getattr(request.scope.get("route"), "path", "unmatched")
        requests.labels(request.method, route, status).inc()
        latency.observe(duration)
        if status >= 400:
            errors.inc()
        level = logging.ERROR if status >= 500 else logging.INFO
        logger.log(level, "%s %s returned %d in %.3fs", request.method, route, status, duration)


async def connect(**kwargs):
    try:
        # The libpq timeout alone does not cover a slow lookup of a stopped service.
        async with asyncio.timeout(2.5):
            return await psycopg.AsyncConnection.connect(
                connect_timeout=2, options="-c statement_timeout=2000", **kwargs
            )
    except TimeoutError as exc:
        raise psycopg.OperationalError("PostgreSQL connection attempt timed out") from exc


@app.exception_handler(psycopg.Error)
async def database_error(_request, exc):
    logger.error("PostgreSQL query failed: %s", exc)
    return JSONResponse({"detail": "PostgreSQL unavailable"}, status_code=503)


@app.get("/items")
async def get_items(response: Response):
    # Serialize cache fill and invalidation so an older read cannot refill after a write.
    async with app.state.cache_lock:
        try:
            cached = await app.state.cache.get(ITEMS_KEY)
            if cached is not None:
                response.headers["X-Cache"] = "HIT"
                return json.loads(cached)
        except RedisError as exc:
            logger.warning("Redis read failed: %s", exc)

        async with app.state.item_slots:
            async with await connect(row_factory=dict_row, autocommit=True) as db:
                cursor = await db.execute("SELECT id, name FROM items ORDER BY id")
                items = await cursor.fetchall()

        try:
            await app.state.cache.set(ITEMS_KEY, json.dumps(items), ex=ITEMS_TTL)
        except RedisError as exc:
            logger.warning("Redis write failed: %s", exc)
        response.headers["X-Cache"] = "MISS"
        return items


@app.post("/items", status_code=201)
async def create_item(item: NewItem):
    async with app.state.item_slots:
        async with await connect(row_factory=dict_row) as db:
            cursor = await db.execute("INSERT INTO items (name) VALUES (%s) RETURNING id, name", (item.name,))
            created = await cursor.fetchone()

    async with app.state.cache_lock:
        try:
            await app.state.cache.delete(ITEMS_KEY)
        except RedisError as exc:
            logger.warning("Redis invalidation failed: %s", exc)
    return created


async def check_postgres():
    async with app.state.health_slot:
        try:
            async with await connect(autocommit=True) as db:
                await db.execute("SELECT 1")
        except psycopg.Error as exc:
            logger.error("PostgreSQL health probe failed: %s", exc)
            return "unavailable"
    return "ok"


async def check_redis():
    try:
        await app.state.cache.ping()
    except RedisError as exc:
        logger.error("Redis health probe failed: %s", exc)
        return "unavailable"
    return "ok"


@app.get("/health")
async def health():
    postgres, redis = await asyncio.gather(check_postgres(), check_redis())
    healthy = postgres == redis == "ok"
    return JSONResponse(
        {"status": "ok" if healthy else "unhealthy", "checks": {"postgres": postgres, "redis": redis}},
        status_code=200 if healthy else 503,
    )


@app.get("/metrics")
async def metrics():
    count = limit = None
    async with app.state.metrics_slot:
        try:
            async with await connect(
                user=os.environ["METRICS_DB_USER"], password=os.environ["METRICS_DB_PASSWORD"],
                application_name="catalog-metrics", autocommit=True,
            ) as db:
                cursor = await db.execute(
                    "SELECT (SELECT count(*) FROM pg_stat_activity WHERE usename = roles.rolname), rolconnlimit "
                    "FROM pg_roles AS roles WHERE rolname = %s",
                    (os.environ["PGUSER"],),
                )
                sample = await cursor.fetchone()
                if sample is not None:
                    count, limit = sample
        except psycopg.Error as exc:
            logger.warning("PostgreSQL connection count unavailable: %s", exc)

    connections_available.set(count is not None)
    connections.set(float("nan") if count is None else count)
    connection_limit.set(float("nan") if limit is None else limit)
    return Response(generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST})


if __name__ == "__main__":
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    uvicorn.run(app, host="0.0.0.0", port=8000, workers=1, access_log=False, log_config=None)
