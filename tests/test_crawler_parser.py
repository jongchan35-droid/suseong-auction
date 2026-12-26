from __future__ import annotations

from src.auction_loader import (
    CSV_COLUMNS,
    build_korean_record_from_cells,
    load_csv_auctions,
    normalize_korean_record_to_pipeline_item,
    parse_address_and_area,
    parse_case_no,
    parse_fail_count,
    parse_min_bid_and_ratio,
    parse_remarks,
    parse_sale_date,
    save_crawled_outputs,
)


def test_parse_case_no_handles_multiline_and_duplicate():
    assert parse_case_no("대구지방법원\n2024타경129115") == "2024타경129115"
    assert (
        parse_case_no("대구지방법원\n2026타경100875\n2026타경102902\n(중복)")
        == "2026타경100875"
    )


def test_parse_address_and_area_road_name_with_parentheses():
    raw = (
        "대구광역시 수성구 용학로 303 302동 15층 1509호 (지산동,지산타운)\n"
        "[집합건물 철근콘크리트조\n53.78㎡]"
    )
    parsed = parse_address_and_area(raw)
    assert parsed["dong"] == "지산동"
    assert parsed["complex_name"] == "지산타운"
    assert parsed["exclusive_area_m2"] == 53.78
    assert parsed["floor"] == 15


def test_parse_address_and_area_jibun_format():
    raw_1 = (
        "대구광역시 수성구 황금동 365 캐슬골드파크 1516동 17층1702호\n"
        "[집합건물 철근콘크리트조 84.97㎡]"
    )
    p1 = parse_address_and_area(raw_1)
    assert p1["dong"] == "황금동"
    assert p1["complex_name"] == "캐슬골드파크"
    assert p1["exclusive_area_m2"] == 84.97
    assert p1["floor"] == 17

    raw_2 = (
        "대구광역시 수성구 지산동 1270-1 지산보성맨션 105동 1층103호\n"
        "[집합건물 철근콘크리트조\n113.09㎡]"
    )
    p2 = parse_address_and_area(raw_2)
    assert p2["dong"] == "지산동"
    assert p2["complex_name"] == "지산보성맨션"
    assert p2["exclusive_area_m2"] == 113.09
    assert p2["floor"] == 1


def test_parse_price_ratio_fail_date_remarks():
    assert parse_min_bid_and_ratio("343,700,000\n(70%)", 491000000) == (343700000, 70)
    assert parse_min_bid_and_ratio("2,492,000\n(1%)", 180000000) == (2492000, 1)
    assert parse_fail_count("신건") == 0
    assert parse_fail_count("유찰 1회") == 1
    assert parse_fail_count("유찰 12회") == 12
    assert parse_sale_date("경매11계\n2027.01.08") == "2027-01-08"
    assert parse_remarks("") == "없음"
    assert parse_remarks("재매각,\n 매수보증금 20%.") == "재매각, 매수보증금 20%."


def test_build_save_and_reload_korean_csv(tmp_path):
    rec, floor = build_korean_record_from_cells(
        cell_case="대구지방법원\n2024타경129115",
        cell_address="대구광역시 수성구 용학로 303 302동 15층 1509호 (지산동,지산타운)\n[집합건물 철근콘크리트조\n53.78㎡]",
        cell_remarks="재매각, 매수보증금 20%.",
        cell_appraisal="180,000,000",
        cell_sale_date="경매3계\n2027.01.06",
        cell_min_bid="2,492,000\n(1%)",
        cell_status="유찰 12회",
    )
    assert list(rec.keys()) == CSV_COLUMNS
    assert floor == 15
    assert rec["사건번호"] == "2024타경129115"
    assert rec["법정동"] == "지산동"
    assert rec["단지명"] == "지산타운"
    assert rec["전용면적"] == 53.78
    assert rec["감정가"] == 180000000
    assert rec["최저매각가격"] == 2492000
    assert rec["감정가대비비율"] == 1
    assert rec["유찰횟수"] == 12
    assert rec["매각기일"] == "2027-01-06"
    assert rec["특이사항"] == "재매각, 매수보증금 20%."

    csv_path, json_path = save_crawled_outputs([rec], output_dir=tmp_path)
    assert csv_path.exists()
    assert json_path.exists()

    reloaded = load_csv_auctions(csv_path)
    assert len(reloaded) == 1
    assert reloaded[0]["case_no"] == "2024타경129115"
    assert reloaded[0]["dong"] == "지산동"
    assert reloaded[0]["complex_name"] == "지산타운"
    assert reloaded[0]["exclusive_area_m2"] == 53.78
    assert reloaded[0]["min_bid_price"] == 2492000
    assert "재매각" in reloaded[0]["notes"]

    # 지분매각 키워드 포함 시 sale_type 자동 분류 확인
    share_rec = dict(rec, 특이사항="지분매각(1/2)")
    share_item = normalize_korean_record_to_pipeline_item(share_rec)
    assert share_item["sale_type"] == "지분매각"
