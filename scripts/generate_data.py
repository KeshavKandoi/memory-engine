import argparse
import hashlib
import os
import random
import uuid
from datetime import UTC, date, datetime, timedelta

import psycopg

NAMES = ["Priya", "Ram", "Elena", "Kenji", "Sora", "Nadia", "Vikram", "Lina"]
ITEMS = [
    "the roadmap",
    "the budget",
    "the report",
    "the proposal",
    "the API spec",
    "the design deck",
]


def _pick_user(idx: int, total_users: int, heavy_user_ratio: float, rng: random.Random) -> str:
    if rng.random() < heavy_user_ratio:
        return "user-heavy-0001"
    return f"user-{((idx % max(1, total_users - 1)) + 2):05d}"


def generate_synthetic_data(
    *,
    database_url: str,
    note_count: int,
    user_count: int,
    heavy_user_ratio: float,
    seed: int,
    batch_size: int = 1000,
) -> dict[str, int]:
    dsn = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    rng = random.Random(seed)
    base_time = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    ref_date = date(2026, 12, 20)

    notes_inserted = 0
    commitments_inserted = 0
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
                user_id = _pick_user(idx, user_count, heavy_user_ratio, rng)
                name = rng.choice(NAMES)
                item = rng.choice(ITEMS)
                due_offset = rng.randint(0, 14)
                due_dt = ref_date + timedelta(days=due_offset)
                content = f"I promised {name} {item} by {due_dt.isoformat()}."
                created_at = base_time + timedelta(seconds=idx)
                note_id = uuid.uuid4()
                note_rows.append((note_id, user_id, content, created_at, ref_date, None, None))
                notes_inserted += 1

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
                        f'{{"note_id":"{note_id}","seed":{seed}}}',
                        created_at,
                    )
                )

                if idx % 2 == 0:
                    cand_id = uuid.uuid4()
                    fp = hashlib.sha256(f"{seed}:{idx}:{note_id}".encode()).hexdigest()
                    span_end = len(content)
                    cand_rows.append(
                        (
                            cand_id,
                            user_id,
                            note_id,
                            "rules",
                            "confirmed",
                            "[]",
                            "[]",
                            0,
                            span_end,
                            fp,
                            created_at,
                            created_at,
                        )
                    )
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

                    comm_id = uuid.uuid4()
                    comm_rows.append(
                        (
                            comm_id,
                            user_id,
                            cand_id,
                            note_id,
                            0,
                            span_end,
                            "confirmed",
                            1,
                            "I",
                            name,
                            item,
                            due_dt,
                            "known",
                            "supported",
                            created_at,
                            created_at,
                        )
                    )
                    commitments_inserted += 1

                    for fname, raw_v, norm_v, fs, fe in field_specs:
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
                            due_dt,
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
                    with cur.copy(
                        "COPY commitments (id, user_id, candidate_id, origin_note_id, "
                        "origin_span_start, origin_span_end, status, version, promisor_value, "
                        "recipient_value, item_value, due_date_value, due_date_status, "
                        "support_status, created_at, updated_at) FROM STDIN"
                    ) as cp:
                        for row in comm_rows:
                            cp.write_row(row)
                    with cur.copy(
                        "COPY commitment_fields (id, user_id, commitment_id, field_name, "
                        "revision_number, raw_value, normalized_value, source_note_id, span_start, "
                        "span_end, change_source, value_status, is_current, superseded_by_id, "
                        "created_at) FROM STDIN"
                    ) as cp:
                        for row in cmf_rows:
                            cp.write_row(row)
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

    return {
        "notes_inserted": notes_inserted,
        "commitments_inserted": commitments_inserted,
        "tasks_inserted": tasks_inserted,
        "users_touched": len(user_positions),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic commitment data")
    parser.add_argument(
        "--database-url",
        default=os.environ.get(
            "DATABASE_URL",
            "postgresql+psycopg://nile:nile@127.0.0.1:55432/nile_memory",
        ),
    )
    parser.add_argument("--notes", type=int, default=1000)
    parser.add_argument("--users", type=int, default=50)
    parser.add_argument("--heavy-user-ratio", type=float, default=0.25)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    summary = generate_synthetic_data(
        database_url=args.database_url,
        note_count=args.notes,
        user_count=args.users,
        heavy_user_ratio=args.heavy_user_ratio,
        seed=args.seed,
    )
    print(summary)


if __name__ == "__main__":
    main()
