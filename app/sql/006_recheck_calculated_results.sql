-- Старые итоги могли получить 100% покрытия или потерять состояние на границе смены.
-- Сохраняем историю версий и ставим готовые задания текущей версии на перепроверку.
UPDATE calculation_job j
SET state = 'queued', generation = generation + 1, ready_at = now(), detail = NULL
FROM calculation c
WHERE j.calculation_id = c.calculation_id AND j.version = c.version AND j.state = 'done';
