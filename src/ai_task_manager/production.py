"""Deployment settings; development behavior stays opt-in compatible."""
import os
from dotenv import load_dotenv

load_dotenv()

def production() -> bool:
    return os.getenv('APP_ENV', 'development') == 'production'

def enabled(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).lower() in ('1', 'true', 'yes')

def limit(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < 1:
        raise ValueError(f'{name} must be positive')
    return value

def qwen_enabled() -> bool:
    return enabled('QWEN_ENABLED', not production()) and bool(os.getenv('TRANSFORMER_QA_URL', '').strip())

def validate_settings() -> None:
    if not production():
        return
    for name in ('SECRET_KEY', 'DB_PASSWORD'):
        secret = os.getenv(name, '')
        if len(secret) < 32 or any(word in secret.lower() for word in ('change-me', 'replace-me', 'placeholder')):
            raise RuntimeError(f'Production {name} requires a unique secret of at least 32 characters')
    key = os.getenv('OPENAI_API_KEY', '').strip()
    if not key or any(word in key.lower() for word in ('replace-me', 'placeholder')):
        raise RuntimeError('OPENAI_API_KEY is required')
    for name, default in (('AI_USER_DAILY_CALLS',40),('AI_GLOBAL_DAILY_CALLS',200),('AI_USER_MINUTE_CALLS',10),('AI_MAX_CONCURRENT',3),('AI_MAX_OUTPUT_TOKENS',800),('UPLOAD_USER_DAILY_LIMIT',5),('UPLOAD_GLOBAL_DAILY_LIMIT',20),('UPLOAD_QUEUE_LIMIT',10)):
        limit(name, default)
    ids = os.getenv('AI_ALLOWED_USER_IDS', '').strip()
    if ids and any(not part.strip().isdigit() or int(part) < 1 for part in ids.split(',')):
        raise RuntimeError('AI_ALLOWED_USER_IDS must contain positive numeric user IDs')
    if not os.getenv('UPLOAD_DIR', '').startswith('/'):
        raise RuntimeError('Production UPLOAD_DIR must be absolute')
