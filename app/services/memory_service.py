import uuid
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.exceptions import (
    ConflictError,
    NotFoundError,
    PreconditionFailedError,
    PreconditionRequiredError,
    ValidationDomainError,
)
from app.extraction.evidence import validate_field_evidence, validate_span_bounds
from app.extraction.reconciler import candidate_fingerprint
from app.extraction.router import AdaptiveExtractionRouter
from app.extraction.types import FIELD_NAMES, CandidateProposal, ExtractionMode
from app.models.entities import (
    Candidate,
    CandidateField,
    Commitment,
    CommitmentField,
    IdempotencyKey,
    Note,
    Task,
)
from app.repositories import memory as repo
from app.schemas.api import (
    BriefClaimResponse,
    BriefItemResponse,
    BriefResponse,
    CandidateFieldResponse,
    CandidateResponse,
    ChangeEventResponse,
    ChangeFeedResponse,
    CommitmentFieldRevisionResponse,
    CommitmentResponse,
    ConfirmCandidateRequest,
    ConfirmCandidateResponse,
    CreateCorrectionRequest,
    ExtractNoteResponse,
    NoteResponse,
    PatchCommitmentRequest,
    RevokeNoteResponse,
    TaskResponse,
)
from app.services.cursor import decode_cursor, encode_cursor
from app.services.fingerprint import canonical_request_fingerprint


def _serialize_note(note: Note) -> NoteResponse:
    return NoteResponse(
        id=note.id,
        content=note.content,
        created_at=note.created_at,
        reference_date=note.reference_date,
        revoked_at=note.revoked_at,
        revocation_reason=note.revocation_reason,
    )


def _serialize_candidate(
    candidate: Candidate,
    fields: list[CandidateField],
) -> CandidateResponse:
    field_map = {
        row.field_name: CandidateFieldResponse(
            field_name=row.field_name,
            raw_value=row.raw_value,
            normalized_value=row.normalized_value,
            source_note_id=row.source_note_id,
            span_start=row.span_start,
            span_end=row.span_end,
            value_status=row.value_status,
            extraction_method=row.extraction_method,
            validation_error=row.validation_error,
        )
        for row in fields
    }
    return CandidateResponse(
        id=candidate.id,
        source_note_id=candidate.source_note_id,
        extraction_method=candidate.extraction_method,
        status=candidate.status,
        routing_reasons=list(candidate.routing_reasons or []),
        conflict_details=list(candidate.conflict_details or []),
        span_start=candidate.span_start,
        span_end=candidate.span_end,
        created_at=candidate.created_at,
        confirmed_at=candidate.confirmed_at,
        fields=field_map,
    )


def _serialize_task(task: Task) -> TaskResponse:
    return TaskResponse(
        id=task.id,
        commitment_id=task.commitment_id,
        title=task.title,
        title_source=task.title_source,
        status=task.status,
        due_date=task.due_date,
        created_at=task.created_at,
        updated_at=task.updated_at,
    )


def _serialize_field_revision(row: CommitmentField) -> CommitmentFieldRevisionResponse:
    return CommitmentFieldRevisionResponse(
        id=row.id,
        field_name=row.field_name,
        revision_number=row.revision_number,
        raw_value=row.raw_value,
        normalized_value=row.normalized_value,
        source_note_id=row.source_note_id,
        span_start=row.span_start,
        span_end=row.span_end,
        change_source=row.change_source,
        value_status=row.value_status,
        is_current=row.is_current,
        superseded_by_id=row.superseded_by_id,
        created_at=row.created_at,
    )


def _serialize_commitment(
    commitment: Commitment,
    current_fields: dict[str, CommitmentField],
    task: Task | None = None,
    revisions: list[CommitmentField] | None = None,
) -> CommitmentResponse:
    return CommitmentResponse(
        id=commitment.id,
        candidate_id=commitment.candidate_id,
        origin_note_id=commitment.origin_note_id,
        origin_span_start=commitment.origin_span_start,
        origin_span_end=commitment.origin_span_end,
        status=commitment.status,
        support_status=commitment.support_status,
        version=commitment.version,
        promisor=commitment.promisor_value,
        recipient=commitment.recipient_value,
        item=commitment.item_value,
        due_date=commitment.due_date_value,
        due_date_status=commitment.due_date_status,
        created_at=commitment.created_at,
        updated_at=commitment.updated_at,
        current_fields={
            name: _serialize_field_revision(row) for name, row in current_fields.items()
        },
        task=_serialize_task(task) if task is not None else None,
        revisions=[_serialize_field_revision(r) for r in revisions]
        if revisions is not None
        else None,
    )


_UNSUPPORTED_TASK_TITLE = "Follow up on unsupported commitment"


def _build_task_title(promisor: str | None, recipient: str | None, item: str | None) -> str:
    base = item or "Follow up on commitment"
    if recipient:
        return f"{base} (for {recipient})"
    if promisor and promisor != "I":
        return f"{promisor}: {base}"
    return base


def _sync_generated_task_title(task: Task, commitment: Commitment) -> bool:
    if task.title_source != "generated":
        return False
    expected = (
        _UNSUPPORTED_TASK_TITLE
        if commitment.support_status != "supported"
        else _build_task_title(
            commitment.promisor_value,
            commitment.recipient_value,
            commitment.item_value,
        )
    )
    if task.title != expected:
        task.title = expected
        return True
    return False


class MemoryService:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        router: AdaptiveExtractionRouter,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._router = router

    def create_note(self, *, user_id: str, content: str) -> NoteResponse:
        if len(content) > self._settings.max_note_length:
            raise ValidationDomainError(
                code="note_too_large",
                message=(
                    f"Note content exceeds maximum length of "
                    f"{self._settings.max_note_length} characters"
                ),
            )
        if not content:
            raise ValidationDomainError(code="empty_note", message="Note content must not be empty")
        now = repo.utc_now()
        ref_date = now.astimezone(self._settings.timezone).date()
        note = Note(
            id=uuid.uuid4(),
            user_id=user_id,
            content=content,
            created_at=now,
            reference_date=ref_date,
        )
        with self._session_factory() as session, session.begin():
            session.add(note)
            session.flush()
            repo.append_change_event(
                session,
                user_id=user_id,
                event_type="note_created",
                entity_type="note",
                entity_id=note.id,
                entity_version=1,
                payload={
                    "note_id": str(note.id),
                    "reference_date": ref_date.isoformat(),
                },
                now=now,
            )
        return _serialize_note(note)

    def get_note(self, *, user_id: str, note_id: UUID) -> NoteResponse:
        with self._session_factory() as session:
            note = repo.get_note_by_id(session, user_id, note_id)
            if note is None:
                raise NotFoundError(code="note_not_found", message="Note not found")
            return _serialize_note(note)

    def list_note_candidates(self, *, user_id: str, note_id: UUID) -> list[CandidateResponse]:
        with self._session_factory() as session, session.begin():
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            note = repo.get_note_by_id(session, user_id, note_id)
            if note is None:
                raise NotFoundError(code="note_not_found", message="Note not found")
            candidates = repo.list_candidates_for_note(session, user_id, note_id)
            fields_map = repo.get_candidate_fields(session, user_id, [c.id for c in candidates])
            return [_serialize_candidate(c, fields_map.get(c.id, [])) for c in candidates]

    def get_candidate(self, *, user_id: str, candidate_id: UUID) -> CandidateResponse:
        with self._session_factory() as session:
            candidate = repo.get_candidate_by_id(session, user_id, candidate_id)
            if candidate is None:
                raise NotFoundError(code="candidate_not_found", message="Candidate not found")
            fields_map = repo.get_candidate_fields(session, user_id, [candidate.id])
            return _serialize_candidate(candidate, fields_map.get(candidate.id, []))

    def extract_note(
        self,
        *,
        user_id: str,
        note_id: UUID,
        mode: ExtractionMode | None = None,
    ) -> ExtractNoteResponse:
        chosen_mode: ExtractionMode = mode or self._settings.extraction_mode
        if chosen_mode == "rules":
            now = repo.utc_now()
            with self._session_factory() as session, session.begin():
                locked_note = repo.get_note_by_id(session, user_id, note_id, lock_mode="share")
                if locked_note is None:
                    raise NotFoundError(code="note_not_found", message="Note not found")
                if locked_note.revoked_at is not None:
                    raise ConflictError(
                        code="note_revoked",
                        message="Cannot extract commitments from a revoked note",
                    )
                outcome = self._router.extract(
                    content=locked_note.content,
                    reference_date=locked_note.reference_date,
                    mode=chosen_mode,
                )
                for proposal in outcome.candidates:
                    self._persist_candidate_proposal(
                        session=session,
                        user_id=user_id,
                        note_id=note_id,
                        proposal=proposal,
                        routing_reasons=outcome.routing_reasons,
                        now=now,
                    )
                session.flush()
                persisted = repo.list_candidates_for_note(session, user_id, note_id)
                fields_map = (
                    repo.get_candidate_fields(session, user_id, [c.id for c in persisted])
                    if persisted
                    else {}
                )
                serialized = [_serialize_candidate(c, fields_map.get(c.id, [])) for c in persisted]
        else:
            with self._session_factory() as session:
                note = repo.get_note_by_id(session, user_id, note_id)
                if note is None:
                    raise NotFoundError(code="note_not_found", message="Note not found")
                if note.revoked_at is not None:
                    raise ConflictError(
                        code="note_revoked",
                        message="Cannot extract commitments from a revoked note",
                    )
                note_content = note.content
                ref_date = note.reference_date

            outcome = self._router.extract(
                content=note_content,
                reference_date=ref_date,
                mode=chosen_mode,
            )

            now = repo.utc_now()
            with self._session_factory() as session, session.begin():
                locked_note = repo.get_note_by_id(session, user_id, note_id, lock_mode="share")
                if locked_note is None:
                    raise NotFoundError(code="note_not_found", message="Note not found")
                if locked_note.revoked_at is not None:
                    raise ConflictError(
                        code="note_revoked",
                        message="Note was revoked while extraction was running",
                    )

                for proposal in outcome.candidates:
                    self._persist_candidate_proposal(
                        session=session,
                        user_id=user_id,
                        note_id=note_id,
                        proposal=proposal,
                        routing_reasons=outcome.routing_reasons,
                        now=now,
                    )

                session.flush()
                persisted = repo.list_candidates_for_note(session, user_id, note_id)
                fields_map = (
                    repo.get_candidate_fields(session, user_id, [c.id for c in persisted])
                    if persisted
                    else {}
                )
                serialized = [_serialize_candidate(c, fields_map.get(c.id, [])) for c in persisted]

        return ExtractNoteResponse(
            note_id=note_id,
            mode=outcome.mode,
            model_status=outcome.model_status,
            fallback_triggered=outcome.fallback_triggered,
            routing_reasons=list(outcome.routing_reasons),
            raw_model_error_count=outcome.raw_model_error_count,
            surviving_error_count=outcome.surviving_error_count,
            unsupported_fields_dropped=outcome.unsupported_fields_dropped,
            rule_latency_ms=round(outcome.rule_latency_ms, 3),
            model_latency_ms=round(outcome.model_latency_ms, 3),
            model_invoked=outcome.model_invoked,
            rejected_model_candidates=outcome.rejected_model_candidates,
            accepted_model_candidates=outcome.accepted_model_candidates,
            raw_errors_by_reason=dict(outcome.raw_errors_by_reason),
            candidates=serialized,
        )

    def _persist_candidate_proposal(
        self,
        *,
        session: Session,
        user_id: str,
        note_id: UUID,
        proposal: CandidateProposal,
        routing_reasons: tuple[str, ...],
        now: Any,
    ) -> None:
        fp = candidate_fingerprint(proposal)
        cand_id = uuid.uuid4()
        merged_reasons = list(dict.fromkeys((*proposal.routing_reasons, *routing_reasons)))
        insert_stmt = (
            pg_insert(Candidate)
            .values(
                id=cand_id,
                user_id=user_id,
                source_note_id=note_id,
                extraction_method=proposal.extraction_method,
                status=proposal.status,
                routing_reasons=merged_reasons,
                conflict_details=list(proposal.conflict_details),
                span_start=proposal.span_start,
                span_end=proposal.span_end,
                fingerprint=fp,
                created_at=now,
            )
            .on_conflict_do_nothing(
                index_elements=[Candidate.user_id, Candidate.source_note_id, Candidate.fingerprint]
            )
            .returning(Candidate.id)
        )
        inserted_id = session.execute(insert_stmt).scalar_one_or_none()
        if inserted_id is None:
            return
        for field_name in FIELD_NAMES:
            fp_item = proposal.fields.get(field_name)
            if fp_item is None:
                continue
            has_evidence = fp_item.value_status != "unknown"
            session.add(
                CandidateField(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    candidate_id=inserted_id,
                    field_name=field_name,
                    raw_value=fp_item.raw_value,
                    normalized_value=fp_item.normalized_value,
                    source_note_id=note_id if has_evidence else None,
                    span_start=fp_item.span_start if has_evidence else None,
                    span_end=fp_item.span_end if has_evidence else None,
                    value_status=fp_item.value_status,
                    extraction_method=fp_item.extraction_method,
                    validation_error=fp_item.validation_error,
                    created_at=now,
                )
            )

    def confirm_candidate(
        self,
        *,
        user_id: str,
        candidate_id: UUID,
        idempotency_key: str,
        request: ConfirmCandidateRequest,
    ) -> tuple[int, ConfirmCandidateResponse]:
        if not idempotency_key or len(idempotency_key) > 255:
            raise ValidationDomainError(
                code="invalid_idempotency_key",
                message="Idempotency-Key header must be between 1 and 255 characters",
            )
        req_fp = canonical_request_fingerprint(
            operation="confirm_candidate",
            target_id=candidate_id,
            payload={"task_title": request.task_title},
        )

        with self._session_factory() as session:
            existing_idem = repo.get_idempotency_record(session, user_id, idempotency_key)
            if existing_idem is not None:
                if existing_idem.request_fingerprint != req_fp:
                    raise ConflictError(
                        code="idempotency_key_conflict",
                        message="Idempotency-Key was already used with a different request payload",
                    )
                replayed = ConfirmCandidateResponse.model_validate(existing_idem.response_body)
                replayed.idempotency_replayed = True
                return existing_idem.response_status, replayed

            lookup = repo.get_candidate_by_id(session, user_id, candidate_id)
            if lookup is None:
                raise NotFoundError(code="candidate_not_found", message="Candidate not found")
            source_note_id = lookup.source_note_id

        now = repo.utc_now()
        try:
            with self._session_factory() as session, session.begin():
                note = repo.get_note_by_id(session, user_id, source_note_id, lock_mode="share")
                if note is None:
                    raise NotFoundError(code="note_not_found", message="Source note not found")

                candidate = repo.get_candidate_by_id(
                    session,
                    user_id,
                    candidate_id,
                    for_update=True,
                )
                if candidate is None:
                    raise NotFoundError(
                        code="candidate_not_found",
                        message="Candidate not found",
                    )

                existing_idem = repo.get_idempotency_record(session, user_id, idempotency_key)
                if existing_idem is not None:
                    if existing_idem.request_fingerprint != req_fp:
                        raise ConflictError(
                            code="idempotency_key_conflict",
                            message=(
                                "Idempotency-Key was already used with a different request payload"
                            ),
                        )
                    replayed = ConfirmCandidateResponse.model_validate(existing_idem.response_body)
                    replayed.idempotency_replayed = True
                    return existing_idem.response_status, replayed

                if note.revoked_at is not None:
                    raise ConflictError(
                        code="note_revoked",
                        message="Cannot confirm a candidate whose source note is revoked",
                    )
                if candidate.status == "confirmed":
                    raise ConflictError(
                        code="candidate_already_confirmed",
                        message="Candidate has already been confirmed",
                    )
                if candidate.status == "ambiguous":
                    raise ConflictError(
                        code="candidate_ambiguous",
                        message=(
                            "Ambiguous candidates require manual clarification before confirmation"
                        ),
                    )
                if candidate.status != "pending":
                    raise ConflictError(
                        code="candidate_not_confirmable",
                        message=f"Candidate in status '{candidate.status}' cannot be confirmed",
                    )

                bounds_error = validate_span_bounds(
                    note.content,
                    candidate.span_start,
                    candidate.span_end,
                )
                if bounds_error is not None:
                    raise ConflictError(
                        code="invalid_candidate_evidence",
                        message=f"Candidate evidence is invalid: {bounds_error}",
                    )

                fields_list = repo.get_candidate_fields(session, user_id, [candidate.id]).get(
                    candidate.id, []
                )
                fields_by_name = {f.field_name: f for f in fields_list}

                validated_values: dict[
                    str, tuple[str | None, str | None, UUID | None, int | None, int | None, str]
                ] = {}
                for fname in FIELD_NAMES:
                    cf = fields_by_name.get(fname)
                    if cf is None or cf.value_status == "unknown":
                        validated_values[fname] = (None, None, None, None, None, "unknown")
                        continue
                    if cf.value_status != "extracted":
                        validated_values[fname] = (None, None, None, None, None, "unknown")
                        continue
                    if cf.source_note_id != candidate.source_note_id:
                        raise ConflictError(
                            code="invalid_candidate_evidence",
                            message=f"Evidence note mismatch for field '{fname}'",
                        )
                    if (
                        cf.span_start is None
                        or cf.span_end is None
                        or cf.span_start < candidate.span_start
                        or cf.span_end > candidate.span_end
                    ):
                        raise ConflictError(
                            code="invalid_candidate_evidence",
                            message=f"Evidence span outside candidate clause for field '{fname}'",
                        )
                    clause_prefix = (
                        note.content[candidate.span_start : cf.span_start]
                        if fname == "item"
                        else None
                    )
                    check = validate_field_evidence(
                        field_name=fname,
                        content=note.content,
                        reference_date=note.reference_date,
                        span_start=cf.span_start,
                        span_end=cf.span_end,
                        proposed_value=cf.normalized_value,
                        clause_prefix_text=clause_prefix,
                    )
                    if not check.valid:
                        raise ConflictError(
                            code="invalid_candidate_evidence",
                            message=(
                                f"Evidence validation failed for field '{fname}': {check.error}"
                            ),
                        )
                    validated_values[fname] = (
                        check.raw_value,
                        check.normalized_value,
                        cf.source_note_id,
                        cf.span_start,
                        cf.span_end,
                        "supported",
                    )

                if validated_values["item"][5] != "supported":
                    raise ConflictError(
                        code="missing_required_evidence",
                        message="Candidate lacks valid supporting evidence for commitment item",
                    )

                due_str = validated_values["due_date"][1]
                due_date_val = date.fromisoformat(due_str) if due_str is not None else None
                due_date_status = "known" if due_date_val is not None else "unknown"

                commitment = Commitment(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    candidate_id=candidate.id,
                    origin_note_id=candidate.source_note_id,
                    origin_span_start=candidate.span_start,
                    origin_span_end=candidate.span_end,
                    status="confirmed",
                    version=1,
                    promisor_value=validated_values["promisor"][1],
                    recipient_value=validated_values["recipient"][1],
                    item_value=validated_values["item"][1],
                    due_date_value=due_date_val,
                    due_date_status=due_date_status,
                    support_status="supported",
                    created_at=now,
                    updated_at=now,
                )
                session.add(commitment)
                session.flush()

                created_fields: dict[str, CommitmentField] = {}
                for fname in FIELD_NAMES:
                    raw_v, norm_v, sn_id, s_start, s_end, v_status = validated_values[fname]
                    cf_row = CommitmentField(
                        id=uuid.uuid4(),
                        user_id=user_id,
                        commitment_id=commitment.id,
                        field_name=fname,
                        revision_number=1,
                        raw_value=raw_v,
                        normalized_value=norm_v,
                        source_note_id=sn_id,
                        span_start=s_start,
                        span_end=s_end,
                        change_source="confirmation",
                        value_status=v_status,
                        is_current=True,
                        superseded_by_id=None,
                        created_at=now,
                    )
                    session.add(cf_row)
                    created_fields[fname] = cf_row

                if request.task_title is not None:
                    task_title = request.task_title
                    title_source = "user_label"
                else:
                    task_title = _build_task_title(
                        commitment.promisor_value,
                        commitment.recipient_value,
                        commitment.item_value,
                    )
                    title_source = "generated"
                task = Task(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    commitment_id=commitment.id,
                    title=task_title,
                    title_source=title_source,
                    status="open",
                    due_date=due_date_val,
                    created_at=now,
                    updated_at=now,
                )
                session.add(task)

                candidate.status = "confirmed"
                candidate.confirmed_at = now
                session.flush()

                repo.append_change_event(
                    session,
                    user_id=user_id,
                    event_type="commitment_confirmed",
                    entity_type="commitment",
                    entity_id=commitment.id,
                    entity_version=commitment.version,
                    payload={
                        "commitment_id": str(commitment.id),
                        "candidate_id": str(candidate.id),
                        "task_id": str(task.id),
                        "origin_note_id": str(commitment.origin_note_id),
                    },
                    now=now,
                )

                response_obj = ConfirmCandidateResponse(
                    commitment=_serialize_commitment(commitment, created_fields, task=task),
                    task=_serialize_task(task),
                    idempotency_replayed=False,
                )
                response_json = response_obj.model_dump(mode="json")

                session.add(
                    IdempotencyKey(
                        id=uuid.uuid4(),
                        user_id=user_id,
                        idempotency_key=idempotency_key,
                        operation="confirm_candidate",
                        request_fingerprint=req_fp,
                        response_status=201,
                        response_body=response_json,
                        resource_id=commitment.id,
                        created_at=now,
                    )
                )
                session.flush()
                return 201, response_obj
        except IntegrityError as exc:
            with self._session_factory() as session:
                existing_idem = repo.get_idempotency_record(session, user_id, idempotency_key)
                if existing_idem is not None:
                    if existing_idem.request_fingerprint != req_fp:
                        raise ConflictError(
                            code="idempotency_key_conflict",
                            message=(
                                "Idempotency-Key was already used with a different request payload"
                            ),
                        ) from exc
                    replayed = ConfirmCandidateResponse.model_validate(existing_idem.response_body)
                    replayed.idempotency_replayed = True
                    return existing_idem.response_status, replayed
                existing_cand = repo.get_candidate_by_id(session, user_id, candidate_id)
                if existing_cand is not None and existing_cand.status == "confirmed":
                    raise ConflictError(
                        code="candidate_already_confirmed",
                        message="Candidate has already been confirmed",
                    ) from exc
            raise ConflictError(
                code="confirmation_conflict",
                message="Concurrent confirmation conflict detected",
            ) from exc

    def get_commitment(
        self,
        *,
        user_id: str,
        commitment_id: UUID,
        include_revisions: bool = True,
    ) -> CommitmentResponse:
        with self._session_factory() as session, session.begin():
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            commitment = repo.get_commitment_by_id(session, user_id, commitment_id)
            if commitment is None:
                raise NotFoundError(code="commitment_not_found", message="Commitment not found")
            current_fields = repo.get_current_commitment_fields(
                session, user_id, [commitment.id]
            ).get(commitment.id, {})
            task = repo.get_tasks_for_commitments(session, user_id, [commitment.id]).get(
                commitment.id
            )
            revisions = (
                repo.get_commitment_field_revisions(session, user_id, commitment.id)
                if include_revisions
                else None
            )
            return _serialize_commitment(
                commitment,
                current_fields,
                task=task,
                revisions=revisions,
            )

    def _apply_field_update(
        self,
        *,
        session: Session,
        user_id: str,
        commitment: Commitment,
        current_fields: dict[str, CommitmentField],
        field_name: str,
        raw_value: str,
        normalized_value: str,
        source_note_id: UUID,
        span_start: int,
        span_end: int,
        change_source: str,
        now: Any,
    ) -> CommitmentField:
        max_rev = repo.get_max_field_revision(session, user_id, commitment.id, field_name)
        new_id = uuid.uuid4()
        old_field = current_fields.get(field_name)
        if old_field is not None:
            old_field.is_current = False
            session.flush()

        new_field = CommitmentField(
            id=new_id,
            user_id=user_id,
            commitment_id=commitment.id,
            field_name=field_name,
            revision_number=max_rev + 1,
            raw_value=raw_value,
            normalized_value=normalized_value,
            source_note_id=source_note_id,
            span_start=span_start,
            span_end=span_end,
            change_source=change_source,
            value_status="supported",
            is_current=True,
            superseded_by_id=None,
            created_at=now,
        )
        session.add(new_field)
        session.flush()
        if old_field is not None:
            old_field.superseded_by_id = new_id
        current_fields[field_name] = new_field

        if field_name == "promisor":
            commitment.promisor_value = normalized_value
        elif field_name == "recipient":
            commitment.recipient_value = normalized_value
        elif field_name == "item":
            commitment.item_value = normalized_value
        elif field_name == "due_date":
            commitment.due_date_value = date.fromisoformat(normalized_value)
            commitment.due_date_status = "known"
        return new_field

    def patch_commitment(
        self,
        *,
        user_id: str,
        commitment_id: UUID,
        expected_version: int | None,
        request: PatchCommitmentRequest,
    ) -> CommitmentResponse:
        if expected_version is None:
            raise PreconditionRequiredError()

        note_ids = {u.source_note_id for u in (request.field_updates or [])}
        now = repo.utc_now()
        with self._session_factory() as session, session.begin():
            locked_notes = repo.lock_notes_sorted(session, user_id, note_ids, for_update=False)
            for nid in note_ids:
                if nid not in locked_notes:
                    raise NotFoundError(code="note_not_found", message="Evidence note not found")
                if locked_notes[nid].revoked_at is not None:
                    raise ConflictError(
                        code="note_revoked",
                        message="Cannot use a revoked note as evidence",
                    )

            validated_updates: list[tuple[str, str, str, UUID, int, int]] = []
            for upd in request.field_updates or []:
                note = locked_notes[upd.source_note_id]
                check = validate_field_evidence(
                    field_name=upd.field_name,
                    content=note.content,
                    reference_date=note.reference_date,
                    span_start=upd.span_start,
                    span_end=upd.span_end,
                    proposed_value=upd.value,
                )
                if not check.valid or check.normalized_value is None or check.raw_value is None:
                    raise ValidationDomainError(
                        code="invalid_evidence",
                        message=(
                            f"Evidence validation failed for '{upd.field_name}': {check.error}"
                        ),
                    )
                validated_updates.append(
                    (
                        upd.field_name,
                        check.raw_value,
                        check.normalized_value,
                        upd.source_note_id,
                        upd.span_start,
                        upd.span_end,
                    )
                )

            commitment = repo.get_commitment_by_id(
                session,
                user_id,
                commitment_id,
                for_update=True,
            )
            if commitment is None:
                raise NotFoundError(code="commitment_not_found", message="Commitment not found")
            if commitment.version != expected_version:
                raise PreconditionFailedError(
                    details={
                        "expected_version": expected_version,
                        "current_version": commitment.version,
                    }
                )
            if commitment.support_status == "revoked_origin" and request.field_updates:
                raise ConflictError(
                    code="commitment_unsupported",
                    message=(
                        "Cannot update factual fields of a commitment whose origin note was revoked"
                    ),
                )

            restores_item = commitment.support_status == "missing_required_evidence" and any(
                fname == "item" for fname, *_ in validated_updates
            )
            new_status = request.status or commitment.status
            if (
                commitment.support_status != "supported"
                and new_status == "confirmed"
                and not restores_item
            ):
                raise ConflictError(
                    code="commitment_unsupported",
                    message="Cannot mark an unsupported commitment as confirmed",
                )

            new_version = expected_version + 1
            cas_result = session.execute(
                update(Commitment)
                .where(
                    Commitment.user_id == user_id,
                    Commitment.id == commitment_id,
                    Commitment.version == expected_version,
                )
                .values(
                    status=new_status,
                    version=new_version,
                    updated_at=now,
                )
            )
            if cas_result.rowcount != 1:
                raise PreconditionFailedError(details={"expected_version": expected_version})

            current_fields = repo.get_current_commitment_fields(
                session, user_id, [commitment.id]
            ).get(commitment.id, {})
            changed_field_names: list[str] = []
            for fname, raw_v, norm_v, sn_id, s_start, s_end in validated_updates:
                self._apply_field_update(
                    session=session,
                    user_id=user_id,
                    commitment=commitment,
                    current_fields=current_fields,
                    field_name=fname,
                    raw_value=raw_v,
                    normalized_value=norm_v,
                    source_note_id=sn_id,
                    span_start=s_start,
                    span_end=s_end,
                    change_source="manual_edit",
                    now=now,
                )
                changed_field_names.append(fname)

            item_field = current_fields.get("item")
            if restores_item and item_field is not None and item_field.value_status == "supported":
                commitment.support_status = "supported"
                if request.status is None and commitment.status == "unsupported":
                    commitment.status = "confirmed"

            task = repo.get_tasks_for_commitments(session, user_id, [commitment.id]).get(
                commitment.id
            )
            if task is not None:
                task_changed = False
                if request.task_status is not None:
                    task.status = request.task_status
                    task_changed = True
                expected_due_date = (
                    commitment.due_date_value if commitment.support_status == "supported" else None
                )
                if task.due_date != expected_due_date:
                    task.due_date = expected_due_date
                    task_changed = True
                if (
                    restores_item
                    or "promisor" in changed_field_names
                    or "recipient" in changed_field_names
                    or "item" in changed_field_names
                ) and _sync_generated_task_title(task, commitment):
                    task_changed = True
                if task_changed:
                    task.updated_at = now

            session.flush()
            repo.append_change_event(
                session,
                user_id=user_id,
                event_type="commitment_updated",
                entity_type="commitment",
                entity_id=commitment.id,
                entity_version=commitment.version,
                payload={
                    "commitment_id": str(commitment.id),
                    "version": commitment.version,
                    "status": commitment.status,
                    "updated_fields": changed_field_names,
                    "task_status": task.status if task is not None else None,
                },
                now=now,
            )
            revisions = repo.get_commitment_field_revisions(session, user_id, commitment.id)
            return _serialize_commitment(
                commitment,
                current_fields,
                task=task,
                revisions=revisions,
            )

    def correct_commitment(
        self,
        *,
        user_id: str,
        commitment_id: UUID,
        header_version: int | None,
        request: CreateCorrectionRequest,
    ) -> CommitmentResponse:
        if header_version is not None and request.expected_version is not None:
            if header_version != request.expected_version:
                raise ValidationDomainError(
                    code="version_mismatch",
                    message="If-Match header and body expected_version must match",
                )
            expected_version = header_version
        else:
            expected_version = (
                header_version if header_version is not None else request.expected_version
            )

        if expected_version is None:
            raise PreconditionRequiredError()

        now = repo.utc_now()
        with self._session_factory() as session, session.begin():
            note = repo.get_note_by_id(
                session,
                user_id,
                request.source_note_id,
                lock_mode="share",
            )
            if note is None:
                raise NotFoundError(code="note_not_found", message="Correction note not found")
            if note.revoked_at is not None:
                raise ConflictError(
                    code="note_revoked",
                    message="Cannot apply a correction from a revoked source note",
                )

            validated_updates: list[tuple[str, str, str, int, int]] = []
            for item in request.corrected_fields:
                check = validate_field_evidence(
                    field_name=item.field_name,
                    content=note.content,
                    reference_date=note.reference_date,
                    span_start=item.span_start,
                    span_end=item.span_end,
                    proposed_value=item.value,
                )
                if not check.valid or check.normalized_value is None or check.raw_value is None:
                    raise ValidationDomainError(
                        code="invalid_correction_evidence",
                        message=(
                            f"Evidence validation failed for '{item.field_name}': {check.error}"
                        ),
                    )
                validated_updates.append(
                    (
                        item.field_name,
                        check.raw_value,
                        check.normalized_value,
                        item.span_start,
                        item.span_end,
                    )
                )

            commitment = repo.get_commitment_by_id(
                session,
                user_id,
                commitment_id,
                for_update=True,
            )
            if commitment is None:
                raise NotFoundError(code="commitment_not_found", message="Commitment not found")
            if commitment.version != expected_version:
                raise PreconditionFailedError(
                    details={
                        "expected_version": expected_version,
                        "current_version": commitment.version,
                    }
                )
            if commitment.support_status == "revoked_origin":
                raise ConflictError(
                    code="origin_note_revoked",
                    message=(
                        "Cannot apply a field correction to a commitment whose "
                        "origin note is revoked"
                    ),
                )

            cas_result = session.execute(
                update(Commitment)
                .where(
                    Commitment.user_id == user_id,
                    Commitment.id == commitment_id,
                    Commitment.version == expected_version,
                )
                .values(
                    version=expected_version + 1,
                    updated_at=now,
                )
            )
            if cas_result.rowcount != 1:
                raise PreconditionFailedError(details={"expected_version": expected_version})

            current_fields = repo.get_current_commitment_fields(
                session, user_id, [commitment.id]
            ).get(commitment.id, {})
            corrected_field_names: list[str] = []
            for fname, raw_v, norm_v, s_start, s_end in validated_updates:
                self._apply_field_update(
                    session=session,
                    user_id=user_id,
                    commitment=commitment,
                    current_fields=current_fields,
                    field_name=fname,
                    raw_value=raw_v,
                    normalized_value=norm_v,
                    source_note_id=note.id,
                    span_start=s_start,
                    span_end=s_end,
                    change_source="correction",
                    now=now,
                )
                corrected_field_names.append(fname)

            item_field = current_fields.get("item")
            if (
                commitment.support_status == "missing_required_evidence"
                and item_field is not None
                and item_field.value_status == "supported"
            ):
                commitment.support_status = "supported"
                if commitment.status == "unsupported":
                    commitment.status = "confirmed"

            task = repo.get_tasks_for_commitments(session, user_id, [commitment.id]).get(
                commitment.id
            )
            if task is not None:
                task_changed = False
                expected_due_date = (
                    commitment.due_date_value if commitment.support_status == "supported" else None
                )
                if task.due_date != expected_due_date:
                    task.due_date = expected_due_date
                    task_changed = True
                if (
                    "promisor" in corrected_field_names
                    or "recipient" in corrected_field_names
                    or "item" in corrected_field_names
                ) and _sync_generated_task_title(task, commitment):
                    task_changed = True
                if task_changed:
                    task.updated_at = now

            session.flush()
            repo.append_change_event(
                session,
                user_id=user_id,
                event_type="commitment_corrected",
                entity_type="commitment",
                entity_id=commitment.id,
                entity_version=commitment.version,
                payload={
                    "commitment_id": str(commitment.id),
                    "version": commitment.version,
                    "source_note_id": str(note.id),
                    "corrected_fields": corrected_field_names,
                },
                now=now,
            )
            revisions = repo.get_commitment_field_revisions(session, user_id, commitment.id)
            return _serialize_commitment(
                commitment,
                current_fields,
                task=task,
                revisions=revisions,
            )

    def revoke_note(
        self,
        *,
        user_id: str,
        note_id: UUID,
        reason: str,
    ) -> RevokeNoteResponse:
        now = repo.utc_now()
        with self._session_factory() as session, session.begin():
            note = repo.get_note_by_id(session, user_id, note_id, lock_mode="update")
            if note is None:
                raise NotFoundError(code="note_not_found", message="Note not found")
            if note.revoked_at is not None:
                return RevokeNoteResponse(
                    note_id=note.id,
                    revoked_at=note.revoked_at,
                    revocation_reason=note.revocation_reason or "source_revoked",
                    affected_commitment_ids=[],
                    invalidated_candidate_ids=[],
                )

            note.revoked_at = now
            note.revocation_reason = reason

            pending_candidates = repo.get_pending_candidates_for_note(session, user_id, note.id)
            invalidated_candidate_ids: list[UUID] = []
            for cand in pending_candidates:
                cand.status = "invalidated"
                invalidated_candidate_ids.append(cand.id)

            affected_commitments = repo.get_affected_commitments_for_note(session, user_id, note.id)
            affected_comm_ids = [c.id for c in affected_commitments]
            current_fields_map = repo.get_current_commitment_fields(
                session,
                user_id,
                affected_comm_ids,
            )
            max_revs = repo.get_max_field_revisions_batch(session, user_id, affected_comm_ids)
            tasks_map = repo.get_tasks_for_commitments(session, user_id, affected_comm_ids)
            affected_ids: list[UUID] = []
            commitment_event_payloads: list[tuple[UUID, int, dict[str, Any]]] = []
            pending_revocations: list[tuple[Commitment, str, CommitmentField, CommitmentField]] = []
            revoked_fields_by_comm: dict[UUID, list[str]] = {}

            for commitment in affected_commitments:
                fields_for_comm = current_fields_map.get(commitment.id, {})
                revoked_fields: list[str] = []
                for fname, frow in list(fields_for_comm.items()):
                    if frow.source_note_id != note.id:
                        continue
                    next_rev = max_revs.get((commitment.id, fname), 0) + 1
                    max_revs[(commitment.id, fname)] = next_rev
                    frow.is_current = False
                    rev_row = CommitmentField(
                        id=uuid.uuid4(),
                        user_id=user_id,
                        commitment_id=commitment.id,
                        field_name=fname,
                        revision_number=next_rev,
                        raw_value=None,
                        normalized_value=None,
                        source_note_id=None,
                        span_start=None,
                        span_end=None,
                        change_source="revocation",
                        value_status="unsupported",
                        is_current=True,
                        superseded_by_id=None,
                        created_at=now,
                    )
                    fields_for_comm[fname] = rev_row
                    revoked_fields.append(fname)
                    pending_revocations.append((commitment, fname, frow, rev_row))
                revoked_fields_by_comm[commitment.id] = revoked_fields

            if pending_revocations:
                session.flush()
                for _commitment, _fname, _old_row, rev_row in pending_revocations:
                    session.add(rev_row)
                session.flush()
                for commitment, fname, old_row, rev_row in pending_revocations:
                    old_row.superseded_by_id = rev_row.id
                    if fname == "promisor":
                        commitment.promisor_value = None
                    elif fname == "recipient":
                        commitment.recipient_value = None
                    elif fname == "item":
                        commitment.item_value = None
                    elif fname == "due_date":
                        commitment.due_date_value = None
                        commitment.due_date_status = "unsupported"
                        task = tasks_map.get(commitment.id)
                        if task is not None:
                            task.due_date = None
                            task.updated_at = now

            for commitment in affected_commitments:
                fields_for_comm = current_fields_map.get(commitment.id, {})
                origin_revoked = commitment.origin_note_id == note.id
                if origin_revoked:
                    commitment.support_status = "revoked_origin"
                    commitment.status = "unsupported"
                else:
                    item_field = fields_for_comm.get("item")
                    if item_field is None or item_field.value_status != "supported":
                        commitment.support_status = "missing_required_evidence"
                        commitment.status = "unsupported"

                task = tasks_map.get(commitment.id)
                if task is not None:
                    task_changed = False
                    if commitment.support_status != "supported" and task.due_date is not None:
                        task.due_date = None
                        task_changed = True
                    if _sync_generated_task_title(task, commitment):
                        task_changed = True
                    if task_changed:
                        task.updated_at = now

                commitment.version += 1
                commitment.updated_at = now
                affected_ids.append(commitment.id)
                commitment_event_payloads.append(
                    (
                        commitment.id,
                        commitment.version,
                        {
                            "commitment_id": str(commitment.id),
                            "revoked_note_id": str(note.id),
                            "origin_revoked": origin_revoked,
                            "support_status": commitment.support_status,
                            "revoked_fields": revoked_fields_by_comm[commitment.id],
                            "version": commitment.version,
                        },
                    )
                )

            session.flush()
            repo.append_change_event(
                session,
                user_id=user_id,
                event_type="note_revoked",
                entity_type="note",
                entity_id=note.id,
                entity_version=None,
                payload={
                    "note_id": str(note.id),
                    "reason": reason,
                    "affected_commitment_ids": [str(cid) for cid in affected_ids],
                    "invalidated_candidate_ids": [str(cid) for cid in invalidated_candidate_ids],
                },
                now=now,
            )
            for comm_id, comm_ver, payload in commitment_event_payloads:
                repo.append_change_event(
                    session,
                    user_id=user_id,
                    event_type="commitment_revoked",
                    entity_type="commitment",
                    entity_id=comm_id,
                    entity_version=comm_ver,
                    payload=payload,
                    now=now,
                )

        return RevokeNoteResponse(
            note_id=note_id,
            revoked_at=now,
            revocation_reason=reason,
            affected_commitment_ids=affected_ids,
            invalidated_candidate_ids=invalidated_candidate_ids,
        )

    def get_brief(
        self,
        *,
        user_id: str,
        brief_date: date | None = None,
        include_overdue: bool | None = None,
    ) -> BriefResponse:
        target_date = brief_date or repo.utc_now().astimezone(self._settings.timezone).date()
        use_overdue = (
            self._settings.include_overdue_in_brief if include_overdue is None else include_overdue
        )
        with self._session_factory() as session, session.begin():
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            commitments = repo.list_brief_commitments(
                session,
                user_id=user_id,
                brief_date=target_date,
                include_overdue=use_overdue,
            )
            comm_ids = [c.id for c in commitments]
            fields_map = repo.get_current_commitment_fields(session, user_id, comm_ids)
            tasks_map = repo.get_tasks_for_commitments(session, user_id, comm_ids)

            items: list[BriefItemResponse] = []
            for commitment in commitments:
                fields = fields_map.get(commitment.id, {})
                item_field = fields.get("item")
                if (
                    item_field is None
                    or item_field.value_status != "supported"
                    or item_field.source_note_id is None
                    or item_field.span_start is None
                    or item_field.span_end is None
                    or item_field.span_start < 0
                    or item_field.span_end <= item_field.span_start
                ):
                    continue

                def _claim(
                    fname: str,
                    field_map: dict[str, CommitmentField] = fields,
                ) -> BriefClaimResponse:
                    frow = field_map.get(fname)
                    if frow is None:
                        return BriefClaimResponse(
                            value=None,
                            status="unknown",
                            source_note_id=None,
                            span_start=None,
                            span_end=None,
                            change_source=None,
                        )
                    return BriefClaimResponse(
                        value=frow.normalized_value if frow.value_status == "supported" else None,
                        status=frow.value_status,
                        source_note_id=frow.source_note_id,
                        span_start=frow.span_start,
                        span_end=frow.span_end,
                        change_source=frow.change_source,
                    )

                task = tasks_map.get(commitment.id)
                is_overdue = (
                    commitment.due_date_value is not None
                    and commitment.due_date_value < target_date
                )
                items.append(
                    BriefItemResponse(
                        commitment_id=commitment.id,
                        version=commitment.version,
                        status="confirmed",
                        origin_note_id=commitment.origin_note_id,
                        origin_span_start=commitment.origin_span_start,
                        origin_span_end=commitment.origin_span_end,
                        promisor=_claim("promisor"),
                        recipient=_claim("recipient"),
                        item=_claim("item"),
                        due_date=_claim("due_date"),
                        is_overdue=is_overdue,
                        task_id=task.id if task is not None else None,
                        task_status=task.status if task is not None else None,
                    )
                )

        return BriefResponse(
            brief_date=target_date,
            timezone=self._settings.app_timezone,
            include_overdue=use_overdue,
            items=items,
        )

    def get_changes(
        self,
        *,
        user_id: str,
        after: str | None = None,
        limit: int | None = None,
    ) -> ChangeFeedResponse:
        page_limit = limit or self._settings.change_feed_default_limit
        if page_limit < 1 or page_limit > self._settings.change_feed_max_limit:
            raise ValidationDomainError(
                code="invalid_limit",
                message=f"limit must be between 1 and {self._settings.change_feed_max_limit}",
            )
        after_position = 0
        if after is not None:
            after_position = decode_cursor(
                secret=self._settings.cursor_secret,
                user_id=user_id,
                cursor=after,
            )

        with self._session_factory() as session:
            rows = repo.list_change_events(
                session,
                user_id=user_id,
                after_position=after_position,
                limit=page_limit,
            )

        has_more = len(rows) > page_limit
        page_rows = rows[:page_limit]
        next_cursor = None
        if page_rows:
            next_cursor = encode_cursor(
                secret=self._settings.cursor_secret,
                user_id=user_id,
                position=int(page_rows[-1].position),
            )
        elif after is not None:
            next_cursor = after

        return ChangeFeedResponse(
            events=[
                ChangeEventResponse(
                    id=r.id,
                    position=int(r.position),
                    event_type=r.event_type,
                    entity_type=r.entity_type,
                    entity_id=r.entity_id,
                    entity_version=r.entity_version,
                    payload=dict(r.payload or {}),
                    created_at=r.created_at,
                )
                for r in page_rows
            ],
            next_cursor=next_cursor,
            has_more=has_more,
        )
