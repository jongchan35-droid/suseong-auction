from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

import pytest

from src.auction_loader import load_csv_auctions, load_dummy_auctions
from src.main import run_pipeline
from src.matcher import match_auction_to_trades
from src.molit_api import build_molit_request_url, parse_molit_xml
from src.scorer import (
    classify_grade,
    evaluate_hard_filters,
    evaluate_warnings,
    load_json_config,
    score_all_items,
    score_commute_convenience,
    score_discount_rate,
    score_item,
    score_price_attractiveness,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def scoring_config():
    return load_json_config(PROJECT_ROOT / "config" / "scoring_config.json")


@pytest.fixture()
def complex_master():
    return load_json_config(PROJECT_ROOT / "config" / "complex_master.json")


@pytest.fixture()
def alias_map():
    return load_json_config(PROJECT_ROOT / "config" / "alias_map.json")


class TestHardFilters:
    def test_valid_apartment_passes(self, scoring_config):
        item = {
            "property_type": "아파트",
            "exclusive_area_m2": 59.0,
            "sale_type": "일반매각",
            "special_rights": [],
        }
        assert evaluate_hard_filters(item, scoring_config) == []

    def test_excludes_share_sale(self, scoring_config, complex_master):
        item = {
            "case_no": "2026타경90001",
            "dong": "범어동",
            "complex_name": "힐스테이트범어",
            "property_type": "아파트",
            "exclusive_area_m2": 84.9,
            "sale_type": "지분매각",
            "special_rights": [],
            "discount_rate": 35.0,
            "fail_count": 2,
        }
        scored, _ = score_item(item, scoring_config, complex_master)
        assert scored["status"] == "excluded"
        assert any("지분매각" in reason for reason in scored["exclude_reason"])
        assert scored["total_score"] is None
        assert scored["grade"] is None

    def test_excludes_small_and_oversized_area(self, scoring_config):
        small_item = {
            "property_type": "아파트",
            "exclusive_area_m2": 58.99,
            "sale_type": "일반매각",
            "special_rights": [],
        }
        large_item = {
            "property_type": "아파트",
            "exclusive_area_m2": 135.01,
            "sale_type": "일반매각",
            "special_rights": [],
        }
        small_reasons = evaluate_hard_filters(small_item, scoring_config)
        large_reasons = evaluate_hard_filters(large_item, scoring_config)
        assert len(small_reasons) == 1 and "59.0㎡ 미만" in small_reasons[0]
        assert len(large_reasons) == 1 and "135.0㎡ 초과" in large_reasons[0]

    def test_excludes_hard_keywords_and_records_warnings(self, scoring_config):
        item = {
            "property_type": "아파트",
            "exclusive_area_m2": 45.0,
            "sale_type": "지분매각",
            "special_rights": ["유치권", "선순위임차인"],
        }
        reasons = evaluate_hard_filters(item, scoring_config)
        warnings = evaluate_warnings(item, scoring_config)
        assert any("59.0㎡ 미만" in r for r in reasons)
        assert any("지분매각" in r and "유치권" in r for r in reasons)
        assert warnings == ["선순위임차인"]


class TestDiscountRateScoring:
    @pytest.mark.parametrize(
        ("rate", "expected_score"),
        [
            (35.0, 35),
            (25.0, 35),
            (24.99, 28),
            (20.0, 28),
            (19.99, 20),
            (15.0, 20),
            (14.99, 12),
            (10.0, 12),
            (9.99, 5),
            (0.0, 5),
            (-1.0, 0),
            ("N/A", 0),
            (None, 0),
        ],
    )
    def test_discount_rate_brackets(self, scoring_config, rate, expected_score):
        assert score_discount_rate(rate, scoring_config) == expected_score

    def test_appraisal_fallback_when_market_price_is_na(self, scoring_config):
        score, mode = score_price_attractiveness(
            discount_rate="N/A",
            config=scoring_config,
            appraisal_price=1000000000,
            min_bid_price=650000000,
        )
        assert mode == "appraisal_fallback"
        assert score == 15


class TestGradeClassification:
    @pytest.mark.parametrize(
        ("score", "expected_grade"),
        [
            (100, "S"),
            (80, "S"),
            (79, "A"),
            (70, "A"),
            (69, "B"),
            (55, "B"),
            (54, "C"),
            (0, "C"),
        ],
    )
    def test_grade_boundaries(self, scoring_config, score, expected_grade):
        assert classify_grade(score, scoring_config) == expected_grade


class TestComplexMasterAndScoring:
    def test_commute_override_takes_precedence_over_dong_tier(self, scoring_config):
        meta = {"commute_score_override": 23}
        assert score_commute_convenience("두산동", meta, scoring_config) == 23

    def test_commute_uses_dong_tier_when_no_override(self, scoring_config):
        assert score_commute_convenience("신매동", None, scoring_config) == 25
        assert score_commute_convenience("범어동", None, scoring_config) == 18
        assert score_commute_convenience("지산동", None, scoring_config) == 12

    def test_unregistered_complex_logs_warning_and_uses_default(
        self, scoring_config, complex_master, caplog
    ):
        items = [
            {
                "case_no": "2026타경99999",
                "dong": "지산동",
                "complex_name": "미등록테스트단지",
                "resolved_complex_name": "미등록테스트단지",
                "matched_complex_name": "미등록테스트단지",
                "property_type": "아파트",
                "exclusive_area_m2": 84.5,
                "appraisal_price": 500000000,
                "min_bid_price": 400000000,
                "sale_type": "일반매각",
                "special_rights": [],
                "discount_rate": 20.0,
                "fail_count": 1,
            }
        ]
        with caplog.at_level(logging.WARNING):
            evaluated, excluded, unregistered = score_all_items(
                items, scoring_config, complex_master, reference_year=2026
            )

        assert len(excluded) == 0
        assert len(evaluated) == 1
        assert unregistered == ["미등록테스트단지"]
        assert evaluated[0]["is_master_registered"] is False
        # 가격28 + 통근(지산동 tier_3)12 + 입지(지산동 tier_2)7 + 품질(미등록 5+4)9 = 56점 (B등급)
        assert evaluated[0]["total_score"] == 56
        assert evaluated[0]["grade"] == "B"
        assert "미등록테스트단지" in caplog.text


class TestMolitAndMatcher:
    def test_build_molit_url_prevents_double_encoding(self):
        decoding_key = "abc+def/ghi=="
        already_encoded_key = "abc%2Bdef%2Fghi%3D%3D"

        url_from_decoded = build_molit_request_url(decoding_key, "27260", "202612")
        url_from_encoded = build_molit_request_url(already_encoded_key, "27260", "202612")

        assert url_from_decoded == url_from_encoded
        assert "%25" not in url_from_decoded
        assert "serviceKey=abc%2Bdef%2Fghi%3D%3D" in url_from_decoded

    def test_parse_molit_xml_filters_canceled_and_direct_deals(self):
        sample_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <response>
          <header><resultCode>000</resultCode><resultMsg>OK</resultMsg></header>
          <body>
            <totalCount>3</totalCount>
            <items>
              <item>
                <umdNm>범어동</umdNm>
                <aptNm>유림노르웨이숲</aptNm>
                <excluUseAr>84.89</excluUseAr>
                <floor>15</floor>
                <dealAmount>84,000</dealAmount>
                <dealYear>2026</dealYear><dealMonth>12</dealMonth><dealDay>5</dealDay>
                <dealingGbn>중개거래</dealingGbn>
                <cdealDay> </cdealDay>
              </item>
              <item>
                <umdNm>범어동</umdNm>
                <aptNm>유림노르웨이숲</aptNm>
                <excluUseAr>84.89</excluUseAr>
                <floor>10</floor>
                <dealAmount>81,000</dealAmount>
                <dealYear>2026</dealYear><dealMonth>12</dealMonth><dealDay>6</dealDay>
                <dealingGbn>중개거래</dealingGbn>
                <cdealDay>26.12.10</cdealDay>
              </item>
              <item>
                <umdNm>범어동</umdNm>
                <aptNm>유림노르웨이숲</aptNm>
                <excluUseAr>84.89</excluUseAr>
                <floor>7</floor>
                <dealAmount>75,000</dealAmount>
                <dealYear>2026</dealYear><dealMonth>12</dealMonth><dealDay>8</dealDay>
                <dealingGbn>직거래</dealingGbn>
                <cdealDay></cdealDay>
              </item>
            </items>
          </body>
        </response>
        """
        trades, total_count = parse_molit_xml(sample_xml, "27260", "202612")
        assert total_count == 3
        assert len(trades) == 1
        assert trades[0]["deal_price"] == 840000000
        assert trades[0]["deal_date"] == "2026-12-05"

    def test_matcher_expands_to_6_months_and_limits_evidence_to_3(self, alias_map, scoring_config):
        auction = {
            "case_no": "2026타경55555",
            "dong": "범어동",
            "complex_name": "범어 센트럴 푸르지오",
            "exclusive_area_m2": 84.9,
            "min_bid_price": 800000000,
        }
        trades = [
            {
                "dong": "범어동",
                "complex_name": "범어센트럴푸르지오",
                "exclusive_area_m2": 84.95,
                "floor": 18,
                "deal_price": 1040000000,
                "deal_date": "2026-11-20",
            },
            {
                "dong": "범어동",
                "complex_name": "범어센트럴푸르지오",
                "exclusive_area_m2": 84.85,
                "floor": 12,
                "deal_price": 1000000000,
                "deal_date": "2026-08-15",
            },
            {
                "dong": "범어동",
                "complex_name": "범어센트럴푸르지오",
                "exclusive_area_m2": 84.90,
                "floor": 9,
                "deal_price": 1020000000,
                "deal_date": "2026-07-25",
            },
            {
                "dong": "범어동",
                "complex_name": "범어센트럴푸르지오",
                "exclusive_area_m2": 84.92,
                "floor": 6,
                "deal_price": 980000000,
                "deal_date": "2026-07-05",
            },
            {
                "dong": "범어동",
                "complex_name": "범어센트럴푸르지오",
                "exclusive_area_m2": 87.0,
                "floor": 20,
                "deal_price": 1200000000,
                "deal_date": "2026-12-01",
            },
        ]
        matched = match_auction_to_trades(
            auction_item=auction,
            trades=trades,
            alias_map=alias_map,
            matching_config=scoring_config.get("matching"),
            reference_date=date(2026, 12, 26),
        )
        assert matched["alias_applied"] is True
        assert matched["price_basis"] == "6m_median"
        assert matched["reference_price"] == 1010000000
        assert matched["discount_rate"] == 20.79
        assert len(matched["recent_trades"]) == 3


class TestPipelineEndToEnd:
    def test_dummy_and_csv_loaders(self):
        dummy = load_dummy_auctions()
        assert len(dummy) == 10
        csv_items = load_csv_auctions(PROJECT_ROOT / "data" / "weekly_auctions_sample.csv")
        assert len(csv_items) == 10

    def test_live_cache_csv_pipeline_generates_valid_report(self, tmp_path):
        output_file = tmp_path / "weekly_report_live.json"
        report = run_pipeline(
            source="csv",
            csv_path=PROJECT_ROOT / "data" / "weekly_auctions_sample.csv",
            output_path=output_file,
            offline=True,
            cache_dir=PROJECT_ROOT / "data" / "cache_live",
            reference_date=date(2026, 12, 26),
            project_root=PROJECT_ROOT,
        )
        assert output_file.exists()
        assert set(report.keys()) == {
            "generated_at",
            "summary",
            "top5_candidates",
            "all_items",
            "excluded_items",
        }
        assert report["summary"]["total_count"] == 10
        assert report["summary"]["excluded_count"] == 3
        assert report["summary"]["evaluated_count"] == 7
        assert len(report["top5_candidates"]) == 5
        assert "e편한세상범어" in report["summary"]["unregistered_complexes"]
