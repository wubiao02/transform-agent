"""Read-only inventory and filename metadata hints for the configured RAG corpus."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from ..config import settings


SUPPORTED_SUFFIXES = {".pdf", ".txt", ".md", ".markdown", ".docx"}
_PRODUCT = re.compile(r"^([A-Za-z0-9]+(?:[_-][A-Za-z0-9]+)*)")
_DOCUMENT_DATE = re.compile(r"(?<!\d)(20\d{6})(?!\d)")

# The only model-year mapping currently confirmed by the user. Publication
# dates in filenames are kept separately and are never treated as model years.
_CONFIRMED_MODEL_YEARS = {"B30X_E12": "2025-2026"}

_LANGUAGES = (
    (("巴西葡萄牙语", "葡萄牙巴西", "葡萄牙（巴西）", "葡萄牙巴西语"), "pt-BR"),
    (("葡萄牙欧洲", "欧洲葡萄牙语", "葡萄牙（欧洲）"), "pt-PT"),
    (("拉美西班牙语", "西班牙拉美", "西班牙（拉美）"), "es-419"),
    (("西班牙欧洲", "欧洲西班牙语", "西班牙（欧洲）"), "es-ES"),
    (("中文", "中文版"), "zh"),
    (("英语", "英文", "英文版", "英语版"), "en"),
    (("俄语", "俄文", "俄文版"), "ru"),
    (("阿拉伯语", "阿拉伯", "阿拉伯语版"), "ar"),
    (("印尼语", "印尼版"), "id"),
    (("泰语", "泰文", "泰语版"), "th"),
    (("希伯来语", "希伯来"), "he"),
    (("希腊语", "希腊"), "el"),
    (("德语", "德文"), "de"),
    (("意大利语", "意大利"), "it"),
    (("法语", "法文"), "fr"),
    (("挪威语", "挪威"), "no"),
    (("瑞典语", "瑞典"), "sv"),
    (("荷兰语", "荷兰"), "nl"),
    (("西班牙语", "西班牙文"), "es"),
    (("葡萄牙语", "葡萄牙"), "pt"),
)


def infer_filename_metadata(filename: str) -> dict:
    """Return conservative metadata candidates; unresolved values stay empty."""
    stem = Path(filename).stem
    product_match = _PRODUCT.match(stem)
    product = product_match.group(1) if product_match else ""
    model_year = _CONFIRMED_MODEL_YEARS.get(product, "")
    document_date_match = _DOCUMENT_DATE.search(stem)
    document_date = document_date_match.group(1) if document_date_match else ""

    language = ""
    for markers, code in _LANGUAGES:
        if any(marker in stem for marker in markers):
            language = code
            break

    market = ""
    if "巴西" in stem or re.search(r"\bBrazil\b", stem, re.I):
        market = "巴西"
    elif "斯里兰卡" in stem or re.search(r"\bSri\s+Lanka\b", stem, re.I):
        market = "斯里兰卡"
    elif "国际版" in stem or re.search(r"\binternational\b", stem, re.I):
        market = "国际"

    if not language and market == "巴西":
        # This convention was confirmed for the B30X_E12 Brazil manual.
        language = "pt-BR"

    version = ""
    # Keep the wording used in the filename (e.g. 燃油版 / 混动车型) so the
    # stored metadata matches what operators see.
    for markers in (("混动车型", "混动版", "混合动力"), ("燃油车型", "燃油版", "燃油"),
                    ("增程",), ("纯电",), ("右舵",)):
        match = next((marker for marker in markers if marker in stem), "")
        if match:
            version = match
            break
    if not version and "国际版" in stem:
        version = "国际版"

    warnings = []
    if not product:
        warnings.append("未从文件名识别车型代码")
    if not model_year:
        warnings.append("年款未确认；文件日期不能代替年款")
    if not version:
        warnings.append("未识别动力/版本配置")
    if not market:
        warnings.append("未识别市场")
    if not language:
        warnings.append("未识别说明书语言")

    return {
        "product": product,
        "model_year": model_year,
        "version": version,
        "market": market,
        "language": language,
        "document_date": document_date,
        "warnings": warnings,
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def list_supported_source_paths(root: Path | None = None) -> tuple[str, ...]:
    """List supported relative paths without reading or hashing file contents."""
    root = (root or Path(settings.rag_source_dir)).resolve()
    if not root.is_dir():
        return ()
    paths = []
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part.startswith(".") for part in relative.parts) or relative.parts[0] == "_inbox":
            continue
        if path.suffix.casefold() in SUPPORTED_SUFFIXES:
            paths.append(relative.as_posix())
    return tuple(sorted(paths, key=str.casefold))


def scan_source_directory() -> dict:
    """Inventory supported files without modifying the source directory."""
    root = Path(settings.rag_source_dir).resolve()
    if not root.is_dir():
        raise FileNotFoundError("配置的 RAG 资料目录不存在或不可访问")

    items = []
    seen_hashes: dict[str, str] = {}
    for relative_path in list_supported_source_paths(root):
        path = root / relative_path
        modified_ns = 0
        try:
            before = path.stat()
            modified_ns = before.st_mtime_ns
            digest = _sha256(path)
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise OSError("扫描期间文件发生变化，请重新扫描")
        except OSError as exc:
            items.append({"path": relative_path, "name": path.name, "size_bytes": 0,
                          "modified_ns": modified_ns, "sha256": "", "metadata": infer_filename_metadata(path.name),
                          "duplicate_of": "", "scan_error": str(exc)[:180]})
            continue

        items.append({"path": relative_path, "name": path.name, "size_bytes": after.st_size,
                      "modified_ns": after.st_mtime_ns,
                      "sha256": digest, "metadata": infer_filename_metadata(path.name),
                      "duplicate_of": seen_hashes.get(digest, ""), "scan_error": ""})
        seen_hashes.setdefault(digest, relative_path)

    return {"items": items, "total": len(items),
            "scanned": sum(not item["scan_error"] for item in items),
            "failed": sum(bool(item["scan_error"]) for item in items),
            "duplicates": sum(bool(item["duplicate_of"]) for item in items)}
