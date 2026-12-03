-- 008: only the lab coat is checked; safety glasses are no longer tracked.
--
-- Run after 007, as a member of lab_monitor (or a superuser):
--     psql lab_monitor -f migrations/008_solo_bata.sql
-- Safe to run more than once.
--
-- The detector only recognizes the lab coat, so the safety glasses columns
-- go: incidencias.falta_lentes and estado_laboratorio.sin_lentes. Every
-- incident is now a missing lab coat. An incident that recorded only missing
-- glasses (no missing coat) would have nothing left to say, so it is deleted.

BEGIN;
SET ROLE lab_monitor;

-- Incidents ----------------------------------------------------------------

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'incidencias' AND column_name = 'falta_lentes'
    ) THEN
        DELETE FROM public.incidencias WHERE NOT falta_bata;
        -- faltante is generated from falta_lentes: drop it, then add it back without glasses.
        ALTER TABLE public.incidencias
            DROP CONSTRAINT IF EXISTS algo_falta,
            DROP COLUMN faltante,
            DROP COLUMN falta_lentes;
        ALTER TABLE public.incidencias
            ADD COLUMN faltante TEXT GENERATED ALWAYS AS (
                CASE WHEN falta_bata THEN 'bata' END
            ) STORED,
            ADD CONSTRAINT falta_bata CHECK (falta_bata);
    END IF;
END
$$;

COMMENT ON TABLE public.incidencias IS
    'One row per PPE alert from the detector: the person was not wearing a lab coat';

-- Live state ---------------------------------------------------------------

ALTER TABLE public.estado_laboratorio DROP CONSTRAINT IF EXISTS faltantes_validos;
ALTER TABLE public.estado_laboratorio DROP COLUMN IF EXISTS sin_lentes;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'sin_bata_valida'
          AND conrelid = 'public.estado_laboratorio'::regclass
    ) THEN
        ALTER TABLE public.estado_laboratorio
            ADD CONSTRAINT sin_bata_valida CHECK (sin_bata BETWEEN 0 AND cantidad_personas);
    END IF;
END
$$;

RESET ROLE;
COMMIT;
