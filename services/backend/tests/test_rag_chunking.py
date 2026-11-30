import pytest

from app.modules.rag_chunking import ChunkConfig, StructureBlock, chunk_document, approximate_tokens


def test_chunking_preserves_chapter_path_and_creates_parent_child_records():
    blocks = [
        StructureBlock("b1", "Brake system overview.", chapter_path=("Brakes", "Overview"), page=2),
        StructureBlock("b2", "Check the brake fluid level.", chapter_path=("Brakes", "Overview"), page=3),
        StructureBlock("b3", "Replace the cabin filter.", chapter_path=("Maintenance",), page=4),
    ]
    chunks = chunk_document("doc-1", blocks)

    parents = [chunk for chunk in chunks if chunk["level"] == "parent"]
    children = [chunk for chunk in chunks if chunk["level"] == "child"]
    assert len(parents) == 2
    assert len(children) == 2
    assert children[0]["parent_id"] == parents[0]["id"]
    assert parents[0]["chapter_path"] == ["Brakes", "Overview"]
    assert parents[0]["pages"] == [2, 3]


def test_tables_and_images_are_separate_non_overlapping_content_types():
    blocks = [
        StructureBlock("text", "Airbag warning", chapter_path=("Safety",)),
        StructureBlock("table", "Fuse | Rating\nF1 | 10 A", "table", ("Safety",), page=7),
        StructureBlock("image", "AIRBAG label", "image", ("Safety",), page=8,
                       object_ref="org/doc/page-8/image-1.png"),
        StructureBlock("after", "Disconnect the battery first.", chapter_path=("Safety",)),
    ]
    chunks = chunk_document("doc-2", blocks)
    parent_chunks = [chunk for chunk in chunks if chunk["level"] == "parent"]
    assert [chunk["content_type"] for chunk in parent_chunks] == ["text", "table", "image", "text"]
    image = parent_chunks[2]
    assert image["object_refs"] == ["org/doc/page-8/image-1.png"]
    assert image["content"] == "AIRBAG label"


def test_child_chunks_keep_configured_overlap_and_respect_parent_limit():
    text = " ".join(f"part{i}" for i in range(95))
    config = ChunkConfig(parent_tokens=100, child_tokens=30, overlap_ratio=0.10)
    chunks = chunk_document("doc-3", [StructureBlock("long", text, chapter_path=("Section",))], config=config)
    parents = [chunk for chunk in chunks if chunk["level"] == "parent"]
    children = [chunk for chunk in chunks if chunk["level"] == "child"]

    assert len(parents) == 1
    assert approximate_tokens(parents[0]["content"]) <= config.parent_tokens
    assert len(children) >= 3
    for previous, current in zip(children, children[1:]):
        assert approximate_tokens(current["content"]) <= config.child_tokens
        assert previous["content"].split()[-3:] == current["content"].split()[:3]
        assert current["overlap_tokens"] == 3


def test_semantic_similarity_can_prevent_merging_adjacent_paragraphs():
    blocks = [
        StructureBlock("a", "Engine oil specification", chapter_path=("Powertrain",)),
        StructureBlock("b", "The audio display has a brightness setting", chapter_path=("Powertrain",)),
    ]
    chunks = chunk_document("doc-4", blocks, similarity=lambda _left, _right: 0.2)
    assert len([chunk for chunk in chunks if chunk["level"] == "parent"]) == 2


def test_overlap_ratio_is_restricted_to_requested_range():
    with pytest.raises(ValueError, match="10%–15%"):
        ChunkConfig(overlap_ratio=0.20)


def test_first_child_gets_forward_overlap_to_complete_a_split_sentence():
    blocks = [
        StructureBlock(
            "split",
            "Este veículo possui bateria de tração. Quando a carga da bateria de tração for inferior a 5%, "
            "a recarga inteligente da bateria não será iniciada. Se for deixar o veículo parado por muito tempo, "
            "mantenha a bateria de tração com carga suficiente. A inspeção periódica continua no próximo bloco.",
            chapter_path=("Battery",),
        ),
    ]
    config = ChunkConfig(parent_tokens=64, child_tokens=24, overlap_ratio=0.125)
    chunks = chunk_document("doc-forward", blocks, config=config)
    children = [chunk for chunk in chunks if chunk["level"] == "child"]
    assert len(children) >= 2
    assert approximate_tokens(children[0]["content"]) <= config.child_tokens
    assert "não será iniciada" in children[0]["content"] or "inferior a 5%" in children[0]["content"]
    assert "bateria de tração" in children[0]["content"]
