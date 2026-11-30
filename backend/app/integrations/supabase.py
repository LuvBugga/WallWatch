
from functools import lru_cache

from supabase import Client, create_client
from supabase.client import ClientOptions

from app.core.config import get_settings


@lru_cache(maxsize=1)
def get_supabase_client() -> Client:
    settings = get_settings()

    client = create_client(
        str(settings.supabase_url),
        settings.supabase_secret_key.get_secret_value(),
        options=ClientOptions(
            auto_refresh_token=False,
            persist_session=False,
            postgrest_client_timeout=10,
            storage_client_timeout=30,
        ),
    )

    return client
