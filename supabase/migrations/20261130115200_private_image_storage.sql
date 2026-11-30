-- ============================================================
-- WALLWATCH - Migration 002
-- Private image storage bucket
-- ============================================================

-- Store original wall photographs in private Supabase Storage.
-- The FastAPI backend uses the server-side service_role key.
-- Do not create anon/authenticated object policies: the PWA
-- accesses images through authenticated FastAPI endpoints.

INSERT INTO storage.buckets (
    id,
    name,
    public,
    file_size_limit,
    allowed_mime_types
)
VALUES (
    'wallwatch-images',
    'wallwatch-images',
    FALSE,
    10485760,
    ARRAY['image/jpeg']::text[]
)
ON CONFLICT (id) DO UPDATE
SET
    name = EXCLUDED.name,
    public = FALSE,
    file_size_limit = EXCLUDED.file_size_limit,
    allowed_mime_types = EXCLUDED.allowed_mime_types;

-- No storage.objects policies are added intentionally.
-- service_role bypasses Storage RLS; all end-user access is
-- mediated by FastAPI after it verifies the user's ownership.

