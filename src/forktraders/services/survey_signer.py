"""Deterministic HMAC-SHA256 canonical signing and constant-time verification for Surveys."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
import hashlib
import hmac
import json
import re
import secrets

from forktraders.config import AppSettings
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import SurveyDraft
from forktraders.schemas.enums import SurveySize, TradeSymbol
from forktraders.schemas.fleet import Survey, SurveyDeposit

_NONCE_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,64}$")
_HEX_MAC_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _canonical_expiration(value: datetime) -> str:
    """Normalize any datetime to UTC ISO-8601 with microsecond precision (`YYYY-MM-DDTHH:MM:SS.ffffffZ`)."""
    return _ensure_utc(value).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _normalize_deposit_symbols(
    deposits: Sequence[SurveyDeposit | TradeSymbol | str],
) -> list[str]:
    normalized: list[str] = []
    for item in deposits:
        if isinstance(item, SurveyDeposit):
            normalized.append(item.symbol.value)
        elif isinstance(item, TradeSymbol):
            normalized.append(item.value)
        else:
            normalized.append(TradeSymbol(str(item)).value)
    if not normalized:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Survey must contain at least one deposit.",
            status_code=400,
        )
    return normalized


def _normalize_size(size: SurveySize | str) -> SurveySize:
    if isinstance(size, SurveySize):
        return size
    return SurveySize(str(size))


class SurveySigner:
    """HMAC-SHA256 canonical signer and constant-time integrity verifier for `Survey` payloads.

    Canonical signed payload covers `(symbol, deposits, expiration, size, nonce)`, producing
    signatures of the form `<symbol>-<nonce>-<hmac_sha256_hex>`.
    - When `nonce` is omitted, a fresh cryptographic 64-bit hex nonce is generated so multiple
      identical surveys created in the same millisecond still produce distinct signatures.
    - When `nonce` is explicitly supplied, signing is 100% deterministic.
    """

    def __init__(self, secret: AppSettings | str | bytes) -> None:
        raw = secret.survey_hmac_secret if isinstance(secret, AppSettings) else secret
        secret_bytes = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
        if not secret_bytes:
            raise ValueError("survey_hmac_secret must be non-empty.")
        self._secret = secret_bytes

    @classmethod
    def from_settings(cls, settings: AppSettings) -> SurveySigner:
        """Instantiate a `SurveySigner` from `settings.survey_hmac_secret`."""
        return cls(settings.survey_hmac_secret)

    @staticmethod
    def canonical_payload_bytes(
        *,
        symbol: str,
        deposits: Sequence[SurveyDeposit | TradeSymbol | str],
        expiration: datetime,
        size: SurveySize | str,
        nonce: str,
    ) -> bytes:
        """Build deterministic canonical JSON bytes for `(symbol, deposits, expiration, size, nonce)`."""
        clean_symbol = symbol.strip()
        if not clean_symbol:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Survey waypoint symbol must be non-empty.",
                status_code=400,
            )
        if not _NONCE_PATTERN.fullmatch(nonce):
            raise ValueError(
                f"Survey signature nonce must match {_NONCE_PATTERN.pattern!r} (got {nonce!r})."
            )
        payload = {
            "deposits": _normalize_deposit_symbols(deposits),
            "expiration": _canonical_expiration(expiration),
            "nonce": nonce,
            "size": _normalize_size(size).value,
            "symbol": clean_symbol,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def _compute_mac_hex(
        self,
        *,
        symbol: str,
        deposits: Sequence[SurveyDeposit | TradeSymbol | str],
        expiration: datetime,
        size: SurveySize | str,
        nonce: str,
    ) -> str:
        message = self.canonical_payload_bytes(
            symbol=symbol,
            deposits=deposits,
            expiration=expiration,
            size=size,
            nonce=nonce,
        )
        return hmac.new(self._secret, message, hashlib.sha256).hexdigest()

    def sign_payload(
        self,
        *,
        symbol: str,
        deposits: Sequence[SurveyDeposit | TradeSymbol | str],
        expiration: datetime,
        size: SurveySize | str,
        nonce: str | None = None,
    ) -> str:
        """Compute canonical `<symbol>-<nonce>-<hmac_sha256>` signature string."""
        resolved_nonce = nonce if nonce is not None else secrets.token_hex(8)
        mac_hex = self._compute_mac_hex(
            symbol=symbol,
            deposits=deposits,
            expiration=expiration,
            size=size,
            nonce=resolved_nonce,
        )
        return f"{symbol.strip()}-{resolved_nonce}-{mac_hex}"

    def sign_draft(
        self,
        waypoint_symbol: str,
        draft: SurveyDraft,
        *,
        nonce: str | None = None,
    ) -> Survey:
        """Convert a simulation `SurveyDraft` at `waypoint_symbol` into a signed `Survey`."""
        exp_utc = _ensure_utc(draft.expiration)
        signature = self.sign_payload(
            symbol=waypoint_symbol,
            deposits=draft.deposits,
            expiration=exp_utc,
            size=draft.size,
            nonce=nonce,
        )
        return Survey(
            signature=signature,
            symbol=waypoint_symbol.strip(),
            deposits=[SurveyDeposit(symbol=sym) for sym in draft.deposits],
            expiration=exp_utc,
            size=draft.size,
        )

    def sign_drafts(
        self,
        waypoint_symbol: str,
        drafts: Sequence[SurveyDraft],
    ) -> list[Survey]:
        """Sign a batch of `SurveyDraft`s for `waypoint_symbol`, each with a fresh collision-free nonce."""
        return [self.sign_draft(waypoint_symbol, draft) for draft in drafts]

    def sign_survey(
        self,
        survey: Survey,
        *,
        nonce: str | None = None,
    ) -> Survey:
        """Return a copy of `survey` carrying a freshly computed canonical HMAC-SHA256 `signature`."""
        exp_utc = _ensure_utc(survey.expiration)
        signature = self.sign_payload(
            symbol=survey.symbol,
            deposits=survey.deposits,
            expiration=exp_utc,
            size=survey.size,
            nonce=nonce,
        )
        return survey.model_copy(update={"signature": signature, "expiration": exp_utc})

    def verify(
        self,
        survey: Survey,
        *,
        waypoint_symbol: str | None = None,
        now: datetime | None = None,
    ) -> Survey:
        """Verify `survey` HMAC-SHA256 integrity in constant time (plus optional waypoint/expiration checks).

        Raises `AppError(ErrorCode.VALIDATION_ERROR, status_code=400)` if the signature is
        malformed, signed with a different secret, or any field of `(signature, symbol,
        deposits, expiration, size)` has been tampered with.
        """
        raw_sig = survey.signature
        parts = raw_sig.rsplit("-", 2)
        has_three_parts = len(parts) == 3

        if has_three_parts:
            _sig_symbol, raw_nonce, raw_mac = parts
            nonce_ok = bool(_NONCE_PATTERN.fullmatch(raw_nonce))
            mac_ok = bool(_HEX_MAC_PATTERN.fullmatch(raw_mac))
        else:
            raw_nonce = ""
            nonce_ok = False
            mac_ok = False

        # Always run HMAC computation and `hmac.compare_digest` using a valid fallback nonce
        # so malformed nonces/signatures follow the same constant-time verification path.
        calc_nonce = raw_nonce if nonce_ok else "0000000000000000"
        expected_mac = self._compute_mac_hex(
            symbol=survey.symbol,
            deposits=survey.deposits,
            expiration=survey.expiration,
            size=survey.size,
            nonce=calc_nonce,
        )
        expected_signature = f"{survey.symbol.strip()}-{calc_nonce}-{expected_mac}"

        digest_matches = hmac.compare_digest(
            raw_sig.encode("utf-8"),
            expected_signature.encode("utf-8"),
        )
        if not (has_three_parts and nonce_ok and mac_ok and digest_matches):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Invalid or tampered survey signature.",
                status_code=400,
                data={"signature": raw_sig},
            )

        if waypoint_symbol is not None and survey.symbol != waypoint_symbol:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Survey waypoint {survey.symbol!r} does not match ship waypoint {waypoint_symbol!r}.",
                status_code=400,
                data={
                    "surveyWaypoint": survey.symbol,
                    "shipWaypoint": waypoint_symbol,
                },
            )

        if now is not None and _ensure_utc(survey.expiration) <= _ensure_utc(now):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Survey has expired.",
                status_code=400,
                data={"expiration": _ensure_utc(survey.expiration).isoformat()},
            )

        return survey

    def verify_survey(
        self,
        survey: Survey,
        *,
        waypoint_symbol: str | None = None,
        now: datetime | None = None,
    ) -> Survey:
        """Alias for `verify`."""
        return self.verify(survey, waypoint_symbol=waypoint_symbol, now=now)

    def is_valid(
        self,
        survey: Survey,
        *,
        waypoint_symbol: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Return `True` if `survey` passes `verify(...)`, otherwise `False`."""
        try:
            self.verify(survey, waypoint_symbol=waypoint_symbol, now=now)
        except AppError:
            return False
        return True
