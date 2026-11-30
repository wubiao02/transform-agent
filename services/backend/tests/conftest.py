"""Isolate state before importing any app module, regardless of test order."""
import os
from pathlib import Path
import sys
import tempfile

_sandbox = tempfile.TemporaryDirectory(prefix='transform-agent-tests-')
os.environ.update({
    'DATABASE_URL': f'sqlite:///{_sandbox.name}/test.db',
    'STORAGE_DIR': f'{_sandbox.name}/files',
    'BOOTSTRAP_EMAIL': 'admin@example.com',
    'BOOTSTRAP_PASSWORD': 'test-password-12345',
    'MODEL_PROVIDER': 'demo',
    'RAG_ENABLED': 'false',
    'RAG_OSS_ENDPOINT': '',
    'RAG_OSS_ACCESS_KEY_ID': '',
    'RAG_OSS_ACCESS_KEY_SECRET': '',
    'COOKIE_SECURE': 'false',
})
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
