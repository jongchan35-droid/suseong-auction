from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def load_json_config(path: str | Path) -> Dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as f:
        return json.load(f)


def _collect_item_text_tokens(item: Dict[str, Any]) -> str:
    """매각유형, 특수권리, 비고 등에서 키워드 검사를 위한 통합 문자열을 만든다."""
    parts: List[str] = []
    for key in ("sale_type", "property_type", "notes", "remarks"):
        val = item.get(key)
        if val:
            parts.append(str(val))
    rights = item.get("special_rights") or []
    if isinstance(rights, list):
        parts.extend(str(r) for r in rights if r)
    elif rights:
        parts.append(str(rights))
    return " ".join(parts)


def evaluate_hard_filters(item: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
    """Hard Filter 조건 위반 사유 목록을 반환한다. 빈 리스트면 통과."""
    hf = config.get("hard_filters", {})
    reasons: List[str] = []

    allowed_types = hf.get("allowed_property_types", [])
    property_type = str(item.get("property_type", "아파트")).strip()
    if allowed_types and property_type not in allowed_types:
        reasons.append(f"허용되지 않는 물건종류 ({property_type})")

    area = float(item.get("exclusive_area_m2", 0.0))
    min_area = hf.get("min_exclusive_area_m2")
    if min_area is not None and area < float(min_area):
        reasons.append(f"전용면적 {float(min_area):.1f}㎡ 미만 ({area:.2f}㎡)")

    max_area = hf.get("max_exclusive_area_m2")
    if max_area is not None and area > float(max_area):
        reasons.append(f"전용면적 {float(max_area):.1f}㎡ 초과 ({area:.2f}㎡)")

    combined_text = _collect_item_text_tokens(item)
    exclude_keywords = hf.get("exclude_keywords", [])
    matched_excludes: List[str] = []
    for kw in exclude_keywords:
        kw_str = str(kw).strip()
        if kw_str and kw_str in combined_text:
            # 상위 키워드('지분매각')가 이미 매칭된 경우 중복 짧은 키워드('지분') 생략
            if any(kw_str in existing for existing in matched_excludes):
                continue
            matched_excludes.append(kw_str)
    if matched_excludes:
        reasons.append(f"제외 키워드 포함 ({', '.join(matched_excludes)})")

    return reasons


def evaluate_warnings(item: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
    """Hard Filter 제외 대상은 아니지만 주의가 필요한 경고 키워드를 추출한다."""
    hf = config.get("hard_filters", {})
    warning_keywords = hf.get("warning_keywords", [])
    combined_text = _collect_item_text_tokens(item)
    warnings: List[str] = []
    for kw in warning_keywords:
        kw_str = str(kw).strip()
        if kw_str and kw_str in combined_text and kw_str not in warnings:
            warnings.append(kw_str)
    return warnings


def score_price_attractiveness(
    discount_rate: Any,
    config: Dict[str, Any],
    appraisal_price: Optional[int] = None,
    min_bid_price: Optional[int] = None,
) -> Tuple[int, str]:
    """가격 매력도 점수를 계산한다. 실거래가 N/A 시 감정가 대비 최저가 비율 폴백을 적용한다."""
    price_cfg = config["price_scoring"]
    max_weight = int(config.get("weights", {}).get("price_attractiveness", 35))

    if isinstance(discount_rate, (int, float)):
        tiers = sorted(
            price_cfg["discount_rate_tiers"],
            key=lambda t: float(t["min_pct"]),
            reverse=True,
        )
        for tier in tiers:
            if float(discount_rate) >= float(tier["min_pct"]):
                return min(int(tier["score"]), max_weight), "market_discount"
        return 0, "market_discount"

    # 실거래가 N/A -> 감정가 대비 최저가 비율 폴백
    if appraisal_price and min_bid_price and appraisal_price > 0:
        ratio_pct = (float(min_bid_price) / float(appraisal_price)) * 100.0
        fallback_tiers = sorted(
            price_cfg.get("fallback_appraisal_tiers", []),
            key=lambda t: float(t["max_ratio_pct"]),
        )
        fallback_cap = int(price_cfg.get("fallback_appraisal_max_score", 20))
        for tier in fallback_tiers:
            if ratio_pct <= float(tier["max_ratio_pct"]):
                return min(int(tier["score"]), fallback_cap, max_weight), "appraisal_fallback"
    return 0, "unavailable"


def score_discount_rate(discount_rate: Any, config: Dict[str, Any]) -> int:
    """할인율 구간별 점수만 단독 계산한다 (단위 테스트 및 외부 호출용)."""
    score, _ = score_price_attractiveness(discount_rate, config)
    return score


def score_commute_convenience(
    dong: str,
    complex_meta: Optional[Dict[str, Any]],
    config: Dict[str, Any],
) -> int:
    """commute_score_override를 우선 적용하고, 미지정 시 법정동 티어 점수를 적용한다."""
    commute_cfg = config["commute_scoring"]
    max_weight = int(config.get("weights", {}).get("commute_convenience", 25))

    if complex_meta and complex_meta.get("commute_score_override") is not None:
        return max(0, min(int(complex_meta["commute_score_override"]), max_weight))

    clean_dong = (dong or "").strip()
    for tier in commute_cfg.get("tiers", {}).values():
        if clean_dong in tier.get("dongs", []):
            return min(int(tier["score"]), max_weight)

    return min(int(commute_cfg.get("default_score", 12)), max_weight)


def score_location_environment(
    dong: str,
    complex_meta: Optional[Dict[str, Any]],
    config: Dict[str, Any],
) -> int:
    """법정동 입지 티어 점수 + 역세권/초품아 가산점을 합산한다."""
    loc_cfg = config["location_scoring"]
    max_score = int(loc_cfg.get("max_score", config.get("weights", {}).get("location_environment", 15)))
    clean_dong = (dong or "").strip()

    base_score = int(loc_cfg.get("default_dong_score", 5))
    for tier in loc_cfg.get("dong_tiers", {}).values():
        if clean_dong in tier.get("dongs", []):
            base_score = int(tier["score"])
            break

    bonuses_cfg = loc_cfg.get("bonuses", {})
    bonus = 0
    if complex_meta:
        is_near_subway = bool(
            complex_meta.get("near_subway_10min", complex_meta.get("is_station_area", False))
        )
        is_chopooma = bool(
            complex_meta.get("elementary_school_adjacent", complex_meta.get("is_chopooma", False))
        )
        if is_near_subway:
            bonus += int(bonuses_cfg.get("near_subway_10min", 0))
        if is_chopooma:
            bonus += int(bonuses_cfg.get("elementary_school_adjacent", 0))

    return min(base_score + bonus, max_score)


def score_complex_quality(
    complex_meta: Optional[Dict[str, Any]],
    config: Dict[str, Any],
    reference_year: Optional[int] = None,
) -> Tuple[int, Dict[str, int]]:
    """세대수(15점) + 건물 연식(10점) 점수를 합산한다."""
    cq_cfg = config["complex_quality_scoring"]
    max_weight = int(config.get("weights", {}).get("complex_quality", 25))
    ref_year = reference_year or date.today().year

    # 1. 세대수
    hh_cfg = cq_cfg["households"]
    households = complex_meta.get("households") if complex_meta else None
    if households is None:
        hh_score = int(hh_cfg.get("default_unknown_score", 5))
    else:
        hh_score = int(hh_cfg.get("default_unknown_score", 5))
        for tier in sorted(hh_cfg["tiers"], key=lambda t: int(t["min_count"]), reverse=True):
            if int(households) >= int(tier["min_count"]):
                hh_score = int(tier["score"])
                break

    # 2. 건물 연식
    age_cfg = cq_cfg["building_age_years"]
    age_years: Optional[int] = None
    if complex_meta:
        if complex_meta.get("building_age_years") is not None:
            age_years = max(0, int(complex_meta["building_age_years"]))
        elif complex_meta.get("built_year") is not None:
            age_years = max(0, ref_year - int(complex_meta["built_year"]))

    if age_years is None:
        age_score = int(age_cfg.get("default_unknown_score", 4))
    else:
        age_score = int(age_cfg.get("default_unknown_score", 4))
        for tier in sorted(age_cfg["tiers"], key=lambda t: int(t["max_age"])):
            if age_years <= int(tier["max_age"]):
                age_score = int(tier["score"])
                break

    total = min(hh_score + age_score, max_weight)
    return total, {"households": hh_score, "building_age": age_score}


def classify_grade(total_score: int, config: Dict[str, Any]) -> str:
    """grade_thresholds 설정에 따라 S/A/B/C 등급을 분류한다."""
    thresholds = config.get("grade_thresholds", {"S": 80, "A": 70, "B": 55, "C": 0})
    sorted_grades = sorted(thresholds.items(), key=lambda kv: int(kv[1]), reverse=True)
    for grade, min_score in sorted_grades:
        if total_score >= int(min_score):
            return str(grade)
    return str(sorted_grades[-1][0]) if sorted_grades else "C"


def lookup_complex_meta(
    item: Dict[str, Any],
    complex_master: Dict[str, Dict[str, Any]],
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """단지 마스터 정보를 조회하고 (메타정보 또는 None, 등록여부)를 반환한다."""
    candidates = [
        str(item.get("matched_complex_name") or "").strip(),
        str(item.get("resolved_complex_name") or "").strip(),
        str(item.get("complex_name") or "").strip(),
    ]
    for name in candidates:
        if name and name in complex_master:
            return dict(complex_master[name]), True
    return None, False


def score_item(
    item: Dict[str, Any],
    config: Dict[str, Any],
    complex_master: Dict[str, Dict[str, Any]],
    reference_year: Optional[int] = None,
) -> Tuple[Dict[str, Any], Optional[str]]:
    """단일 물건에 Hard Filter, Warning 감지 및 100점 만점 스코어링을 적용한다."""
    result = dict(item)
    exclude_reasons = evaluate_hard_filters(item, config)
    warnings = evaluate_warnings(item, config)

    if exclude_reasons:
        result.update(
            {
                "status": "excluded",
                "exclude_reason": exclude_reasons,
                "warnings": warnings,
                "total_score": None,
                "grade": None,
                "score_breakdown": None,
            }
        )
        return result, None

    complex_meta, is_registered = lookup_complex_meta(item, complex_master)
    unregistered_name: Optional[str] = None
    if not is_registered:
        unregistered_name = str(
            item.get("matched_complex_name")
            or item.get("resolved_complex_name")
            or item.get("complex_name")
            or "UNKNOWN"
        ).strip()

    dong = str(item.get("dong", "")).strip()
    price_score, price_score_mode = score_price_attractiveness(
        discount_rate=item.get("discount_rate"),
        config=config,
        appraisal_price=item.get("appraisal_price"),
        min_bid_price=item.get("min_bid_price"),
    )
    commute_score = score_commute_convenience(dong, complex_meta, config)
    location_score = score_location_environment(dong, complex_meta, config)
    quality_score, quality_detail = score_complex_quality(
        complex_meta, config, reference_year=reference_year
    )

    breakdown = {
        "price_attractiveness": price_score,
        "commute_convenience": commute_score,
        "location_environment": location_score,
        "complex_quality": quality_score,
        "complex_quality_detail": quality_detail,
    }
    max_total = sum(int(v) for v in config.get("weights", {}).values()) or 100
    total_score = min(
        price_score + commute_score + location_score + quality_score,
        max_total,
    )
    grade = classify_grade(total_score, config)

    result.update(
        {
            "status": "evaluated",
            "exclude_reason": [],
            "warnings": warnings,
            "price_score_mode": price_score_mode,
            "complex_meta": complex_meta,
            "is_master_registered": is_registered,
            "score_breakdown": breakdown,
            "total_score": total_score,
            "grade": grade,
        }
    )
    return result, unregistered_name


def score_all_items(
    items: List[Dict[str, Any]],
    config: Dict[str, Any],
    complex_master: Dict[str, Dict[str, Any]],
    reference_year: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    """전체 물건을 평가하여 (평가통과 리스트, 제외 리스트, 미등록 단지 목록)을 반환한다."""
    evaluated: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    unregistered_set: List[str] = []

    for item in items:
        scored, unregistered_name = score_item(
            item, config, complex_master, reference_year=reference_year
        )
        if unregistered_name and unregistered_name not in unregistered_set:
            unregistered_set.append(unregistered_name)

        if scored["status"] == "excluded":
            excluded.append(scored)
        else:
            evaluated.append(scored)

    if unregistered_set:
        logger.warning(
            "complex_master.json 미등록 단지 %d건 감지 (기본값 적용): %s",
            len(unregistered_set),
            ", ".join(unregistered_set),
        )

    def _sort_key(rec: Dict[str, Any]) -> Tuple[int, float]:
        dr = rec.get("discount_rate")
        dr_val = float(dr) if isinstance(dr, (int, float)) else -999.0
        return (int(rec.get("total_score", 0)), dr_val)

    evaluated.sort(key=_sort_key, reverse=True)
    return evaluated, excluded, unregistered_set
