-- 007: accesos records entries only.
--
-- Run after 006, as a member of lab_monitor (or a superuser):
--     psql lab_monitor -f migrations/007_solo_entradas.sql
-- Safe to run more than once.
--
-- The camera sees students when they show their credential, but nothing
-- tells when they leave the lab: leaving the frame is not leaving the room.
-- So accesos keeps when each student entered, salida goes, and with it the
-- rule of one open entry per student (each credential shown is an entry).

BEGIN;
SET ROLE lab_monitor;

DROP INDEX IF EXISTS public.accesos_una_abierta;
ALTER TABLE public.accesos DROP COLUMN IF EXISTS salida;

COMMENT ON TABLE public.accesos IS
    'One row each time a registered student is identified at the entrance (no exit time)';

RESET ROLE;
COMMIT;
