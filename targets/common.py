"""Shared schema helpers, confidence star-rating rules, and atomic JSON storage."""

from __future__ import annotations

import gzip

import json
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]

DATA_STATUS_OK = "ok"
DATA_STATUS_PARTIAL = "partial"
DATA_STATUS_INSUFFICIENT = "insufficient_data"
DATA_STATUS_STALE = "stale"

VALID_DATA_STATUSES = {
    DATA_STATUS_OK,
    DATA_STATUS_PARTIAL,
    DATA_STATUS_INSUFFICIENT,
    DATA_STATUS_STALE,
}

TAIPEI_TZ = timezone(timedelta(hours=8))
US_EASTERN_FALLBACK_TZ = timezone(timedelta(hours=-5))


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def now_taipei_iso() -> str:
    return datetime.now(TAIPEI_TZ).replace(microsecond=0).isoformat()


def today_taipei_str() -> str:
    return datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")


def today_us_eastern_str() -> str:
    """Return current date in America/New_York (used by MLB, NBA, and NHL schedules)."""
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        except Exception:
            pass
    return datetime.now(US_EASTERN_FALLBACK_TZ).strftime("%Y-%m-%d")


def format_stars(stars: int) -> str:
    clamped = max(1, min(5, int(stars)))
    return "★" * clamped + "☆" * (5 - clamped)


def _score_to_raw_stars(score: float) -> int:
    """Map normalized strength score in [0.0, 1.0] to raw stars 1..5."""
    if score >= 0.84:
        return 5
    if score >= 0.70:
        return 4
    if score >= 0.56:
        return 3
    if score >= 0.42:
        return 2
    return 1


@dataclass(frozen=True)
class ConfidenceAssessment:
    data_status: str
    confidence_stars: int
    stars_label: str
    confidence_reason: str
    missing_fields: list[str]
    recommendation: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "data_status": self.data_status,
            "confidence_stars": self.confidence_stars,
            "stars_label": self.stars_label,
            "confidence_reason": self.confidence_reason,
            "missing_fields": list(self.missing_fields),
            "recommendation": self.recommendation,
        }


def assess_confidence(
    *,
    base_score: float,
    required_fields: Iterable[str],
    present_fields: Iterable[str],
    critical_fields: Iterable[str] = (),
    sample_size: int | None = None,
    min_samples_partial: int = 1,
    min_samples_ok: int = 20,
    max_stars_when_ok: int = 5,
    extra_reasons: Iterable[str] = (),
    force_insufficient_reason: str | None = None,
) -> ConfidenceAssessment:
    """Compute standardized data_status, confidence_stars (1..5), stars_label, reason, and missing_fields.

    Hard safety caps:
    - When data_status == "insufficient_data" or any critical field is missing:
      confidence_stars is strictly forced to 1 ("★☆☆☆☆") with explicit "資料不足" / "建議跳過".
    - When data_status == "partial":
      confidence_stars is capped at 2 (if >= 2 missing fields or low sample coverage) or 3 (minor gap),
      never allowing high-confidence 4~5 stars.
    """
    req_list = list(dict.fromkeys(required_fields))
    crit_list = list(dict.fromkeys(critical_fields))
    present_set = set(present_fields)

    missing_fields = [f for f in req_list if f not in present_set]
    missing_critical = [f for f in crit_list if f not in present_set]

    # Ensure critical missing fields are also included in missing_fields
    for f in missing_critical:
        if f not in missing_fields:
            missing_fields.append(f)

    reasons: list[str] = [r for r in extra_reasons if r]
    low_sample_insufficient = (
        sample_size is not None and sample_size < min_samples_partial
    )
    low_sample_partial = (
        sample_size is not None
        and min_samples_partial <= sample_size < min_samples_ok
    )

    if (
        force_insufficient_reason
        or missing_critical
        or low_sample_insufficient
        or (req_list and len(missing_fields) >= len(req_list))
    ):
        data_status = DATA_STATUS_INSUFFICIENT
        stars = 1
        recommendation = "建議跳過"
        detail_parts: list[str] = ["資料不足，建議跳過（強制降級為 1 顆星）"]
        if force_insufficient_reason:
            detail_parts.append(force_insufficient_reason)
        if missing_critical:
            detail_parts.append(f"缺少關鍵欄位：{', '.join(missing_critical)}")
        non_crit_missing = [f for f in missing_fields if f not in missing_critical]
        if non_crit_missing:
            detail_parts.append(f"其他缺漏欄位：{', '.join(non_crit_missing)}")
        if low_sample_insufficient:
            detail_parts.append(
                f"有效樣本數僅 {sample_size} 筆（低於最低門檻 {min_samples_partial} 筆）"
            )
        detail_parts.extend(reasons)
        reason_text = "；".join(detail_parts)
    elif missing_fields or low_sample_partial:
        data_status = DATA_STATUS_PARTIAL
        raw_stars = _score_to_raw_stars(max(0.0, min(1.0, base_score)))
        severe_partial = len(missing_fields) >= 2 or (
            sample_size is not None and sample_size < max(min_samples_partial + 1, min_samples_ok // 2)
        )
        star_cap = 2 if severe_partial else 3
        stars = min(raw_stars, star_cap, max(1, max_stars_when_ok))
        recommendation = "建議跳過或極度保守參考" if stars <= 2 else "謹慎參考"
        detail_parts = [f"資料不完整（上限壓低至 {star_cap} 顆星）"]
        if missing_fields:
            detail_parts.append(f"缺漏欄位：{', '.join(missing_fields)}")
        if low_sample_partial:
            detail_parts.append(
                f"樣本數 {sample_size} 筆未達完整門檻 {min_samples_ok} 筆"
            )
        detail_parts.extend(reasons)
        reason_text = "；".join(detail_parts)
    else:
        data_status = DATA_STATUS_OK
        raw_stars = _score_to_raw_stars(max(0.0, min(1.0, base_score)))
        stars = max(1, min(raw_stars, max_stars_when_ok))
        if stars >= 4:
            recommendation = "基準訊號較明確，可列為優先參考"
        elif stars == 3:
            recommendation = "基準訊號中等，可參考"
        elif stars == 2:
            recommendation = "訊號偏弱，謹慎參考"
        else:
            recommendation = "訊號不足，建議跳過"
        detail_parts = [f"欄位完整（基準強度 {base_score:.2f}）"]
        detail_parts.extend(reasons)
        reason_text = "；".join(detail_parts)

    return ConfidenceAssessment(
        data_status=data_status,
        confidence_stars=stars,
        stars_label=format_stars(stars),
        confidence_reason=reason_text,
        missing_fields=missing_fields,
        recommendation=recommendation,
    )


def load_json_file(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def save_json_file(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    tmp_path.replace(path)


def fetch_json_url(
    url: str,
    *,
    timeout: float = 8.0,
    headers: dict[str, str] | None = None,
) -> tuple[Any | None, str | None]:
    """Fetch JSON from a public HTTP(S) endpoint using stdlib urllib with safe error capture.

    Sends `Accept-Encoding: gzip, deflate` and decompresses gzip bodies: some
    Cloudflare-fronted hosts (e.g. api-web.nhle.com) drop connections that
    announce `Accept-Encoding: identity` (urllib's default) and only answer
    gzip — without this, NHL live fetch fails with IncompleteRead(0 bytes).
    Transient errors (IncompleteRead / remote closed / timeout) are retried
    up to 3 attempts; a partial body that still parses as JSON is accepted.
    HTTP 429 and 5xx are also retried with backoff, at most 3 attempts in
    total. Other HTTP errors are not retried — in particular 403, which the
    Taiwan Lottery API returns persistently: hammering it helps nobody, the
    caller falls back to its backup source instead.
    """
    import time

    req_headers = {
        "User-Agent": "TargetEvalBaseline/1.0 (+https://github.com/actions)",
        "Accept": "application/json",
        "Accept-Encoding": "gzip, deflate",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)

    def _do_open(context: ssl.SSLContext | None) -> Any:
        with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
            raw = resp.read()
            if resp.info().get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return json.loads(raw.decode("utf-8", errors="replace"))

    def _is_transient(err_text: str) -> bool:
        return any(
            token in err_text
            for token in (
                "IncompleteRead",
                "Remote end closed connection",
                "timed out",
                "Connection reset",
                "Temporary failure",
            )
        )

    last_error: str | None = None
    for attempt in range(3):
        try:
            return _do_open(ssl.create_default_context()), None
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code}: {exc.reason}"
            if (exc.code == 429 or 500 <= exc.code <= 599) and attempt < 2:
                time.sleep(0.5 * (2**attempt))
                continue
            return None, last_error
        except urllib.error.URLError as exc:
            # Python 3.13 enables VERIFY_X509_STRICT by default, which rejects some legacy CA/server
            # certs (e.g., Taiwan Lottery API) missing Subject Key Identifier. Retry with full
            # CERT_REQUIRED + hostname verification, only relaxing VERIFY_X509_STRICT.
            reason_str = str(exc.reason)
            if isinstance(exc.reason, ssl.SSLCertVerificationError) and (
                "Missing Subject Key Identifier" in reason_str
                or "Basic Constraints" in reason_str
            ):
                try:
                    compat_ctx = ssl.create_default_context()
                    compat_ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
                    return _do_open(compat_ctx), None
                except Exception as retry_exc:
                    return None, f"Network error: {retry_exc}"
            last_error = f"Network error: {exc.reason}"
        except TimeoutError:
            last_error = "Request timed out"
        except json.JSONDecodeError as exc:
            return None, f"Invalid JSON response: {exc.msg}"
        except Exception as exc:  # pragma: no cover - defensive fallback
            # Some hosts close the connection just before the final chunk; the
            # partial body is often a complete JSON document already.
            partial = getattr(exc, "partial", None)
            if partial:
                try:
                    raw = partial
                    if raw[:2] == b"\x1f\x8b":
                        raw = gzip.decompress(raw)
                    return json.loads(raw.decode("utf-8", errors="replace")), None
                except Exception:
                    pass
            last_error = f"Unexpected fetch error: {exc}"
        if last_error is not None and _is_transient(last_error) and attempt < 2:
            time.sleep(0.5 * (attempt + 1))
            continue
        return None, last_error
    return None, last_error


def fetch_text_url(
    url: str,
    *,
    timeout: float = 8.0,
    headers: dict[str, str] | None = None,
) -> tuple[str | None, str | None]:
    """Fetch raw HTML/text from a public endpoint (used by HTML backup sources)."""
    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as resp:
            return resp.read().decode("utf-8", errors="replace"), None
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        # Some hosts close the connection just before the final chunk;
        # the partial body usually already contains the meta description.
        partial = getattr(exc, "partial", None)
        if partial:
            try:
                text = partial.decode("utf-8", errors="replace")
                if len(text) > 1000:
                    return text, None
            except Exception:
                pass
        return None, f"Network error: {exc}"
