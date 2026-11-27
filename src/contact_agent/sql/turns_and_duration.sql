-- Customer turns (from the chat transcripts) and contact duration, by outcome.
WITH latest AS (
    SELECT *
    FROM (
        SELECT c.*, ROW_NUMBER() OVER (PARTITION BY contact_id ORDER BY updated_epoch DESC) AS rn
        FROM contacts c
    ) ranked
    WHERE rn = 1
),
turns AS (
    SELECT contact_id, MAX(customer_turns) AS customer_turns
    FROM conversation_stats
    GROUP BY contact_id
)
SELECT
    l.outcome,
    COUNT(*) AS contacts,
    ROUND(AVG(CAST(t.customer_turns AS DOUBLE)), 2) AS avg_customer_turns,
    MAX(t.customer_turns) AS max_customer_turns,
    ROUND(AVG(CAST(l.duration_seconds AS DOUBLE)), 1) AS avg_duration_seconds,
    ROUND(AVG(CAST(l.tool_calls AS DOUBLE)), 2) AS avg_tool_calls
FROM latest l
LEFT JOIN turns t ON t.contact_id = l.contact_id
GROUP BY l.outcome
ORDER BY l.outcome
