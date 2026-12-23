-- 016: Runs as master (role setting). Close idle connections of the Prospect D map login after 30 minutes.
-- Never edit after it has been applied; add 017 instead.
--
-- Why: the Prospect D login (map_reader) has a limit of 10 connections. Prospect D left connections open and idle for days
-- (found 23-Dec: 10 of 10 in use, oldest from 18-Dec), so it could not connect for its daily sync or to add layers
-- ("No databases found"). With this setting the database closes an map_reader session that has been idle for
-- 30 minutes; Prospect D opens a new one when it needs it. Only this login is affected.

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'map_reader') THEN
        ALTER ROLE map_reader SET idle_session_timeout = '30min';
    ELSE
        RAISE NOTICE 'login map_reader does not exist: setting skipped';
    END IF;
END $$;
