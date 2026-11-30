"""Closed, source-literal contract for the explicitly enabled paired reader."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


PairedHash = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
PairedText = Annotated[str, Field(max_length=4096)]
PairedAlignmentState = Literal['MATCH', 'MISMATCH', 'MISSING', 'AMBIGUOUS']
PairedReason = Literal[
    'APPROVED_ISSUER_EXACT_VARIANT_SLOT', 'ISSUER_REFERENCE_MISSING', 'ISSUER_HELD',
    'ISSUER_EXCLUDED', 'SOURCE_ISIN_MISSING', 'AMBIGUOUS_EXACT_VARIANT_OR_SLOT_WITNESSES',
    'EXACT_ISIN_ONLY_CROSS_ISSUER', 'NO_EXACT_VARIANT_WITNESS',
    'EXACT_WITNESS_NOT_CONFIRMED', 'NO_EXACT_SOURCE_ISIN_WITNESS',
    'CONFIRMED_OCCURRENCE_PRESENT',
]


class PairedModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class PairedError(PairedModel):
    detail: Literal[
        'INVALID_NSE_PAIRED_QUERY', 'INVALID_NSE_PAIRED_CURSOR', 'NSE_PAIRED_HEAD_CHANGED',
        'NSE_PAIRED_READ_UNAVAILABLE', 'NSE_PAIRED_EVIDENCE_DIFFERS',
        'NSE_PAIRED_SCOPE_DIFFERS', 'NSE_PAIRED_ROW_TOO_LARGE', 'ALIGNMENT_UNAVAILABLE',
    ]


class PairedHeader(PairedModel):
    snapshot_id: PairedText
    source_generation: int = Field(gt=0)
    match_run_id: PairedText
    match_generation: int = Field(gt=0)
    run_hash: PairedHash
    source_sha256: PairedHash
    matcher_profile: PairedText
    canonical_source_sha256: PairedHash
    issuer_policy_sha256: PairedHash
    snapshot_input_sha256: PairedHash
    canonical_input_sha256: PairedHash
    issuer_input_sha256: PairedHash
    source_product_review_sha256: PairedHash
    filename: PairedText | None
    filename_generation_date: PairedText | None
    date_basis: Literal['FILENAME']
    retrieved_at_utc: PairedText | None
    schema_version: PairedText
    effective_business_date: None = None
    full_member_scope: Literal['NOT_ESTABLISHED'] = 'NOT_ESTABLISHED'


class PairedPopulation(PairedModel):
    source_occurrences: int = Field(ge=0)
    assessments: int = Field(ge=0)
    confirmed_occurrences: int = Field(ge=0)
    held_occurrences: int = Field(ge=0)
    unmatched_occurrences: int = Field(ge=0)
    witnesses: int = Field(ge=0)
    canonical_variants: int = Field(ge=0)
    confirmed_variants: int = Field(ge=0)
    unlinked_variants: int = Field(ge=0)


class PairedAlignment(PairedModel):
    state: PairedAlignmentState
    attachment: Literal['CURRENT_CANONICAL', 'PINNED_ONLY']
    current_family_id: PairedText | None
    current_plan_annotation: PairedText | None


class PairedPinnedVariant(PairedModel):
    variant_key: PairedText
    amc_id: int = Field(gt=0)
    amfi_scheme_code: int = Field(gt=0, lt=2**31)
    durable_family_id: PairedText
    option_type: PairedText | None
    periodicity: PairedText | None
    isin_growth_or_div_payout: PairedText | None
    isin_div_reinvest: PairedText | None
    match_scope: Literal['IN_SCOPE']
    variant_state: Literal['LINKED', 'UNLINKED']
    variant_reason: PairedReason
    confirmed_occurrence_count: int = Field(ge=0)
    witness_occurrence_count: int = Field(ge=0)
    current_identity_alignment: PairedAlignment


class PairedWitness(PairedModel):
    variant_key: PairedText
    matched_isin_slot: Literal['GROWTH_OR_DIV_PAYOUT', 'DIV_REINVEST']
    matched_isin: PairedText
    issuer_gate: Literal['PASS', 'CROSS_ISSUER', 'ISSUER_NOT_APPROVED']
    confirmed: bool
    pinned_amc_id: int = Field(gt=0)
    pinned_amfi_scheme_code: int = Field(gt=0, lt=2**31)
    pinned_durable_family_id: PairedText
    pinned_option_type: PairedText | None
    pinned_periodicity: PairedText | None
    pinned_isin_growth_or_div_payout: PairedText | None
    pinned_isin_div_reinvest: PairedText | None
    pinned_match_scope: Literal['IN_SCOPE']
    current_identity_alignment: PairedAlignment


class PairedFieldHold(PairedModel):
    position: int = Field(ge=1, le=44)
    reason: Literal[
        'SCH44_ADDITIONAL_MAX_UNVERIFIED', 'SCH44_CUTOFF_UNVERIFIED',
        'SCH44_REDEMPTION_MULTIPLIER_UNVERIFIED', 'SCH44_SETTLEMENT_UNVERIFIED',
        'SCH44_AMC_IND_UNVERIFIED', 'SCH44_EXIT_LOAD_UNVERIFIED',
        'SCH44_LOCK_IN_UNVERIFIED', 'SCH44_CHANNEL_CODE_UNVERIFIED',
        'SCH44_REOPENING_DATE_UNVERIFIED', 'SCH44_OPEN_CLOSE_UNVERIFIED',
        'SCH44_BLANK', 'SCH44_TOKEN_UNREVIEWED', 'SCH44_SENTINEL',
        'SCH44_ISIN_INVALID', 'SCH44_PLAN_NEEDS_CROSSWALK',
        'SCH44_REINVESTMENT_TOKEN_UNRESOLVED',
    ]


class PairedOccurrence(PairedModel):
    snapshot_id: PairedText
    row_ordinal: int = Field(gt=0)
    source_line: int = Field(gt=1)
    original_cells: list[PairedText] = Field(min_length=44, max_length=44)
    field_holds: list[PairedFieldHold] = Field(max_length=44)
    provider_amc_code: PairedText
    literal_nse_reinvestment_flag: PairedText
    assessment_state: Literal['CONFIRMED', 'HELD', 'UNMATCHED']
    assessment_reason: PairedReason
    confirmed_variant_key: PairedText | None
    confirmed_isin_slot: Literal['GROWTH_OR_DIV_PAYOUT', 'DIV_REINVEST'] | None
    issuer_state: Literal['APPROVED', 'HELD', 'EXCLUDED', 'MISSING'] | None
    issuer_amc_id: int | None
    issuer_evidence_reference_sha256: PairedHash | None
    source_product_review_disposition: Literal[
        'MF_EXACT', 'MF_HELD', 'MF_UNMATCHED', 'SIF',
        'OTHER_VERIFIED_OUT_OF_SCOPE', 'UNCLASSIFIED',
    ] | None
    source_product_review_reason_sha256: PairedHash | None
    witnesses: list[PairedWitness]
    current_identity_alignment: PairedAlignment | None
    transaction_eligibility: Literal['NOT_ESTABLISHED']
    runtime_activation: Literal['NOT_EVALUATED']


class PairedVariantGroup(PairedModel):
    variant_key: PairedText
    occurrence_ordinals: list[int]


class PairedPage(PairedModel):
    version: Literal['nse-sch44-paired-v2']
    lookup_scope: Literal['AMFI_VARIANT', 'PINNED_FAMILY']
    lookup_identifier: PairedText
    state: Literal['AVAILABLE', 'NOT_PUBLISHED', 'VARIANT_NOT_IN_MATCH_UNIVERSE']
    identity_scope: Literal['MATCH_RUN_PINNED_CANONICAL']
    header: PairedHeader | None
    population: PairedPopulation | None
    pinned_variants: list[PairedPinnedVariant]
    variant_groups: list[PairedVariantGroup]
    routes: list[PairedOccurrence] = Field(max_length=100)
    candidate_assessments: list[PairedOccurrence] = Field(max_length=100)
    field_headers: list[str] = Field(min_length=44, max_length=44)
    view: Literal['confirmed', 'candidates']
    limit: int = Field(ge=1, le=100)
    next_cursor: str | None
    confirmed_scope_occurrence_count: int | None = Field(ge=0)
    expires_at: None
    transaction_eligibility: Literal['NOT_ESTABLISHED']
    runtime_activation: Literal['NOT_EVALUATED']
