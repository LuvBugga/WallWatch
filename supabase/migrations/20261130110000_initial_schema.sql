
-- ============================================================
-- WALLWATCH
-- Migration: Initial database schema
-- Version: 001
--
-- Purpose:
--   Establish the core relational data model.
--
-- Security:
--   RLS enabled on all application tables.
--   Direct anon/authenticated table access revoked.
--   Backend service_role access retained.
--   Account/asset deletion is intentionally restricted until a controlled
--   historical-data retention workflow is implemented.
--
-- IMPORTANT:
--   Reviewed initial schema. Storage policies and worker RPCs are
--   intentionally handled by subsequent migrations.
-- ============================================================


-- ============================================================
-- 1. USER PROFILES
-- ============================================================

CREATE TABLE public.profiles (
    id UUID PRIMARY KEY
        REFERENCES auth.users(id) ON DELETE CASCADE,

    display_name TEXT
        CHECK (display_name IS NULL OR char_length(display_name) <= 100),

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ============================================================
-- 2. ASSETS / BUILDINGS
-- ============================================================

CREATE TABLE public.assets (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    owner_id UUID NOT NULL
        REFERENCES auth.users(id) ON DELETE RESTRICT,

    name TEXT NOT NULL
        CHECK (char_length(trim(name)) BETWEEN 1 AND 150),

    description TEXT,
    address TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',

    archived_at TIMESTAMPTZ,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ============================================================
-- 3. WALLS
-- ============================================================

CREATE TABLE public.walls (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    asset_id UUID NOT NULL
        REFERENCES public.assets(id) ON DELETE RESTRICT,

    -- Assets/walls are retained while monitoring history references them.
    -- Archive first; implement controlled deletion separately.

    name TEXT NOT NULL
        CHECK (char_length(trim(name)) BETWEEN 1 AND 150),

    location_description TEXT,
    orientation TEXT,

    archived_at TIMESTAMPTZ,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ============================================================
-- 4. REGISTERED DEVICES
-- ============================================================

CREATE TABLE public.devices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    device_uid TEXT NOT NULL UNIQUE
        CHECK (device_uid ~ '^[A-Za-z0-9_-]{3,64}$'),

    wall_id UUID
        REFERENCES public.walls(id) ON DELETE SET NULL,

    display_name TEXT,

    hardware_model TEXT NOT NULL
        DEFAULT 'AI-Thinker-ESP32-CAM',

    firmware_version TEXT,

    status TEXT NOT NULL DEFAULT 'provisioning'
        CHECK (
            status IN (
                'provisioning',
                'active',
                'disabled',
                'revoked'
            )
        ),

    last_seen_at TIMESTAMPTZ,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ============================================================
-- 5. DEVICE CREDENTIALS
-- ============================================================

-- Never store the actual device authentication token.
-- Store its SHA-256 hash instead.

CREATE TABLE public.device_credentials (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    device_id UUID NOT NULL
        REFERENCES public.devices(id) ON DELETE CASCADE,

    token_hash TEXT NOT NULL UNIQUE
        CHECK (token_hash ~ '^[0-9a-f]{64}$'),

    token_prefix TEXT NOT NULL,

    expires_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    last_used_at TIMESTAMPTZ,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ============================================================
-- 6. SENSOR READINGS
-- ============================================================

CREATE TABLE public.sensor_readings (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    device_id UUID NOT NULL
        REFERENCES public.devices(id) ON DELETE RESTRICT,

    -- Snapshot of the wall assignment at ingestion time.
    -- Restrict deletion so historical attribution is not silently lost.
    wall_id UUID
        REFERENCES public.walls(id) ON DELETE RESTRICT,

    -- Generated once per telemetry event.
    -- Reused when retrying the same event.
    device_event_id UUID NOT NULL,

    reported_at TIMESTAMPTZ,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    firmware_version TEXT,

    -- DHT22

    dht22_status TEXT NOT NULL
        CHECK (
            dht22_status IN (
                'ok',
                'unavailable',
                'read_error'
            )
        ),

    dht22_measured_at TIMESTAMPTZ,
    temperature_c DOUBLE PRECISION,
    humidity_percent DOUBLE PRECISION,

    -- MPU6050

    mpu6050_status TEXT NOT NULL
        CHECK (
            mpu6050_status IN (
                'ok',
                'unavailable',
                'read_error'
            )
        ),

    mpu6050_measured_at TIMESTAMPTZ,

    -- Accelerometer: metres per second squared
    accel_x_mps2 DOUBLE PRECISION,
    accel_y_mps2 DOUBLE PRECISION,
    accel_z_mps2 DOUBLE PRECISION,

    -- Gyroscope: radians per second
    gyro_x_rad_s DOUBLE PRECISION,
    gyro_y_rad_s DOUBLE PRECISION,
    gyro_z_rad_s DOUBLE PRECISION,

    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(metadata) = 'object'),

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT unique_device_telemetry_event
        UNIQUE (device_id, device_event_id),

    -- Environmental reading validation

    CONSTRAINT valid_temperature
        CHECK (
            temperature_c IS NULL
            OR temperature_c BETWEEN -40 AND 80
        ),

    CONSTRAINT valid_humidity
        CHECK (
            humidity_percent IS NULL
            OR humidity_percent BETWEEN 0 AND 100
        ),

    CONSTRAINT valid_dht22_reading
        CHECK (
            (
                dht22_status = 'ok'
                AND dht22_measured_at IS NOT NULL
                AND temperature_c IS NOT NULL
                AND humidity_percent IS NOT NULL
            )
            OR
            (
                dht22_status <> 'ok'
                AND dht22_measured_at IS NULL
                AND temperature_c IS NULL
                AND humidity_percent IS NULL
            )
        ),

    -- Motion sensor validation

    CONSTRAINT valid_mpu6050_reading
        CHECK (
            (
                mpu6050_status = 'ok'
                AND mpu6050_measured_at IS NOT NULL
                AND accel_x_mps2 IS NOT NULL
                AND accel_y_mps2 IS NOT NULL
                AND accel_z_mps2 IS NOT NULL
                AND gyro_x_rad_s IS NOT NULL
                AND gyro_y_rad_s IS NOT NULL
                AND gyro_z_rad_s IS NOT NULL
            )
            OR
            (
                mpu6050_status <> 'ok'
                AND mpu6050_measured_at IS NULL
                AND accel_x_mps2 IS NULL
                AND accel_y_mps2 IS NULL
                AND accel_z_mps2 IS NULL
                AND gyro_x_rad_s IS NULL
                AND gyro_y_rad_s IS NULL
                AND gyro_z_rad_s IS NULL
            )
        )
);


-- ============================================================
-- 7. CAMERA CAPTURES
-- ============================================================

CREATE TABLE public.captures (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    device_id UUID NOT NULL
        REFERENCES public.devices(id) ON DELETE RESTRICT,
    
    device_capture_id UUID NOT NULL,

    -- Retain wall attribution for historical image inspections.
    wall_id UUID
        REFERENCES public.walls(id) ON DELETE RESTRICT,

    -- Device timestamp can be null if its clock is unsynchronised.
    captured_at_device TIMESTAMPTZ,

    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    storage_bucket TEXT NOT NULL DEFAULT 'wallwatch-images'
        CHECK (storage_bucket = 'wallwatch-images'),

    -- Filled after successful image upload.
    image_path TEXT UNIQUE,

    image_mime_type TEXT
        CHECK (
            image_mime_type IS NULL
            OR image_mime_type = 'image/jpeg'
        ),

    image_size_bytes BIGINT
        CHECK (
            image_size_bytes IS NULL
            OR image_size_bytes BETWEEN 1 AND 10485760
        ),

    image_width INTEGER,
    image_height INTEGER,

    image_sha256 TEXT
        CHECK (
            image_sha256 IS NULL
            OR image_sha256 ~ '^[0-9a-f]{64}$'
        ),

    upload_status TEXT NOT NULL DEFAULT 'awaiting_upload'
        CHECK (
            upload_status IN (
                'awaiting_upload',
                'uploaded',
                'upload_failed'
            )
        ),

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT valid_image_dimensions
        CHECK (
            (
                image_width IS NULL
                AND image_height IS NULL
            )
            OR
            (
                image_width IS NOT NULL
                AND image_height IS NOT NULL
                AND image_width BETWEEN 1 AND 25000
                AND image_height BETWEEN 1 AND 25000
                AND image_width::BIGINT * image_height::BIGINT
                    <= 25000000
            )
        ),

    CONSTRAINT uploaded_image_has_metadata
        CHECK (
            upload_status <> 'uploaded'
            OR (
                image_path IS NOT NULL
                AND image_mime_type = 'image/jpeg'
                AND image_size_bytes IS NOT NULL
                AND image_width IS NOT NULL
                AND image_height IS NOT NULL
                AND image_sha256 IS NOT NULL
            )
        ),
        
    CONSTRAINT unique_device_capture_event
        UNIQUE (device_id, device_capture_id)

);


-- ============================================================
-- 8. AI PROCESSING JOBS
-- ============================================================

CREATE TABLE public.processing_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    capture_id UUID NOT NULL
        REFERENCES public.captures(id) ON DELETE RESTRICT,

    job_type TEXT NOT NULL DEFAULT 'crack_detection'
        CHECK (job_type = 'crack_detection'),

    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (
            status IN (
                'queued',
                'processing',
                'completed',
                'failed'
            )
        ),

    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,

    available_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    locked_at TIMESTAMPTZ,
    locked_by TEXT,

    last_error_code TEXT,
    last_error_message TEXT,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT unique_capture_processing_job
        UNIQUE (capture_id, job_type),

    CONSTRAINT valid_job_attempts
        CHECK (
            attempt_count >= 0
            AND max_attempts >= 1
            AND attempt_count <= max_attempts
        ),

    CONSTRAINT valid_job_lock
        CHECK (
            (
                status = 'processing'
                AND locked_at IS NOT NULL
                AND locked_by IS NOT NULL
            )
            OR
            (
                status <> 'processing'
                AND locked_at IS NULL
                AND locked_by IS NULL
            )
        )
);


-- ============================================================
-- 9. AI INSPECTIONS
-- ============================================================

CREATE TABLE public.inspections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    capture_id UUID NOT NULL UNIQUE
        REFERENCES public.captures(id) ON DELETE RESTRICT,

    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (
            status IN (
                'pending',
                'processing',
                'completed',
                'failed'
            )
        ),

    model_name TEXT,
    model_version TEXT,

    confidence_threshold NUMERIC(5,4)
        CHECK (
            confidence_threshold IS NULL
            OR confidence_threshold BETWEEN 0 AND 1
        ),

    inference_device TEXT,

    summary JSONB NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(summary) = 'object'),

    error_code TEXT,
    error_message TEXT,

    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ============================================================
-- 10. INDIVIDUAL CRACK MEASUREMENTS
-- ============================================================

CREATE TABLE public.crack_measurements (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    inspection_id UUID NOT NULL
        REFERENCES public.inspections(id) ON DELETE CASCADE,

    class_id INTEGER NOT NULL CHECK (class_id >= 0),

    class_name TEXT NOT NULL,

    confidence DOUBLE PRECISION NOT NULL
        CHECK (confidence BETWEEN 0 AND 1),

    -- Flexible model output:
    -- bounding box, segmentation polygon, coordinates, etc.
    geometry JSONB NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(geometry) = 'object'),

    -- Optional pixel-based measurements.
    -- These are not physical measurements in millimetres.
    metrics JSONB NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(metrics) = 'object'),

    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ============================================================
-- 11. INDEXES
-- ============================================================

CREATE INDEX idx_assets_owner
    ON public.assets(owner_id);

CREATE INDEX idx_walls_asset
    ON public.walls(asset_id);

CREATE INDEX idx_devices_wall
    ON public.devices(wall_id);

CREATE INDEX idx_credentials_device
    ON public.device_credentials(device_id);

CREATE INDEX idx_sensor_device_received
    ON public.sensor_readings(device_id, received_at DESC);

CREATE INDEX idx_sensor_wall_received
    ON public.sensor_readings(wall_id, received_at DESC)
    WHERE wall_id IS NOT NULL;

CREATE INDEX idx_captures_device_received
    ON public.captures(device_id, received_at DESC);

CREATE INDEX idx_captures_wall_received
    ON public.captures(wall_id, received_at DESC)
    WHERE wall_id IS NOT NULL;

CREATE INDEX idx_jobs_ready
    ON public.processing_jobs(available_at, created_at)
    WHERE status = 'queued';

CREATE INDEX idx_crack_measurements_inspection
    ON public.crack_measurements(inspection_id);


-- ============================================================
-- 12. AUTOMATIC UPDATED_AT MANAGEMENT
-- ============================================================

CREATE OR REPLACE FUNCTION public.set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    NEW.updated_at = pg_catalog.now();
    RETURN NEW;
END;
$$;


CREATE TRIGGER set_profiles_updated_at
BEFORE UPDATE ON public.profiles
FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

CREATE TRIGGER set_assets_updated_at
BEFORE UPDATE ON public.assets
FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

CREATE TRIGGER set_walls_updated_at
BEFORE UPDATE ON public.walls
FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

CREATE TRIGGER set_devices_updated_at
BEFORE UPDATE ON public.devices
FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

CREATE TRIGGER set_captures_updated_at
BEFORE UPDATE ON public.captures
FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

CREATE TRIGGER set_jobs_updated_at
BEFORE UPDATE ON public.processing_jobs
FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

CREATE TRIGGER set_inspections_updated_at
BEFORE UPDATE ON public.inspections
FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();


-- ============================================================
-- 13. ROW LEVEL SECURITY
-- ============================================================

ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.assets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.walls ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.devices ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.device_credentials ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.sensor_readings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.captures ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.processing_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.inspections ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.crack_measurements ENABLE ROW LEVEL SECURITY;


-- The PWA accesses application data through FastAPI.
-- Direct anon/authenticated table access is intentionally disabled.
-- Supabase Auth remains available to the PWA for user sign-in.

REVOKE ALL ON TABLE
    public.profiles,
    public.assets,
    public.walls,
    public.devices,
    public.device_credentials,
    public.sensor_readings,
    public.captures,
    public.processing_jobs,
    public.inspections,
    public.crack_measurements
FROM PUBLIC, anon, authenticated;


-- Backend access. service_role bypasses RLS; FastAPI must enforce
-- user ownership and authorization before every user-scoped operation.

GRANT USAGE ON SCHEMA public TO service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    public.profiles,
    public.assets,
    public.walls,
    public.devices,
    public.device_credentials,
    public.sensor_readings,
    public.captures,
    public.processing_jobs,
    public.inspections,
    public.crack_measurements
TO service_role;


-- Sequence permissions for identity columns.

REVOKE ALL PRIVILEGES
ON ALL SEQUENCES IN SCHEMA public
FROM PUBLIC, anon, authenticated;

GRANT USAGE, SELECT
ON ALL SEQUENCES IN SCHEMA public
TO service_role;


-- Future migrations must explicitly enable RLS and grant only the
-- required privileges on each new table/sequence. We intentionally
-- avoid owner-specific ALTER DEFAULT PRIVILEGES here.


-- Trigger functions are not intended as public API functions.

REVOKE ALL ON FUNCTION public.set_updated_at()
FROM PUBLIC, anon, authenticated;

-- ============================================================
-- 14. AUTOMATIC USER PROFILE CREATION
-- ============================================================

CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    INSERT INTO public.profiles (
        id,
        display_name
    )
    VALUES (
        NEW.id,
        NULLIF(NEW.raw_user_meta_data ->> 'display_name', '')
    )
    ON CONFLICT (id) DO NOTHING;

    RETURN NEW;
END;
$$;

CREATE TRIGGER on_auth_user_created
AFTER INSERT ON auth.users
FOR EACH ROW
EXECUTE FUNCTION public.handle_new_user();

REVOKE ALL ON FUNCTION public.handle_new_user()
FROM PUBLIC, anon, authenticated;

-- ============================================================
-- END OF INITIAL WALLWATCH SCHEMA
-- ============================================================
