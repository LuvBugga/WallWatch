-- ============================================================
-- WALLWATCH - Migration 003
-- Idempotent enqueue, atomic job claim, lease renewal and retry
-- ============================================================

-- A capture is eligible only after its JPEG has been uploaded and
-- its metadata has been committed to public.captures.
CREATE OR REPLACE FUNCTION public.enqueue_capture_processing(
    p_capture_id UUID
)
RETURNS public.processing_jobs
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_job public.processing_jobs;
BEGIN
    IF p_capture_id IS NULL THEN
        RAISE EXCEPTION 'capture_id_required'
            USING ERRCODE = '22023';
    END IF;

    PERFORM 1
    FROM public.captures AS c
    WHERE c.id = p_capture_id
      AND c.upload_status = 'uploaded'
      AND c.image_path IS NOT NULL;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'capture_not_uploaded_or_not_found'
            USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.processing_jobs (capture_id)
    VALUES (p_capture_id)
    ON CONFLICT (capture_id, job_type) DO NOTHING;

    SELECT *
    INTO STRICT v_job
    FROM public.processing_jobs AS j
    WHERE j.capture_id = p_capture_id
      AND j.job_type = 'crack_detection';

    RETURN v_job;
END;
$$;


-- Atomically claim one job. FOR UPDATE SKIP LOCKED lets multiple
-- workers poll concurrently without claiming the same row.
-- Expired leases are reclaimable. Attempts are counted at claim time.
CREATE OR REPLACE FUNCTION public.claim_processing_job(
    p_worker_id TEXT,
    p_lease_seconds INTEGER DEFAULT 300
)
RETURNS SETOF public.processing_jobs
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_now TIMESTAMPTZ := pg_catalog.now();
BEGIN
    IF p_worker_id IS NULL
       OR pg_catalog.length(pg_catalog.btrim(p_worker_id)) = 0
       OR pg_catalog.length(p_worker_id) > 128 THEN
        RAISE EXCEPTION 'invalid_worker_id'
            USING ERRCODE = '22023';
    END IF;

    IF p_lease_seconds IS NULL
       OR p_lease_seconds < 30
       OR p_lease_seconds > 3600 THEN
        RAISE EXCEPTION 'lease_seconds_must_be_between_30_and_3600'
            USING ERRCODE = '22023';
    END IF;

    -- Mark queued jobs whose attempts are exhausted, and abandoned
    -- processing jobs whose lease expired after their final attempt.
    UPDATE public.processing_jobs AS j
    SET
        status = 'failed',
        locked_at = NULL,
        locked_by = NULL,
        last_error_code = COALESCE(
            j.last_error_code,
            'attempts_exhausted'
        ),
        last_error_message = COALESCE(
            j.last_error_message,
            'The processing job exhausted its attempts or its final worker lease expired.'
        ),
        updated_at = v_now
    WHERE j.attempt_count >= j.max_attempts
      AND (
          (j.status = 'queued' AND j.available_at <= v_now)
          OR
          (
              j.status = 'processing'
              AND j.locked_at <= v_now - pg_catalog.make_interval(secs => p_lease_seconds)
          )
      );

    RETURN QUERY
    WITH candidate AS (
        SELECT j.id
        FROM public.processing_jobs AS j
        WHERE j.attempt_count < j.max_attempts
          AND (
              (j.status = 'queued' AND j.available_at <= v_now)
              OR
              (
                  j.status = 'processing'
                  AND j.locked_at <= v_now - pg_catalog.make_interval(secs => p_lease_seconds)
              )
          )
        ORDER BY j.available_at ASC, j.created_at ASC
        FOR UPDATE SKIP LOCKED
        LIMIT 1
    ), claimed AS (
        UPDATE public.processing_jobs AS j
        SET
            status = 'processing',
            attempt_count = j.attempt_count + 1,
            locked_at = v_now,
            locked_by = p_worker_id,
            last_error_code = NULL,
            last_error_message = NULL,
            updated_at = v_now
        FROM candidate AS c
        WHERE j.id = c.id
        RETURNING j.*
    )
    SELECT claimed.* FROM claimed;
END;
$$;


-- Extend the current worker's lease during longer inference or upload.
-- Returns false if the job is no longer owned by this worker.
CREATE OR REPLACE FUNCTION public.renew_processing_job_lease(
    p_job_id UUID,
    p_worker_id TEXT
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_updated_count INTEGER;
BEGIN
    IF p_job_id IS NULL OR p_worker_id IS NULL THEN
        RETURN FALSE;
    END IF;

    UPDATE public.processing_jobs AS j
    SET
        locked_at = pg_catalog.now(),
        updated_at = pg_catalog.now()
    WHERE j.id = p_job_id
      AND j.status = 'processing'
      AND j.locked_by = p_worker_id;

    GET DIAGNOSTICS v_updated_count = ROW_COUNT;
    RETURN v_updated_count = 1;
END;
$$;


-- Complete only if the caller still owns the processing lease.
CREATE OR REPLACE FUNCTION public.complete_processing_job(
    p_job_id UUID,
    p_worker_id TEXT
)
RETURNS public.processing_jobs
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_job public.processing_jobs;
BEGIN
    UPDATE public.processing_jobs AS j
    SET
        status = 'completed',
        locked_at = NULL,
        locked_by = NULL,
        last_error_code = NULL,
        last_error_message = NULL,
        updated_at = pg_catalog.now()
    WHERE j.id = p_job_id
      AND j.status = 'processing'
      AND j.locked_by = p_worker_id
    RETURNING j.* INTO v_job;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'job_not_owned_or_not_processing'
            USING ERRCODE = 'P0002';
    END IF;

    RETURN v_job;
END;
$$;


-- Fail the current attempt. The job is re-queued with a delay while
-- attempts remain; otherwise it transitions permanently to failed.
CREATE OR REPLACE FUNCTION public.fail_processing_job(
    p_job_id UUID,
    p_worker_id TEXT,
    p_error_code TEXT,
    p_error_message TEXT,
    p_retry_delay_seconds INTEGER DEFAULT 60
)
RETURNS public.processing_jobs
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_job public.processing_jobs;
    v_now TIMESTAMPTZ := pg_catalog.now();
BEGIN
    IF p_retry_delay_seconds IS NULL
       OR p_retry_delay_seconds < 0
       OR p_retry_delay_seconds > 86400 THEN
        RAISE EXCEPTION 'retry_delay_must_be_between_0_and_86400'
            USING ERRCODE = '22023';
    END IF;

    UPDATE public.processing_jobs AS j
    SET
        status = CASE
            WHEN j.attempt_count < j.max_attempts THEN 'queued'
            ELSE 'failed'
        END,
        available_at = v_now + pg_catalog.make_interval(secs => p_retry_delay_seconds),
        locked_at = NULL,
        locked_by = NULL,
        last_error_code = pg_catalog.left(
            COALESCE(NULLIF(pg_catalog.btrim(p_error_code), ''), 'processing_error'),
            100
        ),
        last_error_message = pg_catalog.left(
            COALESCE(p_error_message, 'Processing failed.'),
            2000
        ),
        updated_at = v_now
    WHERE j.id = p_job_id
      AND j.status = 'processing'
      AND j.locked_by = p_worker_id
    RETURNING j.* INTO v_job;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'job_not_owned_or_not_processing'
            USING ERRCODE = 'P0002';
    END IF;

    RETURN v_job;
END;
$$;


-- These SECURITY DEFINER RPCs are backend-only. PUBLIC, anon and
-- authenticated cannot execute them. FastAPI/worker use service_role.
REVOKE ALL ON FUNCTION public.enqueue_capture_processing(UUID)
    FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.claim_processing_job(TEXT, INTEGER)
    FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.renew_processing_job_lease(UUID, TEXT)
    FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.complete_processing_job(UUID, TEXT)
    FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.fail_processing_job(UUID, TEXT, TEXT, TEXT, INTEGER)
    FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.enqueue_capture_processing(UUID)
    TO service_role;
GRANT EXECUTE ON FUNCTION public.claim_processing_job(TEXT, INTEGER)
    TO service_role;
GRANT EXECUTE ON FUNCTION public.renew_processing_job_lease(UUID, TEXT)
    TO service_role;
GRANT EXECUTE ON FUNCTION public.complete_processing_job(UUID, TEXT)
    TO service_role;
GRANT EXECUTE ON FUNCTION public.fail_processing_job(UUID, TEXT, TEXT, TEXT, INTEGER)
    TO service_role;

NOTIFY pgrst, 'reload schema';

