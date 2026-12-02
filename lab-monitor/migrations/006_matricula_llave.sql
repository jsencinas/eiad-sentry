-- 006: the matrícula is the student's key.
--
-- Run after 005, as a member of lab_monitor (or a superuser):
--     psql lab_monitor -f migrations/006_matricula_llave.sql
-- Safe to run more than once: it does nothing once personas has no id.
--
-- - personas: the primary key is the matrícula; the numeric id goes. The
--   name may be empty: students are registered by matrícula, and the
--   detector fills in the name the next time it reads their credential.
-- - accesos and incidencias point to the student by matrícula instead of
--   persona_id (existing rows are carried over).
-- - A student has at most one open entry (salida IS NULL).
-- - estado_laboratorio.no_registrada(_en): the last credential read whose
--   matrícula is not in personas, and when, so the dashboard can say so.
--
-- It stops without changing anything if a person has no matrícula: give
-- them one or delete them first.

BEGIN;
SET ROLE lab_monitor;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'personas' AND column_name = 'id'
    ) THEN
        RETURN;  -- already migrated
    END IF;

    IF EXISTS (SELECT 1 FROM public.personas WHERE matricula IS NULL) THEN
        RAISE EXCEPTION 'personas has rows without a matrícula: give them one or delete them first';
    END IF;

    -- Entries and incidents: from persona_id to matrícula.
    ALTER TABLE public.accesos ADD COLUMN matricula TEXT;
    UPDATE public.accesos a SET matricula = p.matricula
        FROM public.personas p WHERE p.id = a.persona_id;
    ALTER TABLE public.incidencias ADD COLUMN matricula TEXT;
    UPDATE public.incidencias i SET matricula = p.matricula
        FROM public.personas p WHERE p.id = i.persona_id;

    DROP INDEX IF EXISTS public.idx_acceso_unico_activo;
    ALTER TABLE public.accesos DROP COLUMN persona_id;      -- and its foreign key
    ALTER TABLE public.incidencias DROP COLUMN persona_id;  -- and its foreign key

    -- personas: the matrícula becomes the key.
    ALTER TABLE public.personas DROP CONSTRAINT personas_pkey;
    ALTER TABLE public.personas DROP COLUMN id;             -- and its sequence
    DROP INDEX IF EXISTS public.personas_matricula_key;
    ALTER TABLE public.personas ALTER COLUMN matricula SET NOT NULL;
    ALTER TABLE public.personas ADD PRIMARY KEY (matricula);
    ALTER TABLE public.personas ALTER COLUMN nombre DROP NOT NULL;

    ALTER TABLE public.accesos ALTER COLUMN matricula SET NOT NULL;
    ALTER TABLE public.accesos ADD CONSTRAINT accesos_matricula_fkey
        FOREIGN KEY (matricula) REFERENCES public.personas (matricula) ON UPDATE CASCADE;
    ALTER TABLE public.incidencias ADD CONSTRAINT incidencias_matricula_fkey
        FOREIGN KEY (matricula) REFERENCES public.personas (matricula)
        ON UPDATE CASCADE ON DELETE SET NULL;

    CREATE UNIQUE INDEX accesos_una_abierta
        ON public.accesos (matricula) WHERE salida IS NULL;
END
$$;

ALTER TABLE public.estado_laboratorio
    ADD COLUMN IF NOT EXISTS no_registrada TEXT,
    ADD COLUMN IF NOT EXISTS no_registrada_en TIMESTAMPTZ;

COMMENT ON COLUMN public.personas.matricula IS
    'Student ID (A0/L0 + 7 digits): the key. Only registered students are identified';
COMMENT ON COLUMN public.personas.nombre IS
    'Empty until the detector reads it from the credential, or someone fills it in';
COMMENT ON COLUMN public.estado_laboratorio.no_registrada IS
    'Last matrícula read from a credential that is not registered in personas';

RESET ROLE;
COMMIT;
