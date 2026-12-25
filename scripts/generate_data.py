import argparse
import hashlib
import json
import os
import random
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import psycopg

NAMES = ["Priya", "Ram", "Elena", "Kenji", "Sora", "Nadia", "Vikram", "Lina", "Ananya", "Mateo"]
ITEMS = [
    "the roadmap",
    "the budget",
    "the report",
    "the proposal",
    "the API spec",
    "the design deck",
    "the migration plan",
    "the security audit",
]
NON_COMMITMENT_NOTES = [
    "Attendees: Priya, Ram. Reviewed sprint velocity.",
    "We discussed architecture trade-offs for the storage layer.",
    "Maybe we could revisit pricing next quarter.",
    "I did not promise the vendor an extension on Friday.",
]


def _pick_user(idx: int, total_users: int, hot_user_ratio: float, rng: random.Random) -> str:
    if rng.random() < hot_user_ratio:
        return "user-hot-0001"
    return f"user-{((idx % max(1, total_users - 1)) + 2):05d}"


def generate_synthetic_data(
    *,
    database_url: str,
    note_count: int,
    user_count: int,
    hot_user_ratio: float,
    candidate_density: float,
    confirmed_density: float,
    correction_density: float,
    revocation_density: float,
    seed: int,
    batch_size: int = 1000,
) -> dict[str, object]:
    dsn = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    rng = random.Random(seed)
    base_time = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    ref_date = date(2026, 12, 20)

    started = time.perf_counter()
    notes_inserted = 0
    candidates_inserted = 0
    commitments_inserted = 0
    corrections_inserted = 0
    revocations_inserted = 0
    tasks_inserted = 0
    user_positions: dict[str, int] = {}

    with psycopg.connect(dsn) as conn:
        for batch_start in range(0, note_count, batch_size):
            batch_end = min(note_count, batch_start + batch_size)
            note_rows: list[tuple] = []
            cand_rows: list[tuple] = []
            cf_rows: list[tuple] = []
            comm_rows: list[tuple] = []
            cmf_rows: list[tuple] = []
            task_rows: list[tuple] = []
            event_rows: list[tuple] = []

            for idx in range(batch_start, batch_end):
                user_id = _pick_user(idx, user_count, hot_user_ratio, rng)
                name = rng.choice(NAMES)
                item = rng.choice(ITEMS)
                due_offset = rng.randint(-3, 14)
                due_dt = ref_date + timedelta(days=due_offset)
                created_at = base_time + timedelta(seconds=idx)
                note_id = uuid.uuid4()

                has_candidate = rng.random() < candidate_density
                if has_candidate:
                    content = f"I promised {name} {item} by {due_dt.isoformat()}."
                else:
                    content = rng.choice(NON_COMMITMENT_NOTES)

                is_revoked = has_candidate and (rng.random() < revocation_density)
                revoked_at = created_at + timedelta(minutes=30) if is_revoked else None
                rev_reason = "synthetic_revocation" if is_revoked else None
                note_rows.append(
                    (note_id, user_id, content, created_at, ref_date, revoked_at, rev_reason)
                )
                notes_inserted += 1
                if is_revoked:
                    revocations_inserted += 1

                pos = user_positions.get(user_id, 0) + 1
                user_positions[user_id] = pos
                event_rows.append(
                    (
                        uuid.uuid4(),
                        user_id,
                        pos,
                        "note_created",
                        "note",
                        note_id,
                        1,
                        json.dumps({"note_id": str(note_id), "seed": seed}),
                        created_at,
                    )
                )

                if not has_candidate:
                    continue

                is_confirmed = rng.random() < confirmed_density
                cand_status = (
                    "invalidated"
                    if (is_revoked and not is_confirmed)
                    else ("confirmed" if is_confirmed else "pending")
                )
                cand_id = uuid.uuid4()
                fp = hashlib.sha256(f"{seed}:{idx}:{note_id}".encode()).hexdigest()
                span_end = len(content)
                cand_rows.append(
                    (
                        cand_id,
                        user_id,
                        note_id,
                        "rules",
                        cand_status,
                        "[]",
                        "[]",
                        0,
                        span_end,
                        fp,
                        created_at,
                        created_at if is_confirmed else None,
                    )
                )
                candidates_inserted += 1

                r_start = content.index(name)
                r_end = r_start + len(name)
                i_start = content.index(item)
                i_end = i_start + len(item)
                d_str = due_dt.isoformat()
                d_start = content.index(d_str)
                d_end = d_start + len(d_str)

                field_specs = [
                    ("promisor", "I", "I", 0, 1),
                    ("recipient", name, name, r_start, r_end),
                    ("item", item, item, i_start, i_end),
                    ("due_date", d_str, d_str, d_start, d_end),
                ]
                for fname, raw_v, norm_v, fs, fe in field_specs:
                    cf_rows.append(
                        (
                            uuid.uuid4(),
                            user_id,
                            cand_id,
                            fname,
                            raw_v,
                            norm_v,
                            note_id,
                            fs,
                            fe,
                            "extracted",
                            "rules",
                            None,
                            created_at,
                        )
                    )

                if not is_confirmed:
                    continue

                apply_correction = (not is_revoked) and (rng.random() < correction_density)
                corr_note_id = None
                corr_due = due_dt
                corr_start = 0
                corr_end = 0
                if apply_correction:
                    corr_due = due_dt + timedelta(days=rng.randint(1, 7))
                    corr_text = f"Deadline moved to {corr_due.isoformat()}."
                    corr_note_id = uuid.uuid4()
                    corr_start = corr_text.index(corr_due.isoformat())
                    corr_end = corr_start + len(corr_due.isoformat())
                    note_rows.append(
                        (
                            corr_note_id,
                            user_id,
                            corr_text,
                            created_at + timedelta(minutes=10),
                            ref_date,
                            None,
                            None,
                        )
                    )
                    notes_inserted += 1
                    corrections_inserted += 1

                comm_id = uuid.uuid4()
                comm_status = "unsupported" if is_revoked else "confirmed"
                support_status = "revoked_origin" if is_revoked else "supported"
                version = 2 if (is_revoked or apply_correction) else 1
                comm_rows.append(
                    (
                        comm_id,
                        user_id,
                        cand_id,
                        note_id,
                        0,
                        span_end,
                        comm_status,
                        version,
                        None if is_revoked else "I",
                        None if is_revoked else name,
                        None if is_revoked else item,
                        None if is_revoked else corr_due,
                        "unsupported" if is_revoked else "known",
                        support_status,
                        created_at,
                        created_at + timedelta(minutes=10 if apply_correction else 0),
                    )
                )
                commitments_inserted += 1

                for fname, raw_v, norm_v, fs, fe in field_specs:
                    if is_revoked:
                        old_id = uuid.uuid4()
                        new_id = uuid.uuid4()
                        cmf_rows.append(
                            (
                                old_id,
                                user_id,
                                comm_id,
                                fname,
                                1,
                                raw_v,
                                norm_v,
                                note_id,
                                fs,
                                fe,
                                "confirmation",
                                "supported",
                                False,
                                new_id,
                                created_at,
                            )
                        )
                        cmf_rows.append(
                            (
                                new_id,
                                user_id,
                                comm_id,
                                fname,
                                2,
                                None,
                                None,
                                None,
                                None,
                                None,
                                "revocation",
                                "unsupported",
                                True,
                                None,
                                created_at + timedelta(minutes=30),
                            )
                        )
                    elif apply_correction and fname == "due_date" and corr_note_id is not None:
                        old_id = uuid.uuid4()
                        new_id = uuid.uuid4()
                        cmf_rows.append(
                            (
                                old_id,
                                user_id,
                                comm_id,
                                fname,
                                1,
                                raw_v,
                                norm_v,
                                note_id,
                                fs,
                                fe,
                                "confirmation",
                                "supported",
                                False,
                                new_id,
                                created_at,
                            )
                        )
                        cmf_rows.append(
                            (
                                new_id,
                                user_id,
                                comm_id,
                                fname,
                                2,
                                corr_due.isoformat(),
                                corr_due.isoformat(),
                                corr_note_id,
                                corr_start,
                                corr_end,
                                "correction",
                                "supported",
                                True,
                                None,
                                created_at + timedelta(minutes=10),
                            )
                        )
                    else:
                        cmf_rows.append(
                            (
                                uuid.uuid4(),
                                user_id,
                                comm_id,
                                fname,
                                1,
                                raw_v,
                                norm_v,
                                note_id,
                                fs,
                                fe,
                                "confirmation",
                                "supported",
                                True,
                                None,
                                created_at,
                            )
                        )

                task_rows.append(
                    (
                        uuid.uuid4(),
                        user_id,
                        comm_id,
                        f"{item} (for {name})",
                        "open",
                        None if is_revoked else corr_due,
                        created_at,
                        created_at,
                    )
                )
                tasks_inserted += 1

            with conn.cursor() as cur:
                with cur.copy(
                    "COPY notes (id, user_id, content, created_at, reference_date, "
                    "revoked_at, revocation_reason) FROM STDIN"
                ) as cp:
                    for row in note_rows:
                        cp.write_row(row)
                if cand_rows:
                    with cur.copy(
                        "COPY candidates (id, user_id, source_note_id, extraction_method, status, "
                        "routing_reasons, conflict_details, span_start, span_end, fingerprint, "
                        "created_at, confirmed_at) FROM STDIN"
                    ) as cp:
                        for row in cand_rows:
                            cp.write_row(row)
                    with cur.copy(
                        "COPY candidate_fields (id, user_id, candidate_id, field_name, "
                        "raw_value, normalized_value, source_note_id, span_start, span_end, "
                        "value_status, extraction_method, validation_error, created_at) FROM STDIN"
                    ) as cp:
                        for row in cf_rows:
                            cp.write_row(row)
                if comm_rows:
                    with cur.copy(
                        "COPY commitments (id, user_id, candidate_id, origin_note_id, "
                        "origin_span_start, origin_span_end, status, version, promisor_value, "
                        "recipient_value, item_value, due_date_value, due_date_status, "
                        "support_status, created_at, updated_at) FROM STDIN"
                    ) as cp:
                        for row in comm_rows:
                            cp.write_row(row)
                    pending_links = [(r[0], r[13]) for r in cmf_rows if r[13] is not None]
                    with cur.copy(
                        "COPY commitment_fields (id, user_id, commitment_id, field_name, "
                        "revision_number, raw_value, normalized_value, source_note_id, span_start, "
                        "span_end, change_source, value_status, is_current, superseded_by_id, "
                        "created_at) FROM STDIN"
                    ) as cp:
                        for row in cmf_rows:
                            cp.write_row((*row[:13], None, row[14]))
                    if pending_links:
                        cur.executemany(
                            "UPDATE commitment_fields SET superseded_by_id = %s WHERE id = %s",
                            [(new_id, old_id) for old_id, new_id in pending_links],
                        )
                    with cur.copy(
                        "COPY tasks (id, user_id, commitment_id, title, status, due_date, "
                        "created_at, updated_at) FROM STDIN"
                    ) as cp:
                        for row in task_rows:
                            cp.write_row(row)
                with cur.copy(
                    "COPY change_events (id, user_id, position, event_type, entity_type, "
                    "entity_id, entity_version, payload, created_at) FROM STDIN"
                ) as cp:
                    for row in event_rows:
                        cp.write_row(row)
            conn.commit()

        with conn.cursor() as cur:
            for user_id, last_pos in user_positions.items():
                cur.execute(
                    "INSERT INTO user_change_cursors (user_id, last_position, updated_at) "
                    "VALUES (%s, %s, %s) "
                    "ON CONFLICT (user_id) DO UPDATE "
                    "SET last_position = GREATEST("
                    "user_change_cursors.last_position, EXCLUDED.last_position), "
                    "updated_at = EXCLUDED.updated_at",
                    (user_id, last_pos, base_time),
                )
        conn.commit()

    elapsed_s = time.perf_counter() - started
    return {
        "notes_inserted": notes_inserted,
        "candidates_inserted": candidates_inserted,
        "commitments_inserted": commitments_inserted,
        "corrections_inserted": corrections_inserted,
        "revocations_inserted": revocations_inserted,
        "tasks_inserted": tasks_inserted,
        "users_touched": len(user_positions),
        "generation_seconds": round(elapsed_s, 3),
        "seed": seed,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic Memory Engine data")
    parser.add_argument(
        "--database-url",
        default=os.environ.get(
            "DATABASE_URL",
            "postgresql+psycopg://memory_engine:memory_engine@127.0.0.1:5432/memory_engine",
        ),
    )
    parser.add_argument("--notes", type=int, default=1000)
    parser.add_argument("--users", type=int, default=50)
    parser.add_argument("--hot-user-ratio", "--heavy-user-ratio", type=float, default=0.25)
    parser.add_argument("--candidate-density", type=float, default=0.75)
    parser.add_argument("--confirmed-density", type=float, default=0.65)
    parser.add_argument("--correction-density", type=float, default=0.15)
    parser.add_argument("--revocation-density", type=float, default=0.05)
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    summary = generate_synthetic_data(
        database_url=args.database_url,
        note_count=args.notes,
        user_count=args.users,
        hot_user_ratio=args.hot_user_ratio,
        candidate_density=args.candidate_density,
        confirmed_density=args.confirmed_density,
        correction_density=args.correction_density,
        revocation_density=args.revocation_density,
        seed=args.seed,
        batch_size=args.batch_size,
    )
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
