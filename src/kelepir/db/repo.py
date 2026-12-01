"""Typed data access for the shared tables (docs/contracts.md "DB access").

All functions take a :class:`~kelepir.db.connection.Database` first. Writes are single
transactions on the writer thread; reads use the reader connection. Functions never mutate the
models passed in. Timestamps default to ``core.timeutil.now()`` and may be injected for tests.

Module-owned tables (tsb_*, source_url, intake_session, claude_run details beyond
``add_claude_run``) may be queried directly by their owners through ``Database``.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

from kelepir.core.enums import (
    CallStatus,
    Category,
    Channel,
    JobKind,
    JobLane,
    JobState,
    ListingSource,
    OutboxState,
    PriceStatus,
    Stage,
)
from kelepir.core.models import (
    Evaluation,
    Fact,
    FairValue,
    FilterResult,
    Job,
    Listing,
    Negotiation,
    Observation,
    OutboxItem,
    PriceInfo,
    Question,
    Reason,
    Scores,
    canonical_json,
    dumps,
    loads,
)
from kelepir.core.timeutil import date_from_db, date_to_db, from_db, now, to_db
from kelepir.db.connection import Database

log = logging.getLogger(__name__)

# Job lease (robustness review MAJOR 2): a runner refreshes ``job.updated_at`` of the job it
# runs every JOB_LEASE_REFRESH_S seconds (touch_job / keep_job_lease); sweeps reset or fail only
# running jobs whose lease is older than JOB_LEASE_TIMEOUT_S (job_lease_cutoff).
JOB_LEASE_REFRESH_S = 30
JOB_LEASE_TIMEOUT_S = 120

# =========================================================================== listings

_LISTING_COLUMNS = (
    "source",
    "source_listing_id",
    "url",
    "visibility",
    "vehicle_id",
    "title",
    "description",
    "make",
    "model",
    "body",
    "package_text",
    "engine_text",
    "fuel",
    "gearbox_raw",
    "gearbox_class",
    "model_year",
    "first_reg_year",
    "km",
    "color",
    "city",
    "district",
    "seller_type",
    "listing_date",
    "family_key",
    "tsb_key",
    "provenance_json",
    "extra_json",
    "first_seen",
    "last_seen",
)

# New non-null values overwrite, NULL keeps the stored value.
_COALESCE_COLUMNS = (
    "url",
    "vehicle_id",
    "title",
    "description",
    "make",
    "model",
    "body",
    "package_text",
    "engine_text",
    "fuel",
    "gearbox_raw",
    "model_year",
    "first_reg_year",
    "km",
    "color",
    "city",
    "district",
    "listing_date",
    "family_key",
    "tsb_key",
)

_UPSERT_LISTING_SQL = (
    f"INSERT INTO listing ({', '.join(_LISTING_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in _LISTING_COLUMNS)}) "
    "ON CONFLICT(source, source_listing_id) DO UPDATE SET "
    + ", ".join(f"{c} = COALESCE(excluded.{c}, listing.{c})" for c in _COALESCE_COLUMNS)
    + ", visibility = CASE"
    " WHEN listing.visibility = 'full_inventory' OR excluded.visibility = 'full_inventory'"
    " THEN 'full_inventory'"
    " WHEN listing.visibility = 'alert_only' OR excluded.visibility = 'alert_only' THEN 'alert_only'"
    " ELSE 'user_submitted' END"
    ", gearbox_class = CASE WHEN excluded.gearbox_class = 'unknown'"
    " THEN listing.gearbox_class ELSE excluded.gearbox_class END"
    ", seller_type = CASE WHEN excluded.seller_type = 'unknown'"
    " THEN listing.seller_type ELSE excluded.seller_type END"
    ", provenance_json = json_patch(listing.provenance_json, excluded.provenance_json)"
    ", extra_json = json_patch(listing.extra_json, excluded.extra_json)"
    ", first_seen = MIN(listing.first_seen, excluded.first_seen)"
    ", last_seen = MAX(listing.last_seen, excluded.last_seen)"
    " RETURNING id"
)


async def upsert_listing(db: Database, listing: Listing, *, seen_at: datetime | None = None) -> int:
    """Insert or update a listing keyed by ``(source, source_listing_id)``; returns its id.

    Merge rules: non-null incoming fields overwrite, nulls keep stored values; an ``unknown``
    gearbox_class/seller_type never overwrites a known one; visibility keeps the most
    market-representative value (full_inventory > alert_only > user_submitted); provenance and
    extra are JSON-merged; first_seen = earliest, last_seen = latest. ``plate_norm`` links (and
    creates) a ``vehicle`` row.
    """
    ts = seen_at or now()
    first_seen = listing.first_seen or ts
    last_seen = listing.last_seen or ts
    values: dict[str, Any] = {
        "source": listing.source.value,
        "source_listing_id": listing.source_listing_id,
        "url": listing.url,
        "visibility": listing.visibility.value,
        "vehicle_id": listing.vehicle_id,
        "title": listing.title,
        "description": listing.description,
        "make": listing.make,
        "model": listing.model,
        "body": listing.body,
        "package_text": listing.package_text,
        "engine_text": listing.engine_text,
        "fuel": listing.fuel,
        "gearbox_raw": listing.gearbox_raw,
        "gearbox_class": listing.gearbox_class.value,
        "model_year": listing.model_year,
        "first_reg_year": listing.first_reg_year,
        "km": listing.km,
        "color": listing.color,
        "city": listing.city,
        "district": listing.district,
        "seller_type": listing.seller_type.value,
        "listing_date": date_to_db(listing.listing_date),
        "family_key": listing.family_key,
        "tsb_key": listing.tsb_key,
        "provenance_json": dumps({k: v.value for k, v in listing.provenance.items()}),
        "extra_json": dumps(listing.extra),
        "first_seen": to_db(first_seen),
        "last_seen": to_db(last_seen),
    }
    plate = listing.plate_norm

    def _fn(conn: sqlite3.Connection) -> int:
        if plate and values["vehicle_id"] is None:
            conn.execute(
                "INSERT INTO vehicle (plate_norm, created_at) VALUES (?, ?) "
                "ON CONFLICT(plate_norm) DO NOTHING",
                (plate, to_db(ts)),
            )
            values["vehicle_id"] = conn.execute(
                "SELECT id FROM vehicle WHERE plate_norm = ?", (plate,)
            ).fetchone()[0]
        row = conn.execute(_UPSERT_LISTING_SQL, [values[c] for c in _LISTING_COLUMNS]).fetchone()
        return int(row[0])

    return await db.write(_fn)


def _source_of(value: object) -> ListingSource:
    """A stored ``listing.source``; a value the enum no longer has (a retired source such as the
    removed Gözcü sites, decisions.md U20/U22) loads as ``other`` instead of failing the read."""
    try:
        return ListingSource(str(value))
    except ValueError:
        return ListingSource.OTHER


def _listing_from_row(row: dict[str, Any], price: PriceInfo | None) -> Listing:
    provenance = loads(row.get("provenance_json")) or {}
    return Listing(
        id=row["id"],
        source=_source_of(row["source"]),
        source_listing_id=row["source_listing_id"],
        url=row["url"],
        visibility=row["visibility"],
        vehicle_id=row["vehicle_id"],
        plate_norm=row.get("plate_norm"),
        title=row["title"],
        description=row["description"],
        make=row["make"],
        model=row["model"],
        body=row["body"],
        package_text=row["package_text"],
        engine_text=row["engine_text"],
        fuel=row["fuel"],
        gearbox_raw=row["gearbox_raw"],
        gearbox_class=row["gearbox_class"],
        model_year=row["model_year"],
        first_reg_year=row["first_reg_year"],
        km=row["km"],
        color=row["color"],
        city=row["city"],
        district=row["district"],
        seller_type=row["seller_type"],
        listing_date=date_from_db(row["listing_date"]),
        price=price,
        family_key=row["family_key"],
        tsb_key=row["tsb_key"],
        provenance=provenance,
        extra=loads(row.get("extra_json")) or {},
        first_seen=from_db(row["first_seen"]),
        last_seen=from_db(row["last_seen"]),
    )


async def _latest_price(db: Database, listing_id: int) -> PriceInfo | None:
    # Only rows that actually saw a price: a later km-only observation (e.g. a screenshot where
    # the price was not visible -> status 'belirsiz', raw/cash NULL) must not hide the known cash
    # price, or F2's band check is skipped (rules-spec review M6).
    row = await db.fetchone(
        "SELECT price_raw, price_status, price_cash FROM observation "
        "WHERE listing_id = ? AND (price_raw IS NOT NULL OR price_cash IS NOT NULL) "
        "ORDER BY observed_at DESC, id DESC LIMIT 1",
        (listing_id,),
    )
    if row is None:
        return None
    status = PriceStatus(row["price_status"]) if row["price_status"] else PriceStatus.BELIRSIZ
    amount = row["price_cash"] if status is PriceStatus.NAKIT else None
    return PriceInfo(raw=row["price_raw"], status=status, amount=amount, cash=row["price_cash"])


async def get_listing(db: Database, listing_id: int) -> Listing | None:
    """Listing with its plate (vehicle) and latest price (observation)."""
    row = await db.fetchone(
        "SELECT l.*, v.plate_norm AS plate_norm FROM listing l "
        "LEFT JOIN vehicle v ON v.id = l.vehicle_id WHERE l.id = ?",
        (listing_id,),
    )
    if row is None:
        return None
    return _listing_from_row(row, await _latest_price(db, listing_id))


async def find_listing(db: Database, source: str, source_listing_id: str) -> Listing | None:
    """Look a listing up by platform and platform ID (e.g. a sahibinden link's ID)."""
    listing_id = await db.fetchval(
        "SELECT id FROM listing WHERE source = ? AND source_listing_id = ?",
        (str(source), source_listing_id),
    )
    return await get_listing(db, listing_id) if listing_id is not None else None


async def touch_listings_seen(db: Database, listing_ids: Iterable[int], *, at: datetime | None = None) -> int:
    """``last_seen = at`` (now) for listings their corporate source still lists.

    Toyota, Otokoç, Ford 2.El and Otoshops listings are fetched again only when they change, so
    without this an unchanged car still on sale would leave the comps window (valuation
    ``comps_window_days``) and the price/km chart after a few weeks. Never moves ``last_seen``
    back. Returns the number of rows changed (verifier, round 2c; SOURCES integrator item)."""
    ids = sorted({int(i) for i in listing_ids})
    if not ids:
        return 0
    ts = to_db(at or now())

    def _fn(conn: sqlite3.Connection) -> int:
        changed = 0
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ", ".join("?" for _ in chunk)
            cur = conn.execute(f"UPDATE listing SET last_seen = ? WHERE last_seen < ? AND id IN ({marks})",
                               (ts, ts, *chunk))
            changed += cur.rowcount
        return changed

    return await db.write(_fn)


# =========================================================================== observations


async def add_observation(
    db: Database,
    listing_id: int,
    *,
    price: PriceInfo | None,
    km: int | None,
    channel: Channel | str,
    observed_at: datetime | None = None,
) -> int | None:
    """Append a price/km observation only when (price_cash, price_status, km) changed.

    Returns the new row id, or ``None`` when nothing changed or nothing was observed.
    """
    price_raw = price.raw if price else None
    status = price.status.value if price else None
    cash = price.cash if price else None
    if price_raw is None and cash is None and km is None:
        return None
    ts = to_db(observed_at or now())

    def _fn(conn: sqlite3.Connection) -> int | None:
        last = conn.execute(
            "SELECT price_status, price_cash, km FROM observation WHERE listing_id = ? "
            "ORDER BY observed_at DESC, id DESC LIMIT 1",
            (listing_id,),
        ).fetchone()
        if last is not None and (last["price_status"], last["price_cash"], last["km"]) == (status, cash, km):
            return None
        cur = conn.execute(
            "INSERT INTO observation (listing_id, observed_at, price_raw, price_status, price_cash, "
            "km, channel) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (listing_id, ts, price_raw, status, cash, km, str(channel)),
        )
        return cur.lastrowid

    return await db.write(_fn)


async def get_observations(db: Database, listing_id: int) -> list[Observation]:
    """Observation history, oldest first."""
    rows = await db.fetchall(
        "SELECT * FROM observation WHERE listing_id = ? ORDER BY observed_at, id", (listing_id,)
    )
    return [
        Observation(
            id=r["id"],
            listing_id=r["listing_id"],
            observed_at=from_db(r["observed_at"]),
            price_raw=r["price_raw"],
            price_status=r["price_status"],
            price_cash=r["price_cash"],
            km=r["km"],
            channel=r["channel"],
        )
        for r in rows
    ]


# =========================================================================== facts


def _insert_facts(conn: sqlite3.Connection, listing_id: int, facts: Iterable[Fact], ts: str) -> int:
    inserted = 0
    for fact in facts:
        value_json = canonical_json(fact.value)
        cur = conn.execute(
            "INSERT INTO fact (listing_id, field, value_json, source, evidence, confidence, created_at) "
            "SELECT ?, ?, ?, ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM fact WHERE listing_id = ? "
            "AND field = ? AND value_json = ? AND source = ? AND evidence IS ?)",
            (
                listing_id,
                fact.field,
                value_json,
                fact.source.value,
                fact.evidence,
                fact.confidence,
                to_db(fact.created_at) if fact.created_at else ts,
                listing_id,
                fact.field,
                value_json,
                fact.source.value,
                fact.evidence,
            ),
        )
        inserted += cur.rowcount
    return inserted


async def add_facts(db: Database, listing_id: int, facts: Sequence[Fact]) -> int:
    """Store facts; exact duplicates (field, value, source, evidence) are skipped. Returns count."""
    if not facts:
        return 0
    ts = to_db(now())
    return await db.write(lambda conn: _insert_facts(conn, listing_id, facts, ts))


async def get_facts(db: Database, listing_id: int, *, fields: Sequence[str] | None = None) -> list[Fact]:
    """All facts of a listing in insertion order (optionally only some fields)."""
    sql = "SELECT * FROM fact WHERE listing_id = ?"
    params: list[Any] = [listing_id]
    if fields:
        sql += f" AND field IN ({', '.join('?' for _ in fields)})"
        params.extend(fields)
    rows = await db.fetchall(sql + " ORDER BY id", params)
    return [
        Fact(
            id=r["id"],
            field=r["field"],
            value=loads(r["value_json"]),
            source=r["source"],
            evidence=r["evidence"],
            confidence=r["confidence"],
            created_at=from_db(r["created_at"]),
        )
        for r in rows
    ]


# =========================================================================== evaluations


async def save_evaluation(db: Database, listing_id: int, evaluation: Evaluation) -> int:
    """Store an evaluation (and its new ``facts``, deduplicated) atomically; returns its id."""
    ev = evaluation
    ts = to_db(ev.created_at)

    def _fn(conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            "INSERT INTO evaluation (listing_id, stage, filter_failed, category, ai_category, tier, "
            "delivery, rule_row, reasons_json, questions_json, filter_json, fair_value_json, "
            "negotiation_json, scores_json, report_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                listing_id,
                ev.stage.value,
                ev.filter_result.failed_step.value if ev.filter_result.failed_step else None,
                ev.category.value if ev.category else None,
                ev.ai_category.value if ev.ai_category else None,
                ev.tier.value if ev.tier else None,
                ev.delivery.value,
                ev.rule_row,
                dumps([r.model_dump(mode="json") for r in ev.reasons]),
                dumps([q.model_dump(mode="json") for q in ev.questions]),
                ev.filter_result.model_dump_json(),
                ev.fair_value.model_dump_json() if ev.fair_value else None,
                ev.negotiation.model_dump_json() if ev.negotiation else None,
                ev.scores.model_dump_json(),
                dumps(ev.report) if ev.report is not None else None,
                ts,
            ),
        )
        if ev.facts:
            _insert_facts(conn, listing_id, ev.facts, ts)
        return int(cur.lastrowid)

    return await db.write(_fn)


def _evaluation_from_row(row: dict[str, Any]) -> Evaluation:
    fair_value = loads(row["fair_value_json"])
    negotiation = loads(row["negotiation_json"])
    return Evaluation(
        id=row["id"],
        listing_id=row["listing_id"],
        stage=row["stage"],
        category=row["category"],
        ai_category=row["ai_category"],
        tier=row["tier"],
        delivery=row["delivery"],
        rule_row=row["rule_row"],
        reasons=[Reason.model_validate(r) for r in loads(row["reasons_json"]) or []],
        questions=[Question.model_validate(q) for q in loads(row["questions_json"]) or []],
        filter_result=FilterResult.model_validate(loads(row["filter_json"]) or {}),
        fair_value=FairValue.model_validate(fair_value) if fair_value else None,
        negotiation=Negotiation.model_validate(negotiation) if negotiation else None,
        scores=Scores.model_validate(loads(row["scores_json"]) or {}),
        report=loads(row["report_json"]),
        created_at=from_db(row["created_at"]),
    )


async def latest_evaluation(db: Database, listing_id: int, *, stage: Stage | None = None) -> Evaluation | None:
    sql = "SELECT * FROM evaluation WHERE listing_id = ?"
    params: list[Any] = [listing_id]
    if stage is not None:
        sql += " AND stage = ?"
        params.append(Stage(stage).value)
    row = await db.fetchone(sql + " ORDER BY created_at DESC, id DESC LIMIT 1", params)
    return _evaluation_from_row(row) if row else None


async def list_evaluations(
    db: Database,
    *,
    since: datetime | None = None,
    category: Category | None = None,
    stage: Stage | None = None,
    filtered_only: bool = False,
    limit: int = 100,
) -> list[Evaluation]:
    """Recent evaluations, newest first. ``filtered_only`` = F1-F4 rejects (Elenenler page)."""
    clauses: list[str] = []
    params: list[Any] = []
    if since is not None:
        clauses.append("created_at >= ?")
        params.append(to_db(since))
    if category is not None:
        clauses.append("category = ?")
        params.append(Category(category).value)
    if stage is not None:
        clauses.append("stage = ?")
        params.append(Stage(stage).value)
    if filtered_only:
        clauses.append("filter_failed IS NOT NULL")
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = await db.fetchall(
        f"SELECT * FROM evaluation{where} ORDER BY created_at DESC, id DESC LIMIT ?", [*params, limit]
    )
    return [_evaluation_from_row(r) for r in rows]


# =========================================================================== jobs


def _job_from_row(row: dict[str, Any]) -> Job:
    return Job(
        id=row["id"],
        listing_id=row["listing_id"],
        lane=row["lane"],
        kind=row["kind"],
        priority=row["priority"],
        state=row["state"],
        idem_key=row["idem_key"],
        attempts=row["attempts"],
        park_until=from_db(row["park_until"]),
        error=row["error"],
        payload=loads(row["payload_json"]) or {},
        result=loads(row["result_json"]),
        created_at=from_db(row["created_at"]),
        updated_at=from_db(row["updated_at"]),
        started_at=from_db(row["started_at"]),
        finished_at=from_db(row["finished_at"]),
    )


async def enqueue_job(
    db: Database,
    *,
    kind: JobKind,
    lane: JobLane,
    idem_key: str,
    listing_id: int | None = None,
    priority: int = 50,
    payload: dict[str, Any] | None = None,
    requeue: bool = False,
) -> tuple[int, bool]:
    """Enqueue a job idempotently by ``idem_key`` (e.g. listing + content hash).

    Returns ``(job_id, created)``. An existing job is left alone, unless ``requeue=True`` and it
    is done/failed/parked, in which case it goes back to pending (``created`` is then True) as a
    fresh job: ``attempts = 0`` and ``result_json``/``error``/``park_until``/``finished_at``
    cleared, so a "Yeniden analiz" does not inherit the old run's retry counters or its
    ``fewer_images`` flag (spec 7: one retry with fewer images per run).
    """
    ts = to_db(now())

    def _fn(conn: sqlite3.Connection) -> tuple[int, bool]:
        row = conn.execute(
            "INSERT INTO job (listing_id, lane, kind, priority, state, idem_key, payload_json, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?) "
            "ON CONFLICT(idem_key) DO NOTHING RETURNING id",
            (listing_id, JobLane(lane).value, JobKind(kind).value, priority, idem_key,
             dumps(payload or {}), ts, ts),
        ).fetchone()
        if row is not None:
            return int(row[0]), True
        existing = conn.execute("SELECT id, state FROM job WHERE idem_key = ?", (idem_key,)).fetchone()
        if requeue and existing["state"] in ("done", "failed", "parked"):
            conn.execute(
                "UPDATE job SET state = 'pending', park_until = NULL, error = NULL, result_json = NULL, "
                "attempts = 0, finished_at = NULL, priority = ?, updated_at = ? WHERE id = ?",
                (priority, ts, existing["id"]),
            )
            return int(existing["id"]), True
        return int(existing["id"]), False

    return await db.write(_fn)


async def claim_job(
    db: Database,
    lane: JobLane,
    *,
    kinds: Sequence[JobKind] | None = None,
    at: datetime | None = None,
    newest_first: bool = False,
) -> Job | None:
    """Atomically take the next job of a lane: lowest priority value, then oldest (``newest_first``:
    the newest - the automatic lane, U24 'newest first' inside a priority).

    Pending jobs and parked jobs whose ``park_until`` has passed are eligible. The job becomes
    ``running`` with ``attempts + 1`` and ``started_at`` set.
    """
    ts = to_db(at or now())
    kind_filter = ""
    params: list[Any] = [ts, ts, JobLane(lane).value, ts]
    if kinds:
        kind_filter = f" AND kind IN ({', '.join('?' for _ in kinds)})"
        params.extend(JobKind(k).value for k in kinds)
    order = "created_at DESC, id DESC" if newest_first else "created_at ASC, id ASC"
    sql = (
        "UPDATE job SET state = 'running', attempts = attempts + 1, started_at = ?, updated_at = ?, "
        "park_until = NULL WHERE id = (SELECT id FROM job WHERE lane = ? AND (state = 'pending' "
        "OR (state = 'parked' AND park_until IS NOT NULL AND park_until <= ?))"
        f"{kind_filter} ORDER BY priority ASC, {order} LIMIT 1) RETURNING *"
    )
    rows = await db.execute_returning(sql, params)
    return _job_from_row(rows[0]) if rows else None


async def promote_job(db: Database, job_id: int, *, lane: JobLane, priority: int) -> bool:
    """Move a waiting job (pending or parked) to another lane / priority - e.g. the user sends a
    listing whose automatic AI job still waits in lane A (U24). Returns whether a job moved."""
    res = await db.execute(
        "UPDATE job SET lane = ?, priority = ?, updated_at = ? WHERE id = ? AND state IN ('pending', 'parked')",
        (JobLane(lane).value, int(priority), to_db(now()), int(job_id)),
    )
    return bool(res.rowcount)


async def claim_job_by_id(db: Database, job_id: int, *, at: datetime | None = None) -> Job | None:
    """Atomically take one specific job (pending, or parked) — e.g. the CLI running the deep
    analysis it just queued. ``None`` when the job is missing, running or finished."""
    ts = to_db(at or now())
    rows = await db.execute_returning(
        "UPDATE job SET state = 'running', attempts = attempts + 1, started_at = ?, updated_at = ?, "
        "park_until = NULL WHERE id = ? AND state IN ('pending', 'parked') RETURNING *",
        (ts, ts, job_id),
    )
    return _job_from_row(rows[0]) if rows else None


async def finish_job(
    db: Database,
    job_id: int,
    *,
    state: JobState,
    error: str | None = None,
    result: dict[str, Any] | None = None,
    park_until: datetime | None = None,
) -> None:
    """Record the outcome of a job.

    ``done``/``failed`` set ``finished_at``; ``parked`` needs ``park_until``; ``pending`` puts the
    job back in the queue (retry). ``result`` (e.g. usage) is stored as JSON when given.
    """
    state = JobState(state)
    if state is JobState.RUNNING:
        raise ValueError("finish_job cannot set state 'running'")
    if state is JobState.PARKED and park_until is None:
        raise ValueError("parking a job needs park_until")
    ts = to_db(now())
    finished = ts if state in (JobState.DONE, JobState.FAILED) else None
    await db.execute(
        "UPDATE job SET state = ?, error = ?, result_json = COALESCE(?, result_json), park_until = ?, "
        "finished_at = COALESCE(?, finished_at), updated_at = ? WHERE id = ?",
        (state.value, error, dumps(result) if result is not None else None, to_db(park_until),
         finished, ts, job_id),
    )


async def touch_job(db: Database, job_id: int, *, at: datetime | None = None) -> bool:
    """Job lease heartbeat: set ``updated_at`` of a *running* job to now (or ``at``).

    The runner calls this every :data:`JOB_LEASE_REFRESH_S` seconds while a job runs (see
    :func:`keep_job_lease`), so :func:`reset_running_jobs` / :func:`fail_exhausted_jobs` with
    ``stale_before`` can tell a job a live process is running (fresh ``updated_at``) from one
    left behind by a killed process. Returns False when the job is no longer running (finished,
    missing, or already reset by a stale sweep), True otherwise.
    """
    res = await db.execute(
        "UPDATE job SET updated_at = ? WHERE id = ? AND state = 'running'", (to_db(at or now()), job_id)
    )
    return res.rowcount == 1


def job_lease_cutoff(at: datetime | None = None, *, timeout_s: float = JOB_LEASE_TIMEOUT_S) -> datetime:
    """``stale_before`` for the sweeps: a running job not touched since this moment is stale."""
    return (at or now()) - timedelta(seconds=timeout_s)


async def reset_running_jobs(db: Database, *, stale_before: datetime | None = None) -> int:
    """Recovery: ``running`` jobs go back to ``pending``. Returns the count.

    ``stale_before=None`` resets every running job (old startup behaviour; only safe when no
    other process can be running a job). With ``stale_before`` (e.g. ``job_lease_cutoff()``),
    only jobs whose lease (``updated_at``, refreshed by :func:`touch_job`) is older than that
    moment are reset, so a job another live process is running stays untouched. Only use
    ``stale_before`` together with the lease: an un-touched job older than the cutoff counts as
    abandoned even if it is still running.
    """
    sql = "UPDATE job SET state = 'pending', updated_at = ? WHERE state = 'running'"
    params: list[Any] = [to_db(now())]
    if stale_before is not None:
        sql += " AND updated_at < ?"
        params.append(to_db(stale_before))
    res = await db.execute(sql, params)
    return res.rowcount


async def fail_exhausted_jobs(
    db: Database,
    max_attempts: int = 3,
    *,
    stale_before: datetime | None = None,
    error: str | None = None,
) -> list[int]:
    """Mark ``running`` jobs with ``attempts >= max_attempts`` as ``failed``; returns their ids.

    Call it right *before* :func:`reset_running_jobs` (at runner start and in the periodic stale
    sweep, with the same ``stale_before``): a job that kills the process (native PyMuPDF crash,
    out of memory, watchdog exit) would otherwise be reset and claimed first at every start, a
    crash loop. ``attempts`` counts every claim (retries included). ``stale_before`` as in
    :func:`reset_running_jobs` keeps jobs with a fresh lease untouched. ``error`` replaces the
    default Turkish message.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    ts = to_db(now())
    sql = (
        "UPDATE job SET state = 'failed', park_until = NULL, finished_at = ?, updated_at = ?, "
        "error = COALESCE(?, 'other: ' || attempts || '. denemede de yarıda kaldı (uygulama iş "
        "sırasında kapanmış ya da çökmüş olabilir); otomatik olarak yeniden denenmeyecek.') "
        "WHERE state = 'running' AND attempts >= ?"
    )
    params: list[Any] = [ts, ts, error, max_attempts]
    if stale_before is not None:
        sql += " AND updated_at < ?"
        params.append(to_db(stale_before))
    rows = await db.execute_returning(sql + " RETURNING id", params)
    return sorted(int(r["id"]) for r in rows)


@asynccontextmanager
async def keep_job_lease(
    db: Database, job_id: int, *, interval_s: float = JOB_LEASE_REFRESH_S
) -> AsyncIterator[None]:
    """Refresh the job's lease (:func:`touch_job`) every ``interval_s`` while the body runs::

        async with repo.keep_job_lease(db, job.id):
            result = await handler(job)

    The refresher is a background task that is cancelled when the body ends (also on errors or
    cancellation). Refresh errors are logged, never raised into the body; it stops by itself
    once the job is no longer running.
    """
    if interval_s <= 0:
        raise ValueError("interval_s must be positive")

    async def _refresh() -> None:
        while True:
            await asyncio.sleep(interval_s)
            try:
                still_running = await touch_job(db, job_id)
            except Exception:  # CancelledError is not an Exception: cancellation still ends the loop
                log.warning("job %s: lease refresh failed", job_id, exc_info=True)
                continue
            if not still_running:
                log.warning("job %s: no longer running; lease refresh stopped", job_id)
                return

    task = asyncio.create_task(_refresh(), name=f"kelepir-job-lease-{job_id}")
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise  # the body's own task is being cancelled: keep propagating it
        except Exception:
            log.debug("job %s: lease refresher ended with an error", job_id, exc_info=True)


async def get_job(db: Database, job_id: int) -> Job | None:
    row = await db.fetchone("SELECT * FROM job WHERE id = ?", (job_id,))
    return _job_from_row(row) if row else None


async def count_jobs(
    db: Database,
    *,
    lane: JobLane | None = None,
    kinds: Sequence[JobKind] | None = None,
    states: Sequence[JobState] | None = None,
    started_since: datetime | None = None,
) -> int:
    """Count jobs (e.g. lane A jobs started today, for the daily cap)."""
    clauses: list[str] = []
    params: list[Any] = []
    if lane is not None:
        clauses.append("lane = ?")
        params.append(JobLane(lane).value)
    if kinds:
        clauses.append(f"kind IN ({', '.join('?' for _ in kinds)})")
        params.extend(JobKind(k).value for k in kinds)
    if states:
        clauses.append(f"state IN ({', '.join('?' for _ in states)})")
        params.extend(JobState(s).value for s in states)
    if started_since is not None:
        clauses.append("started_at IS NOT NULL AND started_at >= ?")
        params.append(to_db(started_since))
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    return int(await db.fetchval(f"SELECT COUNT(*) FROM job{where}", params, default=0))


async def add_claude_run(
    db: Database,
    *,
    kind: JobKind | str,
    started_at: datetime,
    job_id: int | None = None,
    lane: JobLane | str | None = None,
    model: str | None = None,
    duration_ms: int | None = None,
    subtype: str | None = None,
    num_turns: int | None = None,
    usage: dict[str, Any] | None = None,
    cost_usd: float | None = None,
    error_class: str | None = None,
    credential_expires_at: datetime | None = None,
) -> int:
    """Record one claude invocation (quota accounting, Durum page)."""
    res = await db.execute(
        "INSERT INTO claude_run (job_id, kind, lane, model, started_at, duration_ms, subtype, "
        "num_turns, usage_json, cost_usd, error_class, credential_expires_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (job_id, str(kind), str(lane) if lane is not None else None, model, to_db(started_at),
         duration_ms, subtype, num_turns, dumps(usage) if usage is not None else None, cost_usd,
         error_class, to_db(credential_expires_at)),
    )
    return int(res.lastrowid or 0)


# =========================================================================== outbox


def _outbox_from_row(row: dict[str, Any]) -> OutboxItem:
    return OutboxItem(
        id=row["id"],
        dedupe_key=row["dedupe_key"],
        channel=row["channel"],
        chat_id=row["chat_id"],
        kind=row["kind"],
        listing_id=row["listing_id"],
        payload=loads(row["payload_json"]) or {},
        state=row["state"],
        attempts=row["attempts"],
        error=row["error"],
        message_ids=loads(row["message_ids_json"]) or [],
        created_at=from_db(row["created_at"]),
        sent_at=from_db(row["sent_at"]),
    )


async def outbox_add(
    db: Database,
    *,
    dedupe_key: str,
    kind: str,
    payload: dict[str, Any],
    chat_id: str | None = None,
    listing_id: int | None = None,
    channel: str = "telegram",
) -> tuple[int, bool]:
    """Queue a notification; a repeated ``dedupe_key`` is ignored. Returns ``(id, created)``."""
    ts = to_db(now())

    def _fn(conn: sqlite3.Connection) -> tuple[int, bool]:
        row = conn.execute(
            "INSERT INTO outbox (dedupe_key, channel, chat_id, kind, listing_id, payload_json, state, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?) "
            "ON CONFLICT(dedupe_key) DO NOTHING RETURNING id",
            (dedupe_key, channel, chat_id, kind, listing_id, dumps(payload), ts),
        ).fetchone()
        if row is not None:
            return int(row[0]), True
        existing = conn.execute("SELECT id FROM outbox WHERE dedupe_key = ?", (dedupe_key,)).fetchone()
        return int(existing[0]), False

    return await db.write(_fn)


async def outbox_pending(db: Database, *, channel: str | None = None, limit: int = 50) -> list[OutboxItem]:
    """Pending items, oldest first."""
    sql = "SELECT * FROM outbox WHERE state = 'pending'"
    params: list[Any] = []
    if channel is not None:
        sql += " AND channel = ?"
        params.append(channel)
    rows = await db.fetchall(sql + " ORDER BY created_at, id LIMIT ?", [*params, limit])
    return [_outbox_from_row(r) for r in rows]


async def outbox_get(db: Database, dedupe_key: str) -> OutboxItem | None:
    row = await db.fetchone("SELECT * FROM outbox WHERE dedupe_key = ?", (dedupe_key,))
    return _outbox_from_row(row) if row else None


async def outbox_mark_sent(db: Database, item_id: int, message_ids: Sequence[int]) -> None:
    """Mark as sent and store the Telegram message ids (needed for edits/replies)."""
    await db.execute(
        "UPDATE outbox SET state = 'sent', sent_at = ?, message_ids_json = ?, error = NULL, "
        "attempts = attempts + 1 WHERE id = ?",
        (to_db(now()), dumps(list(message_ids)), item_id),
    )


async def outbox_mark_failed(db: Database, item_id: int, error: str, *, final: bool = False) -> None:
    """Record a delivery error; ``final=True`` gives up (state ``failed``), else stays pending."""
    state = OutboxState.FAILED.value if final else OutboxState.PENDING.value
    await db.execute(
        "UPDATE outbox SET state = ?, error = ?, attempts = attempts + 1 WHERE id = ?",
        (state, error, item_id),
    )


# =========================================================================== processed e-mail


async def mark_email_processed(
    db: Database,
    uidvalidity: int,
    uid: int,
    *,
    message_id: str | None = None,
    received_at: datetime | None = None,
    kind: str | None = None,
) -> bool:
    """Record an IMAP message as processed. Returns False if it was already recorded."""
    res = await db.execute(
        "INSERT OR IGNORE INTO processed_email (uidvalidity, uid, message_id, received_at, kind, "
        "processed_at) VALUES (?, ?, ?, ?, ?, ?)",
        (uidvalidity, uid, message_id, to_db(received_at), kind, to_db(now())),
    )
    return res.rowcount == 1


async def is_email_processed(db: Database, uidvalidity: int, uid: int) -> bool:
    return (
        await db.fetchval(
            "SELECT 1 FROM processed_email WHERE uidvalidity = ? AND uid = ?", (uidvalidity, uid)
        )
        is not None
    )


async def is_message_id_processed(db: Database, message_id: str) -> bool:
    return await db.fetchval("SELECT 1 FROM processed_email WHERE message_id = ?", (message_id,)) is not None


async def last_processed_uid(db: Database, uidvalidity: int) -> int | None:
    """Highest processed UID for a UIDVALIDITY (IMAP catch-up starts at this + 1)."""
    return await db.fetchval("SELECT MAX(uid) FROM processed_email WHERE uidvalidity = ?", (uidvalidity,))


# =========================================================================== settings / state


async def get_settings_overrides(db: Database) -> dict[str, Any]:
    """All runtime settings overrides as ``{dotted.key: value}`` (see config.loader)."""
    rows = await db.fetchall("SELECT key, value_json FROM settings_override ORDER BY key")
    return {r["key"]: loads(r["value_json"]) for r in rows}


async def set_settings_override(db: Database, key: str, value: Any) -> None:
    await db.execute(
        "INSERT INTO settings_override (key, value_json, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
        (key, dumps(value), to_db(now())),
    )


async def delete_settings_override(db: Database, key: str) -> bool:
    res = await db.execute("DELETE FROM settings_override WHERE key = ?", (key,))
    return res.rowcount > 0


async def get_state(db: Database, key: str, default: Any = None) -> Any:
    """Runtime state value (``app_state``), e.g. lane A parked-until or credential expiry."""
    raw = await db.fetchval("SELECT value_json FROM app_state WHERE key = ?", (key,))
    return loads(raw) if raw is not None else default


async def set_state(db: Database, key: str, value: Any) -> None:
    await db.execute(
        "INSERT INTO app_state (key, value_json, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
        (key, dumps(value), to_db(now())),
    )


async def delete_state(db: Database, key: str) -> bool:
    res = await db.execute("DELETE FROM app_state WHERE key = ?", (key,))
    return res.rowcount > 0


# =========================================================================== research cache


async def research_cache_get(
    db: Database,
    key: str,
    *,
    ttl_days: float = 7,
    at: datetime | None = None,
) -> dict[str, Any] | None:
    """Cached model research, or ``None`` when missing or older than ``ttl_days``."""
    row = await db.fetchone("SELECT content_json, created_at FROM model_research_cache WHERE key = ?", (key,))
    if row is None:
        return None
    created = from_db(row["created_at"])
    if created is None or created < (at or now()) - timedelta(days=ttl_days):
        return None
    return loads(row["content_json"])


async def research_cache_put(
    db: Database,
    key: str,
    content: dict[str, Any],
    *,
    created_at: datetime | None = None,
) -> None:
    await db.execute(
        "INSERT INTO model_research_cache (key, content_json, created_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET content_json = excluded.content_json, created_at = excluded.created_at",
        (key, dumps(content), to_db(created_at or now())),
    )


# =========================================================================== attachments


async def add_attachment(db: Database, listing_id: int, *, kind: str, path: str, sha256: str) -> int:
    """Register a file of a listing (same sha256 twice -> existing id)."""

    def _fn(conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "INSERT INTO attachment (listing_id, kind, path, sha256, created_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(listing_id, sha256) DO NOTHING RETURNING id",
            (listing_id, kind, path, sha256, to_db(now())),
        ).fetchone()
        if row is not None:
            return int(row[0])
        return int(
            conn.execute(
                "SELECT id FROM attachment WHERE listing_id = ? AND sha256 = ?", (listing_id, sha256)
            ).fetchone()[0]
        )

    return await db.write(_fn)


async def list_attachments(db: Database, listing_id: int) -> list[dict[str, Any]]:
    return await db.fetchall("SELECT * FROM attachment WHERE listing_id = ? ORDER BY id", (listing_id,))


# =========================================================================== user actions


async def add_user_outcome(db: Database, listing_id: int, outcome: str, note: str | None = None) -> int:
    """Store an outcome tap (OutcomeKind value) with optional details (amount, Geç reason)."""
    res = await db.execute(
        "INSERT INTO user_outcome (listing_id, outcome, note, created_at) VALUES (?, ?, ?, ?)",
        (listing_id, str(outcome), note, to_db(now())),
    )
    return int(res.lastrowid or 0)


async def list_user_outcomes(db: Database, listing_id: int) -> list[dict[str, Any]]:
    return await db.fetchall(
        "SELECT * FROM user_outcome WHERE listing_id = ? ORDER BY created_at, id", (listing_id,)
    )


async def set_tracked(db: Database, listing_id: int, tracked: bool, *, note: str | None = None) -> None:
    """Add to / remove from 'Takip'."""
    if tracked:
        await db.execute(
            "INSERT INTO tracked (listing_id, note, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(listing_id) DO UPDATE SET note = COALESCE(excluded.note, tracked.note)",
            (listing_id, note, to_db(now())),
        )
    else:
        await db.execute("DELETE FROM tracked WHERE listing_id = ?", (listing_id,))


async def is_tracked(db: Database, listing_id: int) -> bool:
    return await db.fetchval("SELECT 1 FROM tracked WHERE listing_id = ?", (listing_id,)) is not None


async def list_tracked_ids(db: Database) -> list[int]:
    rows = await db.fetchall("SELECT listing_id FROM tracked ORDER BY created_at DESC")
    return [r["listing_id"] for r in rows]


async def set_call_status(db: Database, listing_id: int, status: CallStatus, *, note: str | None = None) -> None:
    """Upsert the 'Aranacaklar' status of a listing."""
    await db.execute(
        "INSERT INTO call_list (listing_id, status, note, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(listing_id) DO UPDATE SET status = excluded.status, "
        "note = COALESCE(excluded.note, call_list.note), updated_at = excluded.updated_at",
        (listing_id, CallStatus(status).value, note, to_db(now())),
    )


async def list_call_list(db: Database, *, statuses: Sequence[CallStatus] | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM call_list"
    params: list[Any] = []
    if statuses:
        sql += f" WHERE status IN ({', '.join('?' for _ in statuses)})"
        params.extend(CallStatus(s).value for s in statuses)
    return await db.fetchall(sql + " ORDER BY updated_at DESC", params)


# =========================================================================== source health


async def update_source_health(
    db: Database,
    source: str,
    *,
    state: str,
    ok: bool = False,
    error: str | None = None,
    expected_gap_s: int | None = None,
    baseline_done: bool | None = None,
) -> None:
    """Upsert a source's health row. ``ok=True`` stamps last_ok_at; ``error`` stamps last_error."""
    ts = to_db(now())
    await db.execute(
        "INSERT INTO source_health (source, state, last_ok_at, last_error, last_error_at, "
        "expected_gap_s, baseline_done, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(source) DO UPDATE SET state = excluded.state, "
        "last_ok_at = COALESCE(excluded.last_ok_at, source_health.last_ok_at), "
        "last_error = COALESCE(excluded.last_error, source_health.last_error), "
        "last_error_at = COALESCE(excluded.last_error_at, source_health.last_error_at), "
        "expected_gap_s = COALESCE(excluded.expected_gap_s, source_health.expected_gap_s), "
        "baseline_done = MAX(source_health.baseline_done, excluded.baseline_done), "
        "updated_at = excluded.updated_at",
        (source, state, ts if ok else None, error, ts if error else None, expected_gap_s,
         1 if baseline_done else 0, ts),
    )


async def get_source_health(db: Database, source: str) -> dict[str, Any] | None:
    return await db.fetchone("SELECT * FROM source_health WHERE source = ?", (source,))


async def list_source_health(db: Database) -> list[dict[str, Any]]:
    return await db.fetchall("SELECT * FROM source_health ORDER BY source")
