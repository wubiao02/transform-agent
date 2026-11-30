"""Conservative hard filters for automotive manual reference eligibility."""

import re


_C37TB_VARIANT = re.compile(r"^C37TBE(01|05|06)$", re.I)


def _normalize(value: str) -> str:
    return re.sub(r"[-_\s]", "", str(value or "").strip()).casefold()


def _c37tb_variant(product: str) -> str:
    match = _C37TB_VARIANT.fullmatch(_normalize(product))
    return match.group(1).upper() if match else ""


def _multi_variant_document(title: str) -> bool:
    normalized = str(title or "").upper()
    return "C37TB" in normalized and all(variant in normalized for variant in ("E01", "E05", "E06"))


def document_is_applicable(document, metadata: dict | None) -> bool:
    """Require exact known scope; enforce the reviewed C37TB conflict rule."""
    requested = metadata or {}
    query_product = str(requested.get("product", "") or "").strip()
    document_product = str(getattr(document, "product", "") or "").strip()
    query_variant = _c37tb_variant(query_product)

    if _normalize(query_product) == "c37tb" or query_variant:
        # The two reviewed handbooks disagree inside E01, so E01 has no
        # reliable reference. E05/E06 may use only the declared multi-variant
        # handbook until an official applicability map becomes available.
        if query_variant == "E01":
            return False
        if query_variant in ("E05", "E06"):
            if _normalize(document_product) != "c37tb" or not _multi_variant_document(document.title):
                return False
        else:
            return False
    elif _normalize(query_product) != _normalize(document_product):
        return False

    for field in ("language", "model_year", "version", "market", "system"):
        if _normalize(requested.get(field, "")) != _normalize(getattr(document, field, "") or ""):
            return False
    return True
