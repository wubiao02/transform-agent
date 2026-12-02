from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str = "sqlite:///./data/lingua.db"
    redis_url: str = ""
    worker_kinds: str = ""  # Required for the worker entry point; comma-separated job kinds.
    storage_dir: str = "./data/files"
    dev_mode: bool = True
    cookie_secure: bool = False
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000,http://testserver"
    bootstrap_email: str = "admin@example.com"
    bootstrap_password: str = ""
    model_provider: str = "demo"  # demo, ollama, responses, chat_completions
    model_base_url: str = "https://api.openai.com/v1"
    model_api_key: str = ""
    model_name: str = ""
    rag_model_url: str = "http://rag-model:8080"
    milvus_uri: str = "http://milvus:19530"
    milvus_token: str = ""
    milvus_collection: str = "transform_knowledge_chunks"
    rag_enabled: bool = True
    rag_dense_top_k: int = 50
    rag_sparse_top_k: int = 50
    rag_fusion_top_k: int = 30
    rag_rerank_top_k: int = 4
    rag_expansion_rerank_top_k: int = 10
    # Cross-encoder inputs are capped to its effective 512-token window; the
    # 12-unit batch query otherwise spends the whole window on the query alone.
    rag_rerank_query_chars: int = 300
    rag_rerank_doc_chars: int = 500
    rag_dense_weight: float = 0.4
    rag_sparse_weight: float = 0.6
    rag_min_reranker_score: float = 0.85
    rag_model_timeout: int = 300
    model_timeout: int = 60
    ocr_confidence_threshold: float = 80
    alibaba_cloud_access_key_id: str = ""
    alibaba_cloud_access_key_secret: str = ""
    docmind_endpoint: str = "docmind-api.cn-beijing.aliyuncs.com"
    docmind_region: str = "cn-beijing"
    docmind_timeout: int = 600
    docmind_request_timeout: int = 120
    docmind_poll_interval: float = 3
    # A stuck batch is retried as independent blocks; keep the batch wait short
    # so one runaway generation does not stall a 200-page document.
    ollama_batch_timeout: int = 30
    ollama_base_url: str = "http://host.docker.internal:11434"
    ollama_model: str = "qwen3.5:4b"
    # Reference review is a meaning check, not a paragraph-shape check. Only
    # pages whose whole-page surface similarity is below this threshold are
    # sent to the model; the cap keeps one evaluation bounded.
    semantic_page_threshold: float = 0.6
    semantic_max_pages: int = 60
    # Read-only semantic sample after a finished task, capped so it never grows
    # into a second full review; it must not delay the finished PDF or download.
    semantic_sample_pages: int = 20
    s3_endpoint: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_bucket: str = "lingua"
    s3_region: str = "us-east-1"
    rag_oss_endpoint: str = ""
    rag_oss_region: str = "cn-beijing"
    rag_oss_bucket: str = "jinwu-back"
    rag_oss_prefix: str = "transform-agent/rag"
    rag_oss_access_key_id: str = ""
    rag_oss_access_key_secret: str = ""
    rag_storage_backend: str = "local"
    rag_source_dir: str = "/app/data/rag_source"

    @property
    def origins(self):
        return [value.strip() for value in self.allowed_origins.split(",") if value.strip()]


settings = Settings()
Path(settings.storage_dir).mkdir(parents=True, exist_ok=True)
