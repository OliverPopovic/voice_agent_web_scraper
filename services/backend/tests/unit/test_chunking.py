from app.services.chunking import ChunkingParams, chunk_page, make_prefix, parse_blocks
from app.services.tokens import count_tokens

PARAMS = ChunkingParams()
SOURCE = "Northbridge Dental"

SENTENCES = [
    "Clinical records for adults are retained for eleven years after the last treatment.",
    "This allows us to answer questions about past treatment and to support continuity of care.",
    "X-ray images are retained for the same period as the clinical record to which they belong.",
    "Consent forms are kept together with any later note that records a withdrawal of consent.",
    "Records of complaints are kept for ten years after the complaint is closed.",
    "Website technical logs are kept for ninety days and are then deleted automatically.",
]


def long_prose(paragraphs: int = 12) -> str:
    return "\n".join(" ".join(SENTENCES[(i + j) % len(SENTENCES)] for j in range(5)) for i in range(paragraphs))


def all_chunks(parents):
    return [chunk for parent in parents for chunk in parent.chunks]


def test_prefix_inclusive_token_bound_and_counts_are_exact():
    markdown = "# Privacy policy\n## How we retain information\n" + long_prose(20)
    chunks = all_chunks(chunk_page(markdown, source_name=SOURCE, page_title="Privacy policy"))
    assert len(chunks) > 3
    for chunk in chunks:
        assert chunk.token_count == count_tokens(chunk.contextualized_text)
        assert chunk.token_count <= PARAMS.max_tokens
        assert chunk.contextualized_text == f"{chunk.prefix}\n\n{chunk.raw_text}"
        assert chunk.prefix == "Northbridge Dental > Privacy policy > How we retain information"


def test_long_prose_gets_bounded_sentence_overlap():
    markdown = "# Policy\n" + long_prose(20)
    chunks = all_chunks(chunk_page(markdown, source_name=SOURCE, page_title=None))
    overlapping = [c for c in chunks if "overlap" in c.flags]
    assert overlapping
    for previous, current in zip(chunks, chunks[1:]):
        if "overlap" not in current.flags:
            continue
        first_line = current.raw_text.split("\n")[0]
        assert count_tokens(first_line) <= PARAMS.overlap_tokens
        assert first_line in previous.raw_text  # overlap repeats the previous chunk's closing sentence(s)


def test_chunks_never_span_headings_and_no_overlap_across_them():
    markdown = "# Hours\n## Central branch\nSaturday 09:00–13:00.\n## Riverside branch\nWeekends closed."
    chunks = all_chunks(chunk_page(markdown, source_name=SOURCE, page_title=None))
    assert [c.raw_text for c in chunks] == ["Saturday 09:00–13:00.", "Weekends closed."]
    assert chunks[0].prefix.endswith("Central branch") and chunks[1].prefix.endswith("Riverside branch")
    assert all("overlap" not in c.flags for c in chunks)


def test_short_facts_survive_with_context():
    markdown = "# Opening hours\n## Central branch\n  * Sunday: closed\n"
    (chunk,) = all_chunks(chunk_page(markdown, source_name=SOURCE, page_title="Opening hours"))
    assert chunk.contextualized_text == "Northbridge Dental > Opening hours > Central branch\n\n* Sunday: closed"


def test_faq_question_stays_with_answer_even_when_split():
    answer = long_prose(6)
    markdown = f"# FAQ\n### What should I do if I feel anxious?\n{answer}\n### Is there parking?\nYes, at Riverside."
    chunks = all_chunks(chunk_page(markdown, source_name=SOURCE, page_title=None))
    anxious = [c for c in chunks if "anxious" in c.prefix]
    assert len(anxious) > 1  # answer was split...
    assert all(c.prefix.endswith("What should I do if I feel anxious?") for c in anxious)  # ...question repeated
    parking = [c for c in chunks if c.prefix.endswith("Is there parking?")]
    assert [c.raw_text for c in parking] == ["Yes, at Riverside."]


def test_bold_question_paragraphs_act_as_headings():
    markdown = "# FAQ\n**Do you treat children?**\nYes, from age 3.\n**Can I pay by card?**\nYes."
    blocks = parse_blocks(markdown)
    assert [b.kind for b in blocks] == ["heading", "heading", "paragraph", "heading", "paragraph"]
    chunks = all_chunks(chunk_page(markdown, source_name=SOURCE, page_title=None))
    assert chunks[0].prefix.endswith("Do you treat children?") and chunks[0].raw_text == "Yes, from age 3."


def test_small_table_stays_intact_with_units_and_footnote():
    markdown = (
        "# Prices\n| Treatment | Duration (minutes) | Price (EUR) |\n| --- | --- | --- |\n"
        "| Cleaning | 45 | 80 |\n| Children's check-up | 20 | 0* |\n* Free for children under 16."
    )
    (chunk,) = all_chunks(chunk_page(markdown, source_name=SOURCE, page_title=None))
    assert "Price (EUR)" in chunk.raw_text and "| Cleaning | 45 | 80 |" in chunk.raw_text
    assert chunk.raw_text.endswith("* Free for children under 16.")


def test_large_table_split_repeats_header_units_and_footnotes():
    rows = "\n".join(f"| Treatment number {i} with a descriptive name | {i * 5} | {i * 10} |" for i in range(120))
    markdown = f"# Prices\n| Treatment | Duration (minutes) | Price (EUR) |\n| --- | --- | --- |\n{rows}\n* Prices include VAT."
    chunks = all_chunks(chunk_page(markdown, source_name=SOURCE, page_title=None))
    assert len(chunks) > 2
    seen_rows = 0
    for chunk in chunks:
        lines = chunk.raw_text.split("\n")
        assert lines[0] == "| Treatment | Duration (minutes) | Price (EUR) |"
        assert lines[1] == "| --- | --- | --- |"
        assert lines[-1] == "* Prices include VAT."
        assert "table_split" in chunk.flags
        assert chunk.token_count <= PARAMS.max_tokens
        seen_rows += len(lines) - 3
    assert seen_rows == 120  # no row dropped


def test_table_row_that_cannot_fit_is_flagged_not_dropped():
    huge_cell = "very long cell text " * 120
    markdown = f"# T\n| Name | Notes |\n| --- | --- |\n| A | short |\n| B | {huge_cell} |"
    chunks = all_chunks(chunk_page(markdown, source_name=SOURCE, page_title=None))
    assert any("table_row_oversize" in c.flags for c in chunks)
    assert all(c.token_count <= PARAMS.max_tokens for c in chunks)
    assert "| A | short |" in "\n".join(c.raw_text for c in chunks)


def test_long_list_split_repeats_lead_in():
    items = "\n".join(f"  * Step {i}: {SENTENCES[i % len(SENTENCES)]} Bring your documents." for i in range(40))
    markdown = f"# Booking\nTo book an appointment:\n{items}"
    chunks = all_chunks(chunk_page(markdown, source_name=SOURCE, page_title=None))
    assert len(chunks) > 1
    assert chunks[0].raw_text.startswith("To book an appointment:")
    for chunk in chunks[1:]:
        assert chunk.raw_text.startswith("To book an appointment: (continued)")
        assert chunk.token_count <= PARAMS.max_tokens


def test_oversized_parent_is_split_within_bounds():
    markdown = "# Policy\n## Retention\n" + long_prose(60)
    parents = chunk_page(markdown, source_name=SOURCE, page_title=None)
    assert len(parents) > 1
    assert all(parent.token_count <= PARAMS.parent_max_tokens for parent in parents)
    assert [p.ordinal for p in parents] == list(range(len(parents)))


def test_parents_group_subsections_under_level_two_headings():
    markdown = "# FAQ\n### Q one?\nA one.\n### Q two?\nA two.\n## Other\nText."
    parents = chunk_page(markdown, source_name=SOURCE, page_title=None)
    assert [p.heading_path for p in parents] == [["FAQ"], ["FAQ", "Other"]]
    assert "### Q one?" in parents[0].text and "### Q two?" in parents[0].text


def test_deterministic_output_and_unicode_preserved():
    markdown = "# Café Ümlaut – Öffnungszeiten\nSamstag 09:00–13:00 nur mit Termin. Ñandú žluťoučký kůň."
    first = chunk_page(markdown, source_name="Klinik Süd", page_title=None)
    second = chunk_page(markdown, source_name="Klinik Süd", page_title=None)
    assert [c.content_hash for c in all_chunks(first)] == [c.content_hash for c in all_chunks(second)]
    (chunk,) = all_chunks(first)
    assert "Ñandú žluťoučký kůň" in chunk.raw_text
    assert chunk.prefix == "Klinik Süd > Café Ümlaut – Öffnungszeiten"


def test_prefix_deduplicates_repeated_names():
    assert make_prefix("Northbridge Dental", None, ["Northbridge Dental", "Plan your visit"]) == (
        "Northbridge Dental > Plan your visit"
    )
    assert make_prefix("Clinic", "Hours", []) == "Clinic > Hours"


def test_content_before_first_heading_uses_page_title():
    (chunk,) = all_chunks(chunk_page("Just some text.", source_name=SOURCE, page_title="Welcome"))
    assert chunk.prefix == "Northbridge Dental > Welcome"
