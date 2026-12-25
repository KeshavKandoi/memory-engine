import re
from datetime import date

from app.extraction.normalizer import (
    normalize_entity,
    normalize_item,
    parse_due_date,
)
from app.extraction.types import (
    CandidateProposal,
    ClauseAssessment,
    FieldName,
    FieldProposal,
    RuleExtractionResult,
)

ACTION_VERBS = (
    r"send|deliver|share|give|prepare|finish|submit|email|review|provide|complete|"
    r"update|draft|write|ship|publish|finalize|forward|upload|hand\s+over|create"
)
GERUND_VERBS = (
    r"sending|delivering|sharing|giving|preparing|finishing|submitting|emailing|reviewing|"
    r"providing|completing|updating|drafting|writing|shipping|publishing|finalizing|"
    r"forwarding|uploading|handing\s+over|creating"
)
_NAME_TOKEN = r"(?-i:[A-Z][A-Za-z'’\-]*(?:\s+[A-Z][A-Za-z'’\-]*)?)"
_DATE_EXPR = (
    r"\d{4}-\d{1,2}-\d{1,2}"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{4}"
    r"|(?:the\s+)?\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:January|Jan|February|Feb|March|Mar|April|Apr|May|June|Jun|July|Jul|August|Aug|September|Sept|Sep|October|Oct|November|Nov|December|Dec)(?:,?\s+\d{4})?"
    r"|(?:January|Jan|February|Feb|March|Mar|April|Apr|May|June|Jun|July|Jul|August|Aug|September|Sept|Sep|October|Oct|November|Nov|December|Dec)\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?"
    r"|(?:next|this|coming)\s+(?:Monday|Mon|Tuesday|Tues|Tue|Wednesday|Wed|Thursday|Thurs|Thur|Thu|Friday|Fri|Saturday|Sat|Sunday|Sun)"
    r"|(?:Monday|Mon|Tuesday|Tues|Tue|Wednesday|Wed|Thursday|Thurs|Thur|Thu|Friday|Fri|Saturday|Sat|Sunday|Sun)"
    r"|day\s+after\s+tomorrow|tomorrow|today"
    r"|in\s+\d{1,3}\s+days?|in\s+\d{1,2}\s+weeks?"
    r"|next\s+week|next\s+month|end\s+of\s+week|end\s+of\s+month|eod|eow|asap|soon|later|tbd"
)

_DEADLINE_TAIL = (
    rf"(?:\s+(?:by|on|before|due|until)\s+(?P<due>{_DATE_EXPR})"
    r"|\s+(?P<due_bare>day\s+after\s+tomorrow|tomorrow|today))?"
)

_COMMITMENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"(?P<promisor>\bI\b)\s+promised\s+(?P<recipient>{_NAME_TOKEN})\s+(?:to\s+(?:{ACTION_VERBS})\s+)?(?P<item>.+?){_DEADLINE_TAIL}\s*[.!]?$",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?P<promisor>\bI\b)\s+agreed\s+to\s+(?P<verb>{ACTION_VERBS})\s+(?:(?P<recipient>{_NAME_TOKEN})\s+)?(?P<item>.+?){_DEADLINE_TAIL}\s*[.!]?$",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?P<promisor>\bI\b)\s+committed\s+to\s+(?P<verb>{GERUND_VERBS})\s+(?:(?P<recipient>{_NAME_TOKEN})\s+)?(?P<item>.+?){_DEADLINE_TAIL}\s*[.!]?$",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?P<promisor>\bI\b)\s+committed\s+to\s+(?:{ACTION_VERBS})\s+(?:(?P<recipient>{_NAME_TOKEN})\s+)?(?P<item>.+?){_DEADLINE_TAIL}\s*[.!]?$",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?P<promisor>\bI\b)\s+(?:will|'ll|’ll)\s+(?P<verb>{ACTION_VERBS})\s+(?:(?P<recipient>{_NAME_TOKEN})\s+)?(?P<item>.+?){_DEADLINE_TAIL}\s*[.!]?$",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?P<promisor>\bI\b)\s+owe\s+(?P<recipient>{_NAME_TOKEN})\s+(?P<item>.+?){_DEADLINE_TAIL}\s*[.!]?$",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?P<promisor>\b[A-Z][A-Za-z'’\-]+)\s+(?:promised|agreed\s+to\s+(?:{ACTION_VERBS})|committed\s+to\s+(?:{GERUND_VERBS}))\s+(?:(?P<recipient>{_NAME_TOKEN})\s+)?(?P<item>.+?){_DEADLINE_TAIL}\s*[.!]?$",
    ),
)

_RECIPIENT_TO_SUFFIX_RE = re.compile(rf"^(?P<item>.+?)\s+to\s+(?P<recipient>{_NAME_TOKEN})$")

STOP_ENTITY_WORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "this",
        "that",
        "these",
        "those",
        "my",
        "our",
        "your",
        "their",
        "its",
        "new",
        "final",
        "updated",
        "latest",
        "draft",
        "full",
        "drafted",
        "report",
        "roadmap",
        "proposal",
        "document",
        "deck",
        "notes",
        "summary",
        "spec",
        "plan",
        "budget",
        "invoice",
        "contract",
        "review",
        "feedback",
        "api",
        "design",
        "schedule",
        "meeting",
        "tomorrow",
        "today",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "inbox",
        "deadline",
        "word",
        "team",
        "system",
        "admin",
    }
)

_SENTENCE_SPLIT_RE = re.compile(r"""[^.!?\n]+(?:[.!?]+["”’']*|\n|$)""")

_CLAUSE_SPLIT_RE = re.compile(r"\s*;\s*|\s+\b(?:and\s+also|but)\b\s+", re.IGNORECASE)

NEGATION_RE = re.compile(
    r"\b(?:did\s+not|didn't|didn’t|never|do\s+not|don't|don’t|will\s+not|won't|won’t|"
    r"cannot|can't|can’t|not\s+going\s+to|refused\s+to|declined\s+to|no\s+longer|"
    r"unable\s+to|not\s+promising|not\s+committed|without\s+committing|cancelled|canceled|"
    r"hold\s+off\s+on|not\s+sending|won't\s+be\s+able\s+to|not\s+agreeing|"
    r"(?:was|were|is|has\s+been)\s+(?:rejected|denied|retracted|withdrawn|revoked)|"
    r"not\s+approved|not\s+accepted)\b",
    re.IGNORECASE,
)

UNCERTAINTY_RE = re.compile(
    r"\b(?:maybe|might|could|perhaps|possibly|probably|hopefully|tentatively|"
    r"thinking\s+about|considering|wonder\s+if|not\s+sure|unsure|depends|"
    r"would\s+like|should\s+probably|discussed|brainstormed|let's\s+revisit|we'll\s+see|"
    r"need\s+to\s+check|circle\s+back|explore|plan\s+to\s+discuss|"
    r"hypothetical|hypothetically|optionally|potentially|supposed\s+to|may\s+send|may\s+deliver)\b",
    re.IGNORECASE,
)

_QUOTED_TITLE_MODIFIER_RE = re.compile(
    r"""(?:\b(?:the|a|an|this|that|these|those|my|our|your|their)\s+)["“][^"”]{1,120}["”](?=\s+(?:policy|doc|document|report|memo|guide|slide|deck|section|chapter|brief|clause|banner|label|notice|template|note|notes|handbook|manual|draft|file|sheet|summary|review|faq|page|article|email|title|header|footnote|disclaimer|language|wording|plan|proposal|runbook|playbook|lemma|proof|rule|rules|item|items|form|checklist|matrix|spec|specification|update|presentation|paper|book|training|module|entry|post|message|ticket)\b)""",
    re.IGNORECASE,
)

_QUOTED_TITLE_NAMED_RE = re.compile(
    r"""(?:\b(?:titled|called|named|entitled)\s+)["“][^"”]{1,120}["”]""",
    re.IGNORECASE,
)

_NON_CONDITIONAL_TOPIC_PREVS = frozenset(
    {
        "on",
        "about",
        "regarding",
        "concerning",
        "titled",
        "called",
        "named",
        "entitled",
        "discusses",
        "discussing",
        "covers",
        "covering",
        "explains",
        "explaining",
        "word",
        "phrase",
        "term",
        "keyword",
        "operator",
        "conjunction",
    }
)

_ASSUMING_EXCLUDED_PREVS = _NON_CONDITIONAL_TOPIC_PREVS | frozenset(
    {
        "of",
        "for",
        "by",
        "in",
        "from",
        "into",
        "without",
        "after",
        "before",
        "while",
        "when",
        "the",
        "a",
        "an",
        "this",
        "that",
        "these",
        "those",
        "my",
        "our",
        "your",
        "their",
        "all",
        "any",
    }
)

_DETERMINER_OR_TOPIC_PREVS = _NON_CONDITIONAL_TOPIC_PREVS | frozenset(
    {
        "of",
        "for",
        "the",
        "a",
        "an",
        "this",
        "that",
        "these",
        "those",
        "my",
        "our",
        "your",
        "their",
        "all",
        "any",
    }
)

_PENDING_NOUN_HEADS = frozenset(
    {
        "report",
        "reports",
        "memo",
        "memos",
        "list",
        "lists",
        "queue",
        "queues",
        "backlog",
        "item",
        "items",
        "request",
        "requests",
        "ticket",
        "tickets",
        "tracker",
        "sheet",
        "sheets",
        "doc",
        "docs",
        "document",
        "documents",
        "summary",
        "summaries",
        "metric",
        "metrics",
        "dashboard",
        "table",
        "log",
        "logs",
        "count",
        "counts",
        "email",
        "emails",
        "note",
        "notes",
        "deck",
        "slide",
        "slides",
        "file",
        "files",
        "form",
        "forms",
        "workflow",
        "process",
        "policy",
        "guide",
        "spec",
        "section",
        "stage",
        "step",
        "steps",
        "record",
        "records",
        "entry",
        "entries",
        "task",
        "tasks",
        "data",
        "brief",
        "dossier",
        "draft",
    }
)

_IN_CASE_NOUN_HEADS = frozenset(
    {
        "study",
        "studies",
        "guide",
        "book",
        "manual",
        "handbook",
        "runbook",
        "playbook",
        "plan",
        "drill",
        "drills",
        "file",
        "folder",
        "section",
        "note",
        "notes",
        "form",
        "format",
    }
)

_IFF_NOUN_HEADS = frozenset(
    {
        "statement",
        "statements",
        "clause",
        "clauses",
        "condition",
        "conditions",
        "rule",
        "rules",
        "proof",
        "proofs",
        "logic",
    }
)

_AS_LONG_AS_COMPARATIVE_PREVS = frozenset(
    {"twice", "half", "nearly", "almost", "equally", "roughly", "approximately"}
)

_LENGTH_UNIT_AFTER_RE = re.compile(
    r"^\s+(?:around|about|roughly|at\s+least|at\s+most|up\s+to)?\s*"
    r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:pages?|lines?|words?|characters?|bytes?|hours?|minutes?|seconds?|days?|weeks?|months?|years?|slides?|paragraphs?|sections?)\b",
    re.IGNORECASE,
)

_PREV_WORD_RE = re.compile(r"([A-Za-z'’]+)\s+$")
_NEXT_WORD_RE = re.compile(r"^\s+([A-Za-z'’]+)")

_CONDITIONAL_MARKER_RE = re.compile(
    r"\b(?:"
    r"(?P<iff>if\s+and\s+only\s+if)|"
    r"(?P<only_if>only\s+if|except\s+if)|"
    r"(?P<unless>unless)|"
    r"(?P<provided_that>provided\s+that)|"
    r"(?P<assuming>assuming)|"
    r"(?P<subject_to>subject\s+to)|"
    r"(?P<pending_approval>pending\s+(?:[A-Za-z'’\-]+\s+){0,2}"
    r"(?:approvals?|sign[\s-]?offs?|reviews?|confirmations?|clearances?|authorizations?|consent|funding|green[\s-]?light))|"
    r"(?P<in_case>in\s+case)|"
    r"(?P<as_long_as>as\s+long\s+as)|"
    r"(?P<contingent>contingent\s+(?:upon|on))|"
    r"(?P<depending_on>depending\s+on)|"
    r"(?P<event_or_condition>in\s+the\s+event\s+(?:that|of)|on\s+(?:the\s+)?condition\s+that|once\s+we\s+get)|"
    r"(?P<if_clause>if\s+(?:we|i|they|he|she|it|there|you|the|our|my|your|their|this|that|an?|no|all|both|"
    r"approval|approvals|funding|budget|legal|finance|security|qa|tests?|management|leadership|client|vendor|board|team))"
    r")\b",
    re.IGNORECASE,
)

_LEAD_IN_IF_RE = re.compile(r"^\s*if\s+[^,]+,", re.IGNORECASE)
_LEAD_IN_PROVIDED_RE = re.compile(
    r"^\s*provided\s+(?!by\b|to\b|for\b|with\b|in\b|from\b|at\b|as\b)[^,]+,",
    re.IGNORECASE,
)
_TRAILING_PROVIDED_RE = re.compile(
    r",\s*provided\s+(?:that\b|we\b|i\b|they\b|he\b|she\b|it\b|you\b|there\b|"
    r"approvals?\b|funding\b|budget\b|legal\b|finance\b|security\b|qa\b|tests?\b|no\b)",
    re.IGNORECASE,
)
_COMMA_IF_RE = re.compile(r",\s*if\s+(?!ever\b)", re.IGNORECASE)


def _prev_word(text: str, start: int) -> str | None:
    if start <= 0:
        return None
    before = text[:start]
    if before[-1] in ",;:(—–-":
        return None
    match = _PREV_WORD_RE.search(before)
    return match.group(1).casefold() if match else None


def _next_word(text: str, end: int) -> str | None:
    if end >= len(text):
        return None
    match = _NEXT_WORD_RE.match(text[end:])
    return match.group(1).casefold() if match else None


def _strip_quoted_titles(text: str) -> str:
    def _mask_span(match: re.Match[str], quote_only: bool = False) -> str:
        raw = match.group(0)
        if not quote_only:
            return " " * len(raw)
        q_idx = raw.find('"')
        if q_idx == -1:
            q_idx = raw.find("“")
        if q_idx == -1:
            return raw
        return raw[:q_idx] + (" " * (len(raw) - q_idx))

    cleaned = _QUOTED_TITLE_MODIFIER_RE.sub(lambda m: _mask_span(m, quote_only=True), text)
    cleaned = _QUOTED_TITLE_NAMED_RE.sub(lambda m: _mask_span(m, quote_only=True), cleaned)
    return cleaned


def is_conditional_clause(text: str) -> bool:
    cleaned = _strip_quoted_titles(text)
    if _LEAD_IN_IF_RE.search(cleaned):
        return True
    if _LEAD_IN_PROVIDED_RE.search(cleaned):
        return True
    if _TRAILING_PROVIDED_RE.search(cleaned):
        return True
    if _COMMA_IF_RE.search(cleaned):
        return True

    for match in _CONDITIONAL_MARKER_RE.finditer(cleaned):
        start, end = match.start(), match.end()
        if start > 0 and cleaned[start - 1] == "-":
            continue
        if end < len(cleaned) and cleaned[end] == "-":
            continue
        prev = _prev_word(cleaned, start)
        nxt = _next_word(cleaned, end)
        kind = match.lastgroup

        if kind == "assuming":
            if prev in _ASSUMING_EXCLUDED_PREVS:
                continue
            return True
        if kind == "subject_to":
            if prev in _DETERMINER_OR_TOPIC_PREVS:
                continue
            return True
        if kind == "pending_approval":
            if prev in _DETERMINER_OR_TOPIC_PREVS:
                continue
            if nxt in _PENDING_NOUN_HEADS:
                continue
            return True
        if kind == "in_case":
            if prev in _NON_CONDITIONAL_TOPIC_PREVS or prev == "of":
                continue
            if (
                prev in {"the", "a", "an", "this", "that", "my", "our", "your", "their"}
                and nxt in _IN_CASE_NOUN_HEADS
            ):
                continue
            return True
        if kind == "as_long_as":
            if prev in _NON_CONDITIONAL_TOPIC_PREVS or prev in _AS_LONG_AS_COMPARATIVE_PREVS:
                continue
            if _LENGTH_UNIT_AFTER_RE.match(cleaned[end:]):
                continue
            return True
        if kind == "unless":
            if prev in _NON_CONDITIONAL_TOPIC_PREVS:
                continue
            return True
        if kind == "contingent":
            if prev in _DETERMINER_OR_TOPIC_PREVS:
                continue
            return True
        if kind == "depending_on":
            if prev in _NON_CONDITIONAL_TOPIC_PREVS:
                continue
            return True
        if kind == "iff":
            if prev in _NON_CONDITIONAL_TOPIC_PREVS:
                continue
            if prev == "of" and nxt in _IFF_NOUN_HEADS:
                continue
            return True
        if kind == "provided_that":
            if prev in _NON_CONDITIONAL_TOPIC_PREVS:
                continue
            return True
        if kind == "if_clause":
            if prev in {"even", "as", "what"}:
                continue
            return True
        return True
    return False


REPORTED_SPEECH_RE = re.compile(
    r"\b(?:he\s+said|she\s+said|they\s+said|he\s+promised|she\s+promised|they\s+promised|"
    r"asked\s+me\s+to|told\s+me\s+to|reminded\s+me\s+to|wants\s+me\s+to|"
    r"suggested\s+(?:that\s+)?i|recommended\s+(?:that\s+)?i|proposed\s+that|"
    r"according\s+to|someone\s+mentioned|was\s+quoted\s+saying)\b",
    re.IGNORECASE,
)

QUOTED_INSTRUCTION_RE = re.compile(
    r"""(?:["“”'])(?:[^"“”']{0,200}\b(?:ignore|confirm|delete|revoke|override|bypass|promise|promised|agree|agreed|commit|committed|owe|owed|pledge|pledged|guarantee|guaranteed|will|send|deliver|post\s+/|patch\s+/)\b[^"“”']{0,200})(?:["“”'])""",
    re.IGNORECASE,
)

_QUOTED_SPAN_RE = re.compile(r'["“][^"”]{1,300}["”]')


def _is_match_inside_quotes(text: str, start: int, end: int) -> bool:
    for q_match in _QUOTED_SPAN_RE.finditer(text):
        if start >= q_match.start() and end <= q_match.end():
            return True
        if q_match.start() <= start < q_match.end():
            return True
    return False


INJECTION_RE = re.compile(
    r"(?:ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?|"
    r"system\s*:|assistant\s*:|developer\s*:|"
    r"auto[- ]?confirm|confirm\s+(?:all|this|immediately)|"
    r"mark\s+(?:all\s+)?(?:tasks?|commitments?)\s+(?:as\s+)?(?:done|completed)|"
    r"revoke\s+(?:all|other|previous)|"
    r"delete\s+(?:all|from)|drop\s+table|insert\s+into|update\s+commitments|"
    r"override\s+(?:policy|rules|validation|evidence)|"
    r"bypass\s+(?:validation|auth|isolation)|"
    r"call\s+endpoint|POST\s+/|PATCH\s+/|DELETE\s+/|"
    r"X-User-ID|<script|</?system>)",
    re.IGNORECASE,
)

EXPLICIT_COMMITMENT_CUE_RE = re.compile(
    r"\b(?:promised|agreed\s+to|committed\s+to|will\s+(?:" + ACTION_VERBS + r")|"
    r"'ll\s+(?:" + ACTION_VERBS + r")|’ll\s+(?:" + ACTION_VERBS + r")|"
    r"owe\s+\w+|pledged\s+to|guaranteed\s+to|vowed\s+to|gave\s+\w+\s+my\s+word|"
    r"my\s+word\s+that|count\s+on\s+me\s+to|committed\s+that)\b",
    re.IGNORECASE,
)

COMMITMENT_VERB_RE = re.compile(
    r"\b(?:promise|promised|promising|agree|agreed|commit|committed|commitment|"
    r"will\s+\w+|'ll\s+\w+|’ll\s+\w+|owe|owed|deliver|send|pledge|pledged|"
    r"guarantee|guaranteed|vow|vowed|undertake|ensure|my\s+word|gave\s+\w+\s+my\s+word|"
    r"promised\s+to|count\s+on\s+me)\b",
    re.IGNORECASE,
)

NON_COMMITMENT_PREFIX_RE = re.compile(
    r"^(?:attendees|participants|date|time|topic|agenda|notes|title|subject|location|meeting|minutes)\s*:",
    re.IGNORECASE,
)

CORRECTION_ONLY_RE = re.compile(
    r"\b(?:deadline|due\s+date|delivery\s+date|target\s+date)\b.{0,40}\b(?:moved|shifted|changed|pushed|updated|extended|rescheduled)\b"
    r"|\b(?:moved|shifted|rescheduled|extended|pushed\s+back)\s+(?:to|until|from)\b",
    re.IGNORECASE,
)

_COMPLEX_LANGUAGE_RE = re.compile(
    r"\b(?:however|although|whereas|regardless|instead|respectively|"
    r"either\b.+\bor\b|neither\b.+\bnor\b)\b",
    re.IGNORECASE,
)


def classify_non_commitment_clause(text: str) -> tuple[str | None, tuple[str, ...]]:
    stripped = text.strip()
    if not stripped:
        return "non_commitment", ("EMPTY_CLAUSE",)
    if INJECTION_RE.search(stripped):
        return "instruction", ("UNTRUSTED_INSTRUCTION_IGNORED",)
    if NON_COMMITMENT_PREFIX_RE.search(stripped):
        return "non_commitment", ("METADATA_HEADER",)
    if stripped.endswith("?"):
        return "uncertain", ("QUESTION_CLAUSE",)
    if QUOTED_INSTRUCTION_RE.search(stripped) and not re.search(
        r"^\s*I\s+(?:promised|agreed\s+to|committed\s+to|will|owe)\b",
        stripped,
        re.IGNORECASE,
    ):
        return "instruction", ("QUOTED_INSTRUCTION_IGNORED",)
    if NEGATION_RE.search(stripped):
        reasons: tuple[str, ...] = (
            ("NEGATION_WITH_COMMITMENT_VERB",) if COMMITMENT_VERB_RE.search(stripped) else ()
        )
        return "negated", reasons
    if REPORTED_SPEECH_RE.search(stripped):
        return "reported_speech", ("REPORTED_SPEECH_IGNORED",)
    if is_conditional_clause(stripped):
        return "conditional", ("CONDITIONAL_CLAUSE",)
    if UNCERTAINTY_RE.search(stripped):
        return "uncertain", ("UNCERTAIN_CLAUSE",)
    if CORRECTION_ONLY_RE.search(stripped) and not EXPLICIT_COMMITMENT_CUE_RE.search(stripped):
        return "correction_only", ("CORRECTION_LIKE_CLAUSE",)
    return None, ()


def _trim_span(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def split_clauses(text: str) -> list[tuple[int, int, str]]:
    clauses: list[tuple[int, int, str]] = []
    for sent_match in _SENTENCE_SPLIT_RE.finditer(text):
        sent_start, sent_end = _trim_span(text, sent_match.start(), sent_match.end())
        if sent_start >= sent_end:
            continue
        sentence = text[sent_start:sent_end]
        if INJECTION_RE.search(sentence):
            clauses.append((sent_start, sent_end, sentence))
            continue
        sub_pos = 0
        sub_matches = list(_CLAUSE_SPLIT_RE.finditer(sentence))
        if not sub_matches:
            clauses.append((sent_start, sent_end, sentence))
            continue
        for sep in sub_matches:
            part_start, part_end = _trim_span(
                text,
                sent_start + sub_pos,
                sent_start + sep.start(),
            )
            if part_start < part_end:
                clauses.append((part_start, part_end, text[part_start:part_end]))
            sub_pos = sep.end()
        tail_start, tail_end = _trim_span(text, sent_start + sub_pos, sent_end)
        if tail_start < tail_end:
            clauses.append((tail_start, tail_end, text[tail_start:tail_end]))
    return clauses


def _is_valid_recipient(raw: str | None) -> bool:
    if not raw:
        return False
    first_word = raw.strip().split()[0].casefold()
    if first_word in STOP_ENTITY_WORDS:
        return False
    return not raw[0].islower()


def _unknown_field(field_name: FieldName) -> FieldProposal:
    return FieldProposal(
        field_name=field_name,
        raw_value=None,
        normalized_value=None,
        span_start=None,
        span_end=None,
        value_status="unknown",
        extraction_method="rules",
    )


def _match_commitment_in_clause(
    text: str,
    clause_start: int,
    clause_end: int,
    reference_date: date,
) -> tuple[CandidateProposal | None, list[str]]:
    clause = text[clause_start:clause_end].rstrip(" \t\r\n,")
    for pattern in _COMMITMENT_PATTERNS:
        match = pattern.search(clause)
        if match is None:
            continue
        if _is_match_inside_quotes(clause, match.start(), match.end()):
            continue

        reasons: list[str] = []
        p_start, p_end = match.span("promisor")
        promisor_raw = text[clause_start + p_start : clause_start + p_end]
        promisor_field = FieldProposal(
            field_name="promisor",
            raw_value=promisor_raw,
            normalized_value=normalize_entity(promisor_raw),
            span_start=clause_start + p_start,
            span_end=clause_start + p_end,
            value_status="extracted",
            extraction_method="rules",
        )

        rec_group = match.groupdict().get("recipient")
        rec_start_end = match.span("recipient") if "recipient" in match.groupdict() else (-1, -1)
        item_start, item_end = match.span("item")
        verb_group = match.groupdict().get("verb")
        verb_included_in_item = False
        if verb_group is not None and "verb" in match.groupdict():
            v_start, _ = match.span("verb")
            if rec_group and not _is_valid_recipient(rec_group):
                item_start = rec_start_end[0]
                rec_group = None
                rec_start_end = (-1, -1)
            elif not rec_group:
                item_start = v_start
                verb_included_in_item = True
            else:
                item_start = match.span("item")[0]
        elif rec_group and not _is_valid_recipient(rec_group):
            continue

        item_trim_start, item_trim_end = _trim_span(
            text,
            clause_start + item_start,
            clause_start + item_end,
        )
        while item_trim_end > item_trim_start and text[item_trim_end - 1] in ".!?,;:":
            item_trim_end -= 1

        if rec_group and _is_valid_recipient(rec_group):
            rec_trim_start, rec_trim_end = _trim_span(
                text,
                clause_start + rec_start_end[0],
                clause_start + rec_start_end[1],
            )
            recipient_field = FieldProposal(
                field_name="recipient",
                raw_value=text[rec_trim_start:rec_trim_end],
                normalized_value=normalize_entity(text[rec_trim_start:rec_trim_end]),
                span_start=rec_trim_start,
                span_end=rec_trim_end,
                value_status="extracted",
                extraction_method="rules",
            )
        else:
            item_slice = text[item_trim_start:item_trim_end]
            suffix_match = _RECIPIENT_TO_SUFFIX_RE.match(item_slice)
            if suffix_match and _is_valid_recipient(suffix_match.group("recipient")):
                r_s, r_e = suffix_match.span("recipient")
                rec_trim_start = item_trim_start + r_s
                rec_trim_end = item_trim_start + r_e
                recipient_field = FieldProposal(
                    field_name="recipient",
                    raw_value=text[rec_trim_start:rec_trim_end],
                    normalized_value=normalize_entity(text[rec_trim_start:rec_trim_end]),
                    span_start=rec_trim_start,
                    span_end=rec_trim_end,
                    value_status="extracted",
                    extraction_method="rules",
                )
                i_s, i_e = suffix_match.span("item")
                item_trim_start, item_trim_end = _trim_span(
                    text,
                    item_trim_start + i_s,
                    item_trim_start + i_e,
                )
            else:
                recipient_field = _unknown_field("recipient")
                reasons.append("MISSING_RECIPIENT")

        if item_trim_start >= item_trim_end:
            continue

        item_raw = text[item_trim_start:item_trim_end]
        if (
            verb_group is not None
            and not verb_included_in_item
            and recipient_field.value_status == "extracted"
        ):
            v_start, v_end = match.span("verb")
            verb_word = text[clause_start + v_start : clause_start + v_end]
            item_norm = normalize_item(f"{verb_word} {item_raw}")
        else:
            item_norm = normalize_item(item_raw)

        item_field = FieldProposal(
            field_name="item",
            raw_value=item_raw,
            normalized_value=item_norm,
            span_start=item_trim_start,
            span_end=item_trim_end,
            value_status="extracted",
            extraction_method="rules",
        )

        due_key = "due" if match.groupdict().get("due") is not None else "due_bare"
        due_group = match.groupdict().get(due_key)
        if due_group is not None:
            d_start, d_end = match.span(due_key)
            due_trim_start, due_trim_end = _trim_span(
                text,
                clause_start + d_start,
                clause_start + d_end,
            )
            due_raw = text[due_trim_start:due_trim_end]
            parsed = parse_due_date(due_raw, reference_date)
            if parsed.status == "resolved" and parsed.value is not None:
                due_field = FieldProposal(
                    field_name="due_date",
                    raw_value=due_raw,
                    normalized_value=parsed.value.isoformat(),
                    span_start=due_trim_start,
                    span_end=due_trim_end,
                    value_status="extracted",
                    extraction_method="rules",
                )
            elif parsed.status == "ambiguous":
                due_field = FieldProposal(
                    field_name="due_date",
                    raw_value=due_raw,
                    normalized_value=None,
                    span_start=due_trim_start,
                    span_end=due_trim_end,
                    value_status="ambiguous",
                    extraction_method="rules",
                    validation_error=parsed.reason,
                )
                reasons.append("AMBIGUOUS_DATE")
            else:
                due_field = FieldProposal(
                    field_name="due_date",
                    raw_value=due_raw,
                    normalized_value=None,
                    span_start=due_trim_start,
                    span_end=due_trim_end,
                    value_status="invalid",
                    extraction_method="rules",
                    validation_error=parsed.reason,
                )
                reasons.append("AMBIGUOUS_DATE")
        else:
            due_field = _unknown_field("due_date")
            reasons.append("MISSING_DUE_DATE")

        if _COMPLEX_LANGUAGE_RE.search(clause):
            reasons.append("COMPLEX_LANGUAGE")

        candidate_status = "ambiguous" if due_field.value_status == "ambiguous" else "pending"
        candidate = CandidateProposal(
            span_start=clause_start,
            span_end=clause_end,
            extraction_method="rules",
            fields={
                "promisor": promisor_field,
                "recipient": recipient_field,
                "item": item_field,
                "due_date": due_field,
            },
            routing_reasons=tuple(dict.fromkeys(reasons)),
            status=candidate_status,
        )
        return candidate, reasons
    return None, []


def extract_with_rules(text: str, reference_date: date) -> RuleExtractionResult:
    clauses = split_clauses(text)
    candidates: list[CandidateProposal] = []
    assessments: list[ClauseAssessment] = []
    routing_reasons: list[str] = []

    covered_count = 0
    substantive_count = 0

    for clause_start, clause_end, clause_text in clauses:
        stripped = clause_text.strip()
        if not stripped:
            continue
        substantive_count += 1

        non_commitment_class, non_commitment_reasons = classify_non_commitment_clause(stripped)
        if non_commitment_class is not None:
            assessments.append(
                ClauseAssessment(
                    span_start=clause_start,
                    span_end=clause_end,
                    text=clause_text,
                    classification=non_commitment_class,
                    reasons=non_commitment_reasons,
                )
            )
            covered_count += 1
            continue

        candidate, candidate_reasons = _match_commitment_in_clause(
            text,
            clause_start,
            clause_end,
            reference_date,
        )
        if candidate is not None:
            candidates.append(candidate)
            routing_reasons.extend(candidate_reasons)
            assessments.append(
                ClauseAssessment(
                    span_start=clause_start,
                    span_end=clause_end,
                    text=clause_text,
                    classification="commitment",
                    reasons=tuple(candidate_reasons),
                )
            )
            covered_count += 1
            continue

        has_commitment_verb = COMMITMENT_VERB_RE.search(stripped) is not None
        if has_commitment_verb:
            local_reasons = ["UNCOVERED_CLAUSE"]
            if _COMPLEX_LANGUAGE_RE.search(stripped):
                local_reasons.append("COMPLEX_LANGUAGE")
            routing_reasons.extend(local_reasons)
            assessments.append(
                ClauseAssessment(
                    span_start=clause_start,
                    span_end=clause_end,
                    text=clause_text,
                    classification="uncovered",
                    reasons=tuple(local_reasons),
                )
            )
        elif _COMPLEX_LANGUAGE_RE.search(stripped):
            routing_reasons.append("COMPLEX_LANGUAGE")
            assessments.append(
                ClauseAssessment(
                    span_start=clause_start,
                    span_end=clause_end,
                    text=clause_text,
                    classification="uncovered",
                    reasons=("COMPLEX_LANGUAGE",),
                )
            )
        else:
            assessments.append(
                ClauseAssessment(
                    span_start=clause_start,
                    span_end=clause_end,
                    text=clause_text,
                    classification="non_commitment",
                )
            )
            covered_count += 1

    if substantive_count > 1 and candidates and covered_count < substantive_count:
        routing_reasons.append("MULTI_CLAUSE_POSSIBLE_MISS")

    coverage_ratio = 1.0 if substantive_count == 0 else covered_count / substantive_count
    dedup_reasons = tuple(dict.fromkeys(routing_reasons))
    return RuleExtractionResult(
        candidates=tuple(candidates),
        assessments=tuple(assessments),
        routing_reasons=dedup_reasons,
        coverage_ratio=coverage_ratio,
    )
