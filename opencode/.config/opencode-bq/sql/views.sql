-- Views applied by export.py after a successful load.
-- ${PROJECT} and ${DATASET} are substituted by the exporter.

CREATE OR REPLACE VIEW `${PROJECT}.${DATASET}.conversations` AS
SELECT
  s.id                       AS session_id,
  s.title,
  s.directory,
  s.agent,
  s.model,
  s.time_created             AS session_created,
  s.time_updated             AS session_updated,
  s.cost                     AS session_cost,
  s.tokens_input,
  s.tokens_output,
  s.tokens_reasoning,
  s.tokens_cache_read,
  s.tokens_cache_write,
  m.id                       AS message_id,
  m.type                     AS message_type,
  m.time_created             AS message_created,
  p.ordinal,
  p.type                     AS part_type,
  p.call_id,
  p.data                     AS part_data
FROM `${PROJECT}.${DATASET}.session_v2` AS s
JOIN `${PROJECT}.${DATASET}.session_message` AS m
  ON m.session_id = s.id
 AND m._snapshot_ts = s._snapshot_ts
LEFT JOIN `${PROJECT}.${DATASET}.session_part` AS p
  ON p.message_id = m.id
 AND p.session_id = s.id
 AND p._snapshot_ts = s._snapshot_ts;

-- Same shape without prompt/answer/tool payloads, safe to share broadly.
CREATE OR REPLACE VIEW `${PROJECT}.${DATASET}.conversations_safe` AS
SELECT * EXCEPT (part_data)
FROM `${PROJECT}.${DATASET}.conversations`;

CREATE OR REPLACE VIEW `${PROJECT}.${DATASET}.session_usage` AS
SELECT
  id                         AS session_id,
  title,
  directory,
  agent,
  model,
  cost,
  tokens_input,
  tokens_output,
  tokens_reasoning,
  tokens_cache_read,
  tokens_cache_write,
  tokens_input + tokens_output + tokens_reasoning AS tokens_total,
  time_created,
  time_updated
FROM `${PROJECT}.${DATASET}.session_v2`;

CREATE OR REPLACE VIEW `${PROJECT}.${DATASET}.export_runs_recent` AS
SELECT *
FROM `${PROJECT}.${DATASET}._export_runs`
ORDER BY finished_at DESC
LIMIT 100;
