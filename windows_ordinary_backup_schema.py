"""Frozen schemas of audited ordinary source backups, no data or authority.

Compared as complete tuples (including SQL and implicit indexes); an update to
the producer requires an explicit new format review, not a runtime schema guess.
"""

V1 = (
    ('index', 'assistant_turn_thread', 'assistant_turn_operations', 'CREATE INDEX assistant_turn_thread\n              ON assistant_turn_operations(thread_id)'),
    ('index', 'collecting_scope', 'batches', "CREATE UNIQUE INDEX collecting_scope ON batches(scope)\n                WHERE state='collecting'"),
    ('index', 'files_by_batch', 'files', 'CREATE INDEX files_by_batch ON files(batch_id, seq)'),
    ('index', 'local_proposals_by_thread', 'assistant_local_proposals', 'CREATE INDEX local_proposals_by_thread\n              ON assistant_local_proposals(thread_id)'),
    ('index', 'pending_due', 'assistant_reminders', 'CREATE INDEX pending_due ON assistant_reminders(state,due_at)'),
    ('index', 'sqlite_autoindex_assistant_alerts_1', 'assistant_alerts', None),
    ('index', 'sqlite_autoindex_assistant_alerts_2', 'assistant_alerts', None),
    ('index', 'sqlite_autoindex_assistant_drafts_1', 'assistant_drafts', None),
    ('index', 'sqlite_autoindex_assistant_followups_1', 'assistant_followups', None),
    ('index', 'sqlite_autoindex_assistant_followups_2', 'assistant_followups', None),
    ('index', 'sqlite_autoindex_assistant_local_proposals_1', 'assistant_local_proposals', None),
    ('index', 'sqlite_autoindex_assistant_local_proposals_2', 'assistant_local_proposals', None),
    ('index', 'sqlite_autoindex_assistant_local_proposals_3', 'assistant_local_proposals', None),
    ('index', 'sqlite_autoindex_assistant_local_proposals_4', 'assistant_local_proposals', None),
    ('index', 'sqlite_autoindex_assistant_local_proposals_5', 'assistant_local_proposals', None),
    ('index', 'sqlite_autoindex_assistant_memory_1', 'assistant_memory', None),
    ('index', 'sqlite_autoindex_assistant_messages_1', 'assistant_messages', None),
    ('index', 'sqlite_autoindex_assistant_reminder_cancellations_1', 'assistant_reminder_cancellations', None),
    ('index', 'sqlite_autoindex_assistant_reminders_1', 'assistant_reminders', None),
    ('index', 'sqlite_autoindex_assistant_task_alerts_1', 'assistant_task_alerts', None),
    ('index', 'sqlite_autoindex_assistant_task_alerts_2', 'assistant_task_alerts', None),
    ('index', 'sqlite_autoindex_assistant_threads_1', 'assistant_threads', None),
    ('index', 'sqlite_autoindex_assistant_turn_operations_1', 'assistant_turn_operations', None),
    ('index', 'sqlite_autoindex_assistant_turn_operations_2', 'assistant_turn_operations', None),
    ('index', 'sqlite_autoindex_assistant_turn_operations_3', 'assistant_turn_operations', None),
    ('index', 'sqlite_autoindex_assistant_turn_operations_4', 'assistant_turn_operations', None),
    ('index', 'sqlite_autoindex_batches_1', 'batches', None),
    ('index', 'sqlite_autoindex_files_1', 'files', None),
    ('index', 'sqlite_autoindex_local_markdown_actions_1', 'local_markdown_actions', None),
    ('index', 'sqlite_autoindex_native_attachment_reservations_1', 'native_attachment_reservations', None),
    ('index', 'sqlite_autoindex_outbox_1', 'outbox', None),
    ('index', 'sqlite_autoindex_workbench_chat_batch_requests_1', 'workbench_chat_batch_requests', None),
    ('index', 'sqlite_autoindex_workbench_chat_batch_requests_2', 'workbench_chat_batch_requests', None),
    ('index', 'sqlite_autoindex_workbench_chat_task_links_1', 'workbench_chat_task_links', None),
    ('index', 'sqlite_autoindex_workbench_chronology_format_1', 'workbench_chronology_format', None),
    ('index', 'sqlite_autoindex_workbench_feishu_jobs_1', 'workbench_feishu_jobs', None),
    ('index', 'sqlite_autoindex_workbench_feishu_jobs_2', 'workbench_feishu_jobs', None),
    ('index', 'sqlite_autoindex_workbench_mobile_literal_results_1', 'workbench_mobile_literal_results', None),
    ('index', 'sqlite_autoindex_workbench_tasks_1', 'workbench_tasks', None),
    ('index', 'sqlite_autoindex_workbench_tasks_2', 'workbench_tasks', None),
    ('index', 'sqlite_autoindex_workbench_word_check_receipts_1', 'workbench_word_check_receipts', None),
    ('index', 'sqlite_autoindex_workbench_word_check_receipts_2', 'workbench_word_check_receipts', None),
    ('index', 'sqlite_autoindex_workbench_word_checks_1', 'workbench_word_checks', None),
    ('index', 'sqlite_autoindex_workbench_word_checks_2', 'workbench_word_checks', None),
    ('index', 'thread_history', 'assistant_messages', 'CREATE INDEX thread_history ON assistant_messages(thread_id)'),
    ('index', 'workbench_chat_batch_thread', 'workbench_chat_batch_requests', 'CREATE INDEX workbench_chat_batch_thread ON workbench_chat_batch_requests(assistant_thread_id)'),
    ('index', 'workbench_chat_task_thread', 'workbench_chat_task_links', 'CREATE INDEX workbench_chat_task_thread ON workbench_chat_task_links(assistant_thread_id)'),
    ('table', 'assistant_alerts', 'assistant_alerts', "CREATE TABLE assistant_alerts(\n              id TEXT PRIMARY KEY,reminder_id TEXT NOT NULL UNIQUE REFERENCES assistant_reminders(id),\n              text TEXT NOT NULL,due_at TEXT NOT NULL,created_at TEXT NOT NULL,\n              state TEXT NOT NULL CHECK(state IN ('unread','dismissed')))"),
    ('table', 'assistant_drafts', 'assistant_drafts', "CREATE TABLE assistant_drafts(\n              id TEXT PRIMARY KEY,text TEXT NOT NULL,created_at TEXT NOT NULL,\n              state TEXT NOT NULL CHECK(state IN ('pending','approved','rejected')))"),
    ('table', 'assistant_followups', 'assistant_followups', "CREATE TABLE assistant_followups(\n              id TEXT PRIMARY KEY,text TEXT NOT NULL,created_at TEXT NOT NULL,\n              next_step TEXT NOT NULL,due_at TEXT,\n              reminder_id TEXT UNIQUE REFERENCES assistant_reminders(id),\n              state TEXT NOT NULL CHECK(state IN ('open','done')),completed_at TEXT)"),
    ('table', 'assistant_local_proposals', 'assistant_local_proposals', "CREATE TABLE assistant_local_proposals(\n              id TEXT PRIMARY KEY,\n              thread_id TEXT NOT NULL REFERENCES assistant_threads(id),\n              message_id TEXT NOT NULL UNIQUE REFERENCES assistant_messages(id),\n              kind TEXT NOT NULL CHECK(kind IN ('reminder','followup')),\n              text TEXT NOT NULL,next_step TEXT,due_at TEXT,preview_local_time TEXT,\n              created_at TEXT NOT NULL,expires_at TEXT NOT NULL,\n              state TEXT NOT NULL CHECK(state IN ('pending','confirmed','rejected','expired')),\n              receipt_id TEXT UNIQUE,decided_at TEXT,\n              target_reminder_id TEXT UNIQUE REFERENCES assistant_reminders(id),\n              target_followup_id TEXT UNIQUE REFERENCES assistant_followups(id),\n              CHECK ((kind='reminder' AND next_step IS NULL AND due_at IS NOT NULL)\n                     OR (kind='followup' AND next_step IS NOT NULL)),\n              CHECK ((due_at IS NULL) = (preview_local_time IS NULL)),\n              CHECK ((state='pending' AND receipt_id IS NULL AND decided_at IS NULL\n                      AND target_reminder_id IS NULL AND target_followup_id IS NULL)\n                     OR (state IN ('rejected','expired') AND receipt_id IS NOT NULL\n                         AND decided_at IS NOT NULL AND target_reminder_id IS NULL\n                         AND target_followup_id IS NULL)\n                     OR (state='confirmed' AND receipt_id IS NOT NULL AND decided_at IS NOT NULL\n                         AND ((kind='reminder' AND target_reminder_id IS NOT NULL\n                               AND target_followup_id IS NULL)\n                              OR (kind='followup' AND target_followup_id IS NOT NULL\n                                  AND ((due_at IS NULL) = (target_reminder_id IS NULL)))))))"),
    ('table', 'assistant_memory', 'assistant_memory', 'CREATE TABLE assistant_memory(\n              id TEXT PRIMARY KEY,text TEXT NOT NULL,created_at TEXT NOT NULL)'),
    ('table', 'assistant_messages', 'assistant_messages', 'CREATE TABLE assistant_messages(\n              id TEXT PRIMARY KEY,thread_id TEXT NOT NULL REFERENCES assistant_threads(id),\n              role TEXT NOT NULL,text TEXT NOT NULL,created_at TEXT NOT NULL)'),
    ('table', 'assistant_mobile_turn_origins', 'assistant_mobile_turn_origins', "CREATE TABLE assistant_mobile_turn_origins(\n              operation_id TEXT PRIMARY KEY REFERENCES assistant_turn_operations(id) ON DELETE CASCADE,\n              origin_binding BLOB NOT NULL CHECK(typeof(origin_binding)='blob'\n                                                   AND length(origin_binding)=32)) WITHOUT ROWID"),
    ('table', 'assistant_reminder_cancellations', 'assistant_reminder_cancellations', 'CREATE TABLE assistant_reminder_cancellations(\n              reminder_id TEXT PRIMARY KEY REFERENCES assistant_reminders(id),\n              cancelled_at TEXT NOT NULL)'),
    ('table', 'assistant_reminders', 'assistant_reminders', "CREATE TABLE assistant_reminders(\n              id TEXT PRIMARY KEY,text TEXT NOT NULL,created_at TEXT NOT NULL,\n              due_at TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN ('scheduled','fired')))"),
    ('table', 'assistant_task_alerts', 'assistant_task_alerts', "CREATE TABLE assistant_task_alerts(\n    id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE,\n    outcome TEXT NOT NULL CHECK(outcome IN ('complete','failed')),\n    text TEXT NOT NULL, created_at TEXT NOT NULL,\n    state TEXT NOT NULL CHECK(state IN ('unread','dismissed')))"),
    ('table', 'assistant_threads', 'assistant_threads', 'CREATE TABLE assistant_threads(\n              id TEXT PRIMARY KEY,title TEXT NOT NULL,created_at TEXT NOT NULL)'),
    ('table', 'assistant_turn_operations', 'assistant_turn_operations', "CREATE TABLE assistant_turn_operations(\n              id TEXT PRIMARY KEY, thread_id TEXT NOT NULL REFERENCES assistant_threads(id),\n              user_message_id TEXT NOT NULL UNIQUE REFERENCES assistant_messages(id),\n              assistant_message_id TEXT UNIQUE REFERENCES assistant_messages(id),\n              state TEXT NOT NULL CHECK(state IN\n                ('pending','running','failed','unknown','complete','superseded')),\n              attempts INTEGER NOT NULL CHECK(attempts BETWEEN 0 AND 3),\n              attempt_id TEXT UNIQUE, lease_until TEXT,\n              created_at TEXT NOT NULL, updated_at TEXT NOT NULL, expires_at TEXT NOT NULL,\n              CHECK ((attempts=0) = (attempt_id IS NULL)),\n              CHECK ((state='running') = (lease_until IS NOT NULL)),\n              CHECK ((state='complete') = (assistant_message_id IS NOT NULL)),\n              CHECK (state IN ('pending','superseded') OR attempts>0),\n              CHECK (state<>'pending' OR attempts=0))"),
    ('table', 'batches', 'batches', "CREATE TABLE batches(\n                id TEXT PRIMARY KEY, scope TEXT NOT NULL, instruction TEXT NOT NULL,\n                expected INTEGER, state TEXT NOT NULL CHECK(state IN ('collecting','queued'))\n            )"),
    ('table', 'files', 'files', 'CREATE TABLE files(\n                seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, event_id TEXT NOT NULL,\n                batch_id TEXT NOT NULL REFERENCES batches(id), filename TEXT NOT NULL,\n                digest TEXT, content BLOB,\n                CHECK((digest IS NULL) = (content IS NULL)), UNIQUE(scope, event_id)\n            )'),
    ('table', 'local_markdown_actions', 'local_markdown_actions', "CREATE TABLE local_markdown_actions (\n            id TEXT PRIMARY KEY, title TEXT NOT NULL, text TEXT NOT NULL,\n            destination TEXT NOT NULL, binding TEXT NOT NULL,\n            state TEXT NOT NULL CHECK(state IN ('pending','approved','written','rejected')),\n            created_at TEXT NOT NULL, decided_at TEXT, written_at TEXT, stage_id TEXT NOT NULL\n        )"),
    ('table', 'native_attachment_reservations', 'native_attachment_reservations', "CREATE TABLE native_attachment_reservations(\n                batch_id TEXT PRIMARY KEY NOT NULL REFERENCES batches(id),\n                scope TEXT NOT NULL, thread_id TEXT NOT NULL, expected INTEGER NOT NULL,\n                instruction_digest BLOB NOT NULL CHECK(typeof(instruction_digest)='blob'\n                                                        AND length(instruction_digest)=32),\n                owner_binding BLOB NOT NULL CHECK(typeof(owner_binding)='blob' AND length(owner_binding)=32)\n            )"),
    ('table', 'outbox', 'outbox', 'CREATE TABLE outbox(\n                serial INTEGER PRIMARY KEY, batch_id TEXT NOT NULL UNIQUE REFERENCES batches(id),\n                payload TEXT NOT NULL\n            )'),
    ('table', 'workbench_chat_batch_requests', 'workbench_chat_batch_requests', 'CREATE TABLE workbench_chat_batch_requests(\n            request_id TEXT PRIMARY KEY NOT NULL,\n            batch_id TEXT NOT NULL UNIQUE REFERENCES workbench_chat_task_links(task_id),\n            assistant_thread_id TEXT NOT NULL REFERENCES assistant_threads(id),\n            instruction_sha256 TEXT NOT NULL,\n            expected INTEGER NOT NULL CHECK(expected BETWEEN 1 AND 8),\n            manifest TEXT NOT NULL)'),
    ('table', 'workbench_chat_task_links', 'workbench_chat_task_links', 'CREATE TABLE workbench_chat_task_links(\n            task_id TEXT PRIMARY KEY NOT NULL REFERENCES workbench_tasks(id),\n            assistant_thread_id TEXT NOT NULL REFERENCES assistant_threads(id))'),
    ('table', 'workbench_chronology_format', 'workbench_chronology_format', "CREATE TABLE workbench_chronology_format(\n            task_id TEXT PRIMARY KEY NOT NULL REFERENCES workbench_tasks(id) ON DELETE CASCADE,\n            kind TEXT NOT NULL CHECK(kind IN ('date','version')),\n            binding BLOB NOT NULL CHECK(typeof(binding)='blob' AND length(binding)=32)\n        )"),
    ('table', 'workbench_feishu_jobs', 'workbench_feishu_jobs', 'CREATE TABLE workbench_feishu_jobs(\n            id TEXT PRIMARY KEY REFERENCES workbench_tasks(id),\n            scope TEXT NOT NULL UNIQUE)'),
    ('table', 'workbench_mobile_literal_results', 'workbench_mobile_literal_results', "CREATE TABLE workbench_mobile_literal_results(\n            task_id TEXT PRIMARY KEY NOT NULL REFERENCES workbench_tasks(id) ON DELETE CASCADE,\n            projection BLOB NOT NULL CHECK(typeof(projection)='blob' AND length(projection) BETWEEN 2 AND 4096)\n        )"),
    ('table', 'workbench_tasks', 'workbench_tasks', 'CREATE TABLE workbench_tasks(\n            id TEXT PRIMARY KEY, thread TEXT NOT NULL UNIQUE, outcome TEXT, result TEXT, error TEXT)'),
    ('table', 'workbench_word_check_receipts', 'workbench_word_check_receipts', 'CREATE TABLE workbench_word_check_receipts(\n            source_task_id TEXT NOT NULL REFERENCES workbench_tasks(id),\n            tag TEXT NOT NULL CHECK(length(tag)=64),\n            task_id TEXT NOT NULL UNIQUE REFERENCES workbench_word_checks(task_id),\n            PRIMARY KEY (source_task_id,tag))'),
    ('table', 'workbench_word_checks', 'workbench_word_checks', 'CREATE TABLE workbench_word_checks(\n            task_id TEXT PRIMARY KEY REFERENCES workbench_tasks(id),\n            source_task_id TEXT NOT NULL REFERENCES workbench_tasks(id),\n            instruction TEXT NOT NULL,\n            UNIQUE(source_task_id,instruction))'),
    ('trigger', 'workbench_terminal_alert', 'workbench_tasks', "CREATE TRIGGER workbench_terminal_alert\n            AFTER UPDATE OF outcome ON workbench_tasks\n            WHEN OLD.outcome = 'running' AND NEW.outcome IN ('complete', 'failed')\n            BEGIN\n                INSERT INTO assistant_task_alerts(id,task_id,outcome,text,created_at,state)\n                SELECT 'task:' || NEW.id, NEW.id, NEW.outcome,\n                       CASE WHEN NEW.outcome='complete' THEN '任务结果已就绪' ELSE '任务未完成' END\n                        || ' · ' || substr(trim(b.instruction), 1, 72),\n                       strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000+00:00', 'unread'\n                FROM batches b WHERE b.id=NEW.id\n                ON CONFLICT(task_id) DO NOTHING;\n            END"),
)

# V2 adds local, finalized Word outputs only. The ordinary read-only chat
# projection continues to deny reads of this table and does not export it.
V2 = tuple(sorted((*V1,
    ('index', 'sqlite_autoindex_workbench_word_pairs_1', 'workbench_word_pairs', None),
    ('table', 'workbench_word_pairs', 'workbench_word_pairs', "CREATE TABLE workbench_word_pairs(\n"
     "            task_id TEXT PRIMARY KEY NOT NULL REFERENCES workbench_chat_batch_requests(batch_id),\n"
     "            assistant_thread_id TEXT NOT NULL REFERENCES assistant_threads(id),\n"
     "            binding BLOB NOT NULL CHECK(typeof(binding)='blob' AND length(binding)=32),\n"
     "            first BLOB NOT NULL CHECK(typeof(first)='blob' AND length(first) BETWEEN 1 AND 131072),\n"
     "            second BLOB NOT NULL CHECK(typeof(second)='blob' AND length(second) BETWEEN 1 AND 131072),\n"
     "            CHECK(first<>second))"),
), key=lambda item: (item[0], item[1])))

# V3 adds only the desktop one-shot origin table. Backups must not contain
# enrolled native turns, and this table is never projected or restored.
V3 = tuple(sorted((*V2,
    ('table', 'assistant_native_turn_origins', 'assistant_native_turn_origins',
     "CREATE TABLE assistant_native_turn_origins(\n"
     "              operation_id TEXT PRIMARY KEY REFERENCES assistant_turn_operations(id) ON DELETE CASCADE,\n"
     "              origin_binding BLOB NOT NULL CHECK(typeof(origin_binding)='blob'\n"
     "                                                   AND length(origin_binding)=32)) WITHOUT ROWID"),
), key=lambda item: (item[0], item[1])))

# V4 optionally adds inert recurring rule definitions. No activation grant
# is ever serialized. A selected chat always restores into a clean V3.
V4 = tuple(sorted((*V3, ('table', 'assistant_recurring_rules', 'assistant_recurring_rules',
    'CREATE TABLE assistant_recurring_rules(\n    id TEXT PRIMARY KEY NOT NULL, text TEXT NOT NULL, zone TEXT NOT NULL,\n    minute TEXT NOT NULL, weekday INTEGER CHECK(weekday BETWEEN 0 AND 6),\n    revision INTEGER NOT NULL CHECK(revision>=1), last_day TEXT\n) WITHOUT ROWID')), key=lambda item: (item[0], item[1])))
