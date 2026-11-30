import io
import zipfile
from pathlib import Path
import boto3
from docx import Document as DocxDocument
from . import __name__ as _unused
from ..config import settings


MAX_UPLOAD = 5 * 1024 * 1024


class Storage:
    def __init__(self):
        self.client = None
        if settings.s3_endpoint:
            self.client = boto3.client("s3", endpoint_url=settings.s3_endpoint, aws_access_key_id=settings.s3_access_key,
                                       aws_secret_access_key=settings.s3_secret_key, region_name=settings.s3_region)

    def put(self, key: str, data: bytes):
        if self.client:
            self.client.put_object(Bucket=settings.s3_bucket, Key=key, Body=data)
        else:
            path = Path(settings.storage_dir) / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def get(self, key: str) -> bytes:
        if self.client:
            return self.client.get_object(Bucket=settings.s3_bucket, Key=key)["Body"].read()
        return (Path(settings.storage_dir) / key).read_bytes()


def parse_file(filename: str, content: bytes) -> str:
    if len(content) > MAX_UPLOAD:
        raise ValueError("文件不能超过 5 MB")
    suffix = Path(filename).suffix.lower()
    if suffix in (".txt", ".md"):
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("请上传 UTF-8 编码的文本文件") from exc
    elif suffix == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                if len(archive.infolist()) > 2000 or sum(f.file_size for f in archive.infolist()) > 20 * 1024 * 1024:
                    raise ValueError("DOCX 解压后过大")
            doc = DocxDocument(io.BytesIO(content))
            # Paragraph-level import; complex tables/layout are intentionally not supported.
            if doc.tables:
                raise ValueError("首版暂不支持含表格的 DOCX，请先导出为 TXT 或 Markdown")
            text = "\n\n".join(p.text for p in doc.paragraphs if p.text.strip())
        except (zipfile.BadZipFile, KeyError) as exc:
            raise ValueError("DOCX 文件格式无效") from exc
    else:
        raise ValueError("当前支持 TXT、Markdown 和无表格的 DOCX 文件")
    if not text.strip() or len(text) > 200_000:
        raise ValueError("文件内容不能为空，且不能超过 20 万字符")
    return text.strip()


def paragraphs(text: str) -> list[str]:
    import re
    parts = re.split(r"\n\s*\n", text.strip())
    return [part[start:start + 4000] for part in parts if part.strip() for start in range(0, len(part), 4000)]


storage = Storage()
