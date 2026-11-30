from app.modules.evaluation import (align_blocks, align_document, align_pages, document_issues,
                                    evaluation_metrics, normalize, reference_issues, similarity,
                                    summarize_alignment)


def pairs_of(pairs):
    return [(pair["machine_index"], pair["reference_index"]) for pair in pairs]


def test_normalize_folds_width_case_punctuation_and_spacing():
    assert normalize("  ＰＲＥＳＳ\t the   Button。 ") == "press the button"


def test_similarity_is_symmetric_bounded_and_punctuation_insensitive():
    assert similarity("Press the button twice.", "Press the button twice.") == 1.0
    assert similarity("Press　the button，twice。", "Press the button, twice.") == 1.0
    assert similarity("", "") == 0.0
    assert similarity("", "anything") == 0.0
    assert similarity("OK", "OK") == 1.0
    assert similarity("OK", "No") == 0.0
    assert 0 < similarity("Press the button twice to open the tailgate.",
                          "Tap this key twice to open the tailgate.") < 1
    first, second = "Press the button twice.", "Tap this key twice."
    assert similarity(first, second) == similarity(second, first)


def test_identical_segments_align_one_to_one():
    blocks = ["Unlock vehicle", "Find car with smart key", "Lane keeping assist"]
    pairs = align_blocks(blocks, blocks)
    assert pairs_of(pairs) == [(0, 0), (1, 1), (2, 2)]
    assert all(pair["similarity"] == 1.0 for pair in pairs)


def test_different_wording_keeps_reading_order():
    machine = ["Press the button twice to open the tailgate.",
               "Hold for more than 2 seconds to close the windows."]
    reference = ["Tap this key twice to open the tailgate.",
                 "Press and hold for over 2 seconds to close all windows."]
    pairs = align_blocks(machine, reference)
    assert pairs_of(pairs) == [(0, 0), (1, 1)]
    assert all(0 < pair["similarity"] < 1 for pair in pairs)


def test_merged_machine_segment_leaves_reference_part_unmatched():
    machine = ["Press the unlock button to open the door and then start the engine."]
    reference = ["Press the unlock button to open the door.", "Then start the engine."]
    pairs = align_blocks(machine, reference)
    assert pairs_of(pairs) == [(0, 0), (None, 1)]


def test_missing_machine_segment_points_at_the_reference_gap():
    machine = ["Press the unlock button to open the door.",
               "The engine starts when the key is detected."]
    reference = ["Press the unlock button to open the door.",
                 "Hold the smart key near the dashboard for two seconds.",
                 "The engine starts when the key is detected."]
    pairs = align_blocks(machine, reference)
    assert pairs_of(pairs) == [(0, 0), (None, 1), (1, 2)]


def test_extra_machine_segment_is_unmatched():
    machine = ["Press the button.", "Insert the key and turn it.", "Release the button."]
    reference = ["Press the button.", "Release the button."]
    pairs = align_blocks(machine, reference)
    assert pairs_of(pairs) == [(0, 0), (1, None), (2, 1)]


def test_empty_pages_produce_no_pairs():
    assert align_blocks([], []) == []
    assert pairs_of(align_blocks([], ["Only reference"])) == [(None, 0)]
    assert pairs_of(align_blocks(["Only machine"], [])) == [(0, None)]


def test_pages_align_by_content_when_reference_pagination_is_shifted():
    machine = [["Welcome to the translation workspace."],
               ["A first look at your vehicle."],
               ["Vehicle exterior and interior."]]
    reference = [["Copyright statement and legal information."],
                 ["Welcome to the translation workspace."],
                 ["A first look at your vehicle."],
                 ["Vehicle exterior and interior."]]
    pairs = align_pages(machine, reference)
    assert pairs_of(pairs) == [(None, 0), (0, 1), (1, 2), (2, 3)]
    assert pairs[1]["similarity"] == 1.0


def test_unrelated_pages_stay_unmatched_and_extra_pages_become_gaps():
    machine = [["Kittens sleep in baskets."], ["Spark plugs ignite fuel."]]
    reference = [["Spark plugs ignite fuel."]]
    pairs = align_pages(machine, reference)
    assert pairs_of(pairs) == [(0, None), (1, 0)]


def test_blank_pages_do_not_pair_with_blank_pages():
    assert pairs_of(align_pages([[]], [[]])) == [(None, 0), (0, None)]


def test_document_alignment_matches_paragraphs_across_reference_page_boundaries():
    machine = ["Unlock the vehicle.", "Start the engine with the smart key.",
               "Adjust the mirrors.", "Check the tire pressure."]
    reference = ["Unlock the vehicle.", "Start the engine with the smart key.",
                 "Adjust the mirrors.", "Check the tire pressure."]
    pairs = align_document(machine, reference, [0, 0, 0, 1], [0, 1, 1, 1], {0: 0, 1: 1})
    assert pairs_of(pairs) == [(0, 0), (1, 1), (2, 2), (3, 3)]
    assert pairs[1]["similarity"] == 1.0


def test_document_alignment_stays_inside_the_mapped_page_window():
    machine = ["Unlock the vehicle."]
    reference = ["", "", "", "Unlock the vehicle."]
    pairs = align_document(machine, reference, [0], [0, 1, 2, 3], {0: 0})
    assert set(pairs_of(pairs)) == {(0, None), (None, 0), (None, 1), (None, 2), (None, 3)}
    assert all(machine_index is None or reference_index is None
               for machine_index, reference_index in pairs_of(pairs))


def test_document_alignment_keeps_reading_order_with_merged_blocks():
    machine = ["Press the unlock button to open the door and then start the engine.",
               "Shift into drive."]
    reference = ["Press the unlock button to open the door.", "Then start the engine.",
                 "Shift into drive."]
    pairs = align_document(machine, reference, [0, 0], [0, 1, 1], {0: 0})
    assert pairs_of(pairs) == [(0, 0), (None, 1), (1, 2)]


def test_document_issues_report_cross_page_matches_with_global_ids():
    machine = [{"page": 1, "block_index": 0,
                "block": {"source": "短按此键2次", "text": "Tap this key twice."}}]
    reference = [{"page": 2, "block_index": 0, "block": {"source": "Press the button twice."}}]
    pairs = align_document([machine[0]["block"]["text"]], [reference[0]["block"]["source"]],
                           [0], [1], {0: 0})
    issues = document_issues(machine, reference, pairs)
    assert [(issue["id"], issue["page"], issue["reference_page"], issue["segment"])
            for issue in issues] == [("ref-1-m0-diff", 1, 2, 0)]
    assert issues[0]["type"] == "参考差异"


def test_document_issues_attach_reference_only_paragraph_to_nearest_machine_page():
    machine = [{"page": 3, "block_index": 1, "block": {"source": "车辆解锁", "text": "Unlock vehicle"}},
               {"page": 4, "block_index": 0, "block": {"source": "启动发动机", "text": "Start the engine"}}]
    reference = [{"page": 3, "block_index": 0, "block": {"source": "Unlock vehicle"}},
                 {"page": 4, "block_index": 0,
                  "block": {"source": "Hold the smart key near the dashboard for two seconds."}},
                 {"page": 4, "block_index": 1, "block": {"source": "Start the engine"}}]
    pairs = [{"machine_index": 0, "reference_index": 0, "similarity": 1.0},
             {"machine_index": None, "reference_index": 1, "similarity": 0.0},
             {"machine_index": 1, "reference_index": 2, "similarity": 1.0}]
    issues = document_issues(machine, reference, pairs)
    assert [(issue["id"], issue["page"], issue["reference_page"], issue["segment"])
            for issue in issues] == [("ref-3-r1-missing", 3, 4, None)]
    assert issues[0]["type"] == "未对齐"


def test_document_issues_skip_reference_only_pages_outside_scope():
    machine = [{"page": 3, "block_index": 0, "block": {"source": "车辆解锁", "text": "Unlock vehicle"}}]
    reference = [{"page": 3, "block_index": 0, "block": {"source": "Unlock vehicle"}},
                 {"page": 4, "block_index": 0, "block": {"source": "Copyright notice."}}]
    pairs = [{"machine_index": 0, "reference_index": 0, "similarity": 1.0},
             {"machine_index": None, "reference_index": 1, "similarity": 0.0}]
    assert document_issues(machine, reference, pairs, reference_scope={2}) == []


def test_summary_counts_coverage_and_mean_similarity():
    machine = ["Press the unlock button to open the door.",
               "The engine starts when the key is detected."]
    reference = ["Press the unlock button to open the door.",
                 "Hold the smart key near the dashboard for two seconds.",
                 "The engine starts when the key is detected."]
    summary = summarize_alignment(align_blocks(machine, reference))
    assert summary == {
        "machine_segments": 2, "reference_segments": 3, "matched": 2,
        "unmatched_machine": 0, "unmatched_reference": 1,
        "coverage": 100.0, "similarity": 100.0,
    }


def test_summary_of_empty_page_is_zeroed():
    assert summarize_alignment([]) == {
        "machine_segments": 0, "reference_segments": 0, "matched": 0,
        "unmatched_machine": 0, "unmatched_reference": 0,
        "coverage": 0.0, "similarity": 0.0,
    }


def issue_for(machine_blocks, reference_blocks, page=1):
    pairs = align_blocks([block["text"] for block in machine_blocks],
                         [block["source"] for block in reference_blocks])
    return reference_issues(page, machine_blocks, reference_blocks, pairs)


def test_identical_translation_has_no_review_candidate():
    blocks = [{"source": "欢迎来到翻译工作台。", "text": "Welcome to the translation workspace."}]
    reference = [{"source": "Welcome to the translation workspace."}]
    assert issue_for(blocks, reference) == []


def test_different_wording_is_only_a_review_candidate():
    blocks = [{"source": "短按此键2次", "text": "Tap this key twice."}]
    reference = [{"source": "Press the button twice."}]
    issues = issue_for(blocks, reference, page=3)
    assert len(issues) == 1 and issues[0]["id"] == "ref-3-m0-diff"
    assert issues[0]["type"] == "参考差异" and issues[0]["severity"] == "待复核"
    assert issues[0]["page"] == 3
    assert issues[0]["source"] == "短按此键2次"
    assert issues[0]["machine"] == "Tap this key twice."
    assert issues[0]["human"] == "Press the button twice."


def test_suspiciously_short_translation_is_flagged_as_omission():
    blocks = [{"source": "长按2秒", "text": "Press."}]
    reference = [{"source": "Press and hold the button for two seconds."}]
    issues = issue_for(blocks, reference)
    assert [issue["type"] for issue in issues] == ["可能漏译"]
    assert issues[0]["id"] == "ref-1-m0-short"


def test_suspiciously_long_translation_is_flagged_as_addition():
    blocks = [{"source": "长按2秒", "text": "Press and hold the button for two seconds to close all windows."}]
    reference = [{"source": "Hold for 2s."}]
    issues = issue_for(blocks, reference)
    assert [issue["type"] for issue in issues] == ["可能多译"]
    assert issues[0]["id"] == "ref-1-m0-long"


def test_unmatched_reference_segment_is_flagged():
    blocks = [{"source": "车辆解锁", "text": "Unlock vehicle"}]
    reference = [{"source": "Unlock vehicle"},
                 {"source": "Hold the smart key near the dashboard for two seconds."}]
    issues = issue_for(blocks, reference)
    assert [issue["type"] for issue in issues] == ["未对齐"]
    assert issues[0]["id"] == "ref-1-r1-missing"
    assert issues[0]["machine"] == "" and issues[0]["human"].startswith("Hold the smart key")


def test_unmatched_machine_segment_is_flagged():
    blocks = [{"source": "车辆解锁", "text": "Unlock vehicle"},
              {"source": "插入钥匙并转动", "text": "Insert the key and turn it."}]
    reference = [{"source": "Unlock vehicle"}]
    issues = issue_for(blocks, reference)
    assert [issue["type"] for issue in issues] == ["未对齐"]
    assert issues[0]["id"] == "ref-1-m1-extra"
    assert issues[0]["source"] == "插入钥匙并转动" and issues[0]["human"] == ""


def test_metrics_count_confirmed_segments_once_and_ignore_pending():
    evaluation = {
        "pages": [{"page": 1, "matched": 3, "segment_lengths": [10, 20, 30]}],
        "issues": [
            {"id": "ref-1-m0-diff", "page": 1, "segment": 0, "type": "参考差异"},
            {"id": "quality-0-0-0", "page": 1, "segment": 0, "type": "术语"},
            {"id": "ref-1-m1-short", "page": 1, "segment": 1, "type": "可能漏译"},
            {"id": "ref-1-r2-missing", "page": 1, "segment": None, "type": "未对齐"},
            {"id": "output-0-2", "page": 1, "segment": 2, "type": "译文"},
        ],
        "reviews": {"ref-1-m0-diff": "确认问题", "quality-0-0-0": "确认问题",
                    "ref-1-m1-short": "忽略", "ref-1-r2-missing": "确认问题"},
    }
    metrics = evaluation_metrics(evaluation)
    assert metrics["total_segments"] == 3 and metrics["aligned_segments"] == 3
    assert metrics["unaligned_segments"] == 0 and metrics["problem_segments"] == 2
    assert metrics["confirmed"] == 4 and metrics["ignored"] == 1 and metrics["pending"] == 0
    assert metrics["provisional"] is False and metrics["accuracy"] == 33.3
    assert metrics["accuracy_upper"] == 33.3 and metrics["review_coverage"] == 100.0
    assert metrics["score"] == 97 and metrics["score_min"] == 97
    assert metrics["score_breakdown"] == {"S1": 1, "S2": 2, "S3": 0}


def test_metrics_count_unaligned_segments_as_problems():
    evaluation = {
        "pages": [{"page": 1, "machine_segments": 4, "matched": 3, "unmatched_machine": 1,
                   "segment_lengths": [10, 10, 10, 10]}],
        "unaligned_segments": [[1, 3]],
        "issues": [{"id": "ref-1-m0-diff", "page": 1, "segment": 0, "type": "参考差异"}],
        "reviews": {"ref-1-m0-diff": "确认问题"},
    }
    metrics = evaluation_metrics(evaluation)
    assert metrics["total_segments"] == 4 and metrics["unaligned_segments"] == 1
    assert metrics["problem_segments"] == 2 and metrics["accuracy"] == 50.0
    assert metrics["pending"] == 1 and metrics["provisional"] is True
    assert metrics["accuracy_upper"] == 75.0
    assert metrics["accuracy_segments"] == 50.0 and metrics["accuracy_segments_upper"] == 75.0
    assert metrics["score"] == 99 and metrics["score_min"] == 99


def test_metrics_are_provisional_while_candidates_are_pending():
    evaluation = {
        "pages": [{"page": 1, "machine_segments": 2, "matched": 2, "unmatched_machine": 0,
                   "segment_lengths": [10, 10]}],
        "unaligned_segments": [],
        "issues": [{"id": "ref-1-m0-diff", "page": 1, "segment": 0, "type": "参考差异"}],
        "reviews": {},
    }
    metrics = evaluation_metrics(evaluation)
    assert metrics["pending"] == 1 and metrics["provisional"] is True
    assert metrics["accuracy"] == 50.0 and metrics["accuracy_upper"] == 100.0
    assert metrics["accuracy_status"] == "provisional" and metrics["accuracy_final"] is False
    assert metrics["score"] == 100 and metrics["score_min"] == 100


def test_metrics_stay_provisional_when_candidates_are_truncated():
    evaluation = {
        "pages": [{"machine_segments": 2, "matched": 2, "unmatched_machine": 0}],
        "unaligned_segments": [],
        "issues": [], "reviews": {}, "issues_truncated": 10,
    }
    assert evaluation_metrics(evaluation)["provisional"] is True


def test_incomplete_semantic_review_keeps_reference_rates_provisional():
    metrics = evaluation_metrics({
        "reference_id": "reference-1",
        "pages": [{"page": 1, "machine_segments": 1, "matched": 1,
                   "segment_lengths": [12]}],
        "unaligned_segments": [], "issues": [], "reviews": {},
        "semantic_review": {"status": "partial", "candidate_pages": 2,
                            "reviewed_pages": 1, "failed_pages": 1},
    })
    assert metrics["accuracy"] == 100.0 and metrics["accuracy_segments"] == 100.0
    assert metrics["candidate_set_complete"] is False
    assert metrics["accuracy_upper"] is None and metrics["accuracy_segments_upper"] is None
    assert metrics["accuracy_status"] == "provisional" and metrics["accuracy_final"] is False


def test_metrics_parse_legacy_issue_ids_without_segment():
    evaluation = {
        "pages": [{"page": 1, "matched": 2, "segment_lengths": [10, 10]}],
        "issues": [{"id": "quality-0-1-0", "page": 1, "type": "术语"},
                   {"id": "output-0-0", "page": 1, "type": "译文"}],
        "reviews": {"quality-0-1-0": "确认问题"},
    }
    metrics = evaluation_metrics(evaluation)
    assert metrics["problem_segments"] == 2 and metrics["accuracy"] == 0.0


def test_metrics_without_alignment_have_no_accuracy():
    metrics = evaluation_metrics({"pages": [], "issues": [], "reviews": {}})
    assert metrics["accuracy"] is None and metrics["aligned_segments"] == 0


def test_metrics_character_weighting_counts_pending_content():
    evaluation = {
        "pages": [{"page": 1, "machine_segments": 2, "matched": 2, "unmatched_machine": 0,
                   "segment_lengths": [10, 90]}],
        "unaligned_segments": [],
        "issues": [{"id": "ref-1-m0-diff", "page": 1, "segment": 0, "type": "参考差异"}],
        "reviews": {},
    }
    metrics = evaluation_metrics(evaluation)
    assert metrics["accuracy"] == 90.0 and metrics["accuracy_upper"] == 100.0
    assert metrics["accuracy_segments"] == 50.0
    assert metrics["accuracy_chars"] == 90.0 and metrics["accuracy_chars_upper"] == 100.0
    assert metrics["review_coverage"] == 0.0 and metrics["pending_segments"] == 1
    evaluation["reviews"] = {"ref-1-m0-diff": "忽略"}
    metrics = evaluation_metrics(evaluation)
    assert metrics["accuracy"] == 100.0 and metrics["accuracy_chars"] == 100.0
    assert metrics["review_coverage"] == 100.0 and metrics["accuracy_final"] is True
    assert metrics["component_metrics"]["candidate_confirmation_rate"]["by_type"] == [
        {"type": "参考差异", "confirmed": 0, "ignored": 1, "decided": 1, "rate": 0.0}]


def test_metrics_confirmed_missing_paragraph_joins_the_denominator():
    evaluation = {
        "pages": [{"page": 1, "machine_segments": 2, "matched": 2, "unmatched_machine": 0,
                   "segment_lengths": [10, 20]}],
        "unaligned_segments": [],
        "issues": [{"id": "ref-2-r0-missing", "page": 2, "segment": None, "type": "未对齐",
                    "machine": "", "human": "Missing", "human_chars": 7}],
        "reviews": {"ref-2-r0-missing": "确认问题"},
    }
    metrics = evaluation_metrics(evaluation)
    assert metrics["missing_segments"] == 1 and metrics["problem_segments"] == 1
    assert metrics["total_segments"] == 3 and metrics["machine_segments"] == 2
    assert metrics["accuracy"] == 81.1 and metrics["accuracy_segments"] == 66.7
    assert metrics["accuracy_chars"] == 81.1
    assert metrics["score"] == 99


def test_pending_reference_only_candidate_is_excluded_from_upper_rate_until_confirmed():
    evaluation = {
        "reference_id": "reference-1",
        "pages": [{"page": 1, "machine_segments": 2, "matched": 2,
                   "segment_lengths": [10, 10]}],
        "unaligned_segments": [],
        "issues": [{"id": "ref-2-r0-missing", "page": 1, "segment": None,
                    "type": "未对齐", "machine": "", "human": "Missing", "human_chars": 7}],
        "reviews": {},
    }
    metrics = evaluation_metrics(evaluation)
    assert metrics["accuracy"] == 74.1 and metrics["accuracy_upper"] == 100.0
    assert metrics["total_segments"] == 3 and metrics["accuracy_segments"] == 66.7
    assert metrics["accuracy_segments_upper"] == 100.0
    assert metrics["pending_missing"] == 1 and metrics["missing_segments"] == 1
    evaluation["reviews"] = {"ref-2-r0-missing": "确认问题"}
    metrics = evaluation_metrics(evaluation)
    assert metrics["accuracy"] == metrics["accuracy_upper"] == 74.1
    assert metrics["accuracy_segments"] == metrics["accuracy_segments_upper"] == 66.7
    assert metrics["accuracy_status"] == "final" and metrics["accuracy_final"] is True
    rates = metrics["component_metrics"]["candidate_confirmation_rate"]["by_type"]
    assert rates == [{"type": "未对齐", "confirmed": 1, "ignored": 0, "decided": 1, "rate": 100.0}]


def test_accuracy_is_na_without_reference_or_complete_character_denominator():
    no_reference = evaluation_metrics({
        "reference_id": None,
        "pages": [{"machine_segments": 1, "matched": 1, "segment_lengths": [5]}],
        "unaligned_segments": [], "issues": [], "reviews": {},
    })
    assert no_reference["accuracy"] is None and no_reference["accuracy_segments"] is None
    assert no_reference["accuracy_upper"] is None
    assert no_reference["accuracy_status"] == "no_reference"
    assert no_reference["accuracy_final"] is False

    incomplete = evaluation_metrics({
        "reference_id": "reference-1",
        "pages": [{"machine_segments": 2, "matched": 2, "segment_lengths": [5]}],
        "unaligned_segments": [], "issues": [], "reviews": {},
    })
    assert incomplete["accuracy"] is None and incomplete["accuracy_upper"] is None
    assert incomplete["accuracy_status"] == "unavailable"
    assert incomplete["accuracy_unavailable_reason"] == "character_denominator_unavailable"
    assert incomplete["accuracy_segments"] == 100.0


def test_truncated_candidates_have_no_candidate_upper_rate():
    metrics = evaluation_metrics({
        "reference_id": "reference-1",
        "pages": [{"machine_segments": 1, "matched": 1, "segment_lengths": [5]}],
        "unaligned_segments": [], "issues": [], "reviews": {}, "issues_truncated": 1,
    })
    assert metrics["accuracy"] == 100.0 and metrics["accuracy_upper"] is None
    assert metrics["provisional"] is True and metrics["accuracy_final"] is False


def test_empty_character_denominator_does_not_fall_back_to_segment_rate():
    metrics = evaluation_metrics({
        "reference_id": "reference-1",
        "pages": [{"machine_segments": 1, "matched": 1, "segment_lengths": [0]}],
        "unaligned_segments": [], "issues": [], "reviews": {},
    })
    assert metrics["accuracy"] is None and metrics["accuracy_upper"] is None
    assert metrics["accuracy_segments"] == 100.0


def test_review_coverage_includes_candidates_hidden_by_the_display_limit():
    evaluation = {
        "pages": [{"page": 1, "machine_segments": 2, "matched": 2, "unmatched_machine": 0,
                   "segment_lengths": [10, 10]}],
        "unaligned_segments": [],
        "issues": [{"id": "ref-1-m0-diff", "page": 1, "segment": 0, "type": "参考差异"}],
        "reviews": {},
        "review_unit_total": 10,
        "issues_truncated": 9,
    }
    metrics = evaluation_metrics(evaluation)
    assert metrics["review_coverage"] == 0.0 and metrics["provisional"] is True
    evaluation["reviews"] = {"ref-1-m0-diff": "忽略"}
    metrics = evaluation_metrics(evaluation)
    assert metrics["review_coverage"] == 10.0 and metrics["provisional"] is True


def test_metrics_dedupe_segment_and_keep_numeric_findings_pending():
    evaluation = {
        "pages": [{"page": 1, "machine_segments": 1, "matched": 1, "unmatched_machine": 0,
                   "segment_lengths": [10]}],
        "unaligned_segments": [],
        "issues": [
            {"id": "numeric-1-0", "page": 1, "segment": 0, "type": "数字单位"},
            {"id": "ref-1-m0-diff", "page": 1, "segment": 0, "type": "参考差异"},
        ],
        "reviews": {"ref-1-m0-diff": "确认问题"},
    }
    metrics = evaluation_metrics(evaluation)
    assert metrics["confirmed"] == 1 and metrics["pending"] == 1
    assert metrics["score_breakdown"] == {"S1": 1, "S2": 0, "S3": 0}
    assert metrics["score"] == 99 and metrics["score_min"] == 99
    assert metrics["review_coverage"] == 0.0 and metrics["accuracy"] == 0.0


def test_final_accuracy_is_character_weighted_and_score_counts_s1_s2():
    evaluation = {
        "pages": [{"page": 1, "machine_segments": 5, "matched": 5,
                   "segment_lengths": [10, 20, 30, 40, 100]}],
        "unaligned_segments": [],
        "issues": [
            {"id": "numeric-1-0", "page": 1, "segment": 0, "type": "数字单位"},
            {"id": "quality-1-2-0", "page": 1, "segment": 2, "type": "术语"},
            {"id": "ref-1-m3-diff", "page": 1, "segment": 3, "type": "参考差异"},
        ],
        "reviews": {},
    }
    metrics = evaluation_metrics(evaluation)
    # Every 4-layer finding counts, including pending ones.
    assert metrics["problem_segments"] == 3
    assert metrics["total_chars"] == 200 and metrics["problem_chars"] == 80
    assert metrics["accuracy"] == 60.0 and metrics["accuracy_segments"] == 40.0
    assert metrics["score"] == 98
    assert metrics["score_breakdown"] == {"S1": 1, "S2": 1, "S3": 1}
    assert [(item["level"], item["page"], item["segment"]) for item in metrics["problems"]] == [
        ("S1", 1, 0), ("S2", 1, 2), ("S3", 1, 3)]
